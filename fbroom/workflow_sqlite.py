"""Read selected SQLite tables as bounded, transaction-consistent CSV snapshots."""

import csv
import io
import math
import os
import sqlite3
import stat
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import workflow_delivery_windows, workflow_schedule_files

SQLITE_SUFFIXES = {".db", ".sqlite", ".sqlite3"}
MAX_DATABASE_BYTES = 100 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 20 * 1024 * 1024
MAX_ROWS = 100_000
MAX_CELLS = 1_000_000


@contextmanager
def _connection(value):
    path = workflow_schedule_files.local_path(value, directory=False, suffixes=SQLITE_SUFFIXES)
    try:
        with ExitStack() as stack:
            stack.enter_context(workflow_delivery_windows.open_folder(str(path.parent)))
            original = stack.enter_context(path.open("rb"))
            workflow_schedule_files._check_open_file(original, path)
            initial = os.fstat(original.fileno())
            if not stat.S_ISREG(initial.st_mode) or initial.st_size > MAX_DATABASE_BYTES:
                raise workflow_schedule_files.ScheduleFileError("The SQLite database exceeds 100 MiB or is not a regular file.")
            for suffix in ("-wal", "-shm"):
                sidecar = Path(str(path) + suffix)
                try:
                    info = sidecar.lstat()
                except FileNotFoundError:
                    continue
                if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or not stat.S_ISREG(info.st_mode):
                    raise workflow_schedule_files.ScheduleFileError("The SQLite journal is redirected or unavailable.")
                if suffix == "-wal" and info.st_size > MAX_DATABASE_BYTES:
                    raise workflow_schedule_files.ScheduleFileError("The SQLite write-ahead log exceeds 100 MiB.")
                journal = stack.enter_context(sidecar.open("rb"))
                workflow_schedule_files._check_open_file(journal, sidecar)
            connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
            stack.callback(connection.close)
            connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2 * 1024 * 1024)
            deadline = time.monotonic() + 15
            connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
            connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA trusted_schema=OFF")
            connection.execute("BEGIN")
            connection.execute("SELECT count(*) FROM sqlite_schema").fetchone()
            current = os.stat(path, follow_symlinks=False)
            if (initial.st_dev, initial.st_ino) != (current.st_dev, current.st_ino):
                raise workflow_schedule_files.ScheduleFileError("The SQLite database was replaced while opening it.")
            yield connection
    except (sqlite3.Error, OSError, workflow_delivery_windows.DeliveryError) as error:
        raise workflow_schedule_files.ScheduleFileError("Could not safely read the SQLite database or its live journal.") from error


def _tables(connection):
    result = []
    for schema, name, kind, _, _, _ in connection.execute("PRAGMA table_list"):
        if schema == "main" and kind == "table" and not name.startswith("sqlite_"):
            result.append(name)
            if len(result) > 1000:
                raise workflow_schedule_files.ScheduleFileError("The SQLite database contains too many tables.")
    return sorted(result)


def list_tables(value):
    with _connection(value) as connection:
        return _tables(connection)


def snapshot(value, table_name):
    if not isinstance(table_name, str) or not table_name or len(table_name) > 255 or "\x00" in table_name:
        raise workflow_schedule_files.ScheduleFileError("Choose a valid SQLite table.")
    with _connection(value) as connection:
        if table_name not in _tables(connection):
            raise workflow_schedule_files.ScheduleFileError("The selected SQLite table is unavailable or unsupported.")
        name = '"' + table_name.replace('"', '""') + '"'
        columns = list(connection.execute(f"PRAGMA table_xinfo({name})"))
        if not columns or len(columns) > 200 or any(item[6] != 0 for item in columns):
            raise workflow_schedule_files.ScheduleFileError("The SQLite table has unsupported columns.")
        names = [item[1] for item in columns]
        if len(set(names)) != len(names) or any(not item.strip() for item in names):
            raise workflow_schedule_files.ScheduleFileError("The SQLite table has invalid column names.")
        output = bytearray()

        def append(row):
            stream = io.StringIO(newline="")
            csv.writer(stream, lineterminator="\n").writerow(row)
            encoded = stream.getvalue().encode("utf-8")
            if len(output) + len(encoded) > MAX_SNAPSHOT_BYTES:
                raise workflow_schedule_files.ScheduleFileError("The SQLite table snapshot exceeds 20 MiB.")
            output.extend(encoded)

        append(names)
        for index, row in enumerate(connection.execute(f"SELECT * FROM {name}"), start=1):
            if index > MAX_ROWS or index * len(names) > MAX_CELLS:
                raise workflow_schedule_files.ScheduleFileError("The SQLite table exceeds the row or cell limit.")
            if any(isinstance(value, bytes) or (isinstance(value, float) and not math.isfinite(value)) for value in row):
                raise workflow_schedule_files.ScheduleFileError("SQLite BLOBs and non-finite numbers are not supported.")
            append(["" if value is None else str(value) for value in row])
        return bytes(output)
