"""Windows-local input path validation and bounded file reading."""

import ctypes
import os
import stat
from pathlib import Path


MAX_BYTES = 20 * 1024 * 1024
INPUT_SUFFIXES = {".csv", ".tsv", ".json", ".parquet", ".xlsx"}


class ScheduleFileError(ValueError):
    pass


def _check_open_file(file, expected: Path) -> None:
    import msvcrt

    get_path = ctypes.windll.kernel32.GetFinalPathNameByHandleW
    get_path.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_uint]
    get_path.restype = ctypes.c_uint
    buffer = ctypes.create_unicode_buffer(32768)
    length = get_path(msvcrt.get_osfhandle(file.fileno()), buffer, len(buffer), 0)
    if not length or length >= len(buffer):
        raise ScheduleFileError("Could not verify the opened local file.")
    actual = buffer.value
    if actual.startswith("\\\\?\\"):
        actual = actual[4:]
    if Path(actual) != expected:
        raise ScheduleFileError("The selected file or folder was redirected.")


def local_path(value: str, *, directory: bool, suffixes=None) -> Path:
    if not isinstance(value, str) or not value or len(value) > 1024 or "\x00" in value:
        raise ScheduleFileError("Choose a valid local path.")
    path = Path(value)
    if os.name != "nt" or not path.is_absolute() or not path.drive or path.drive.startswith("\\"):
        raise ScheduleFileError("Choose a file or folder on a local Windows drive.")
    try:
        for part in (path, *path.parents):
            if part.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ScheduleFileError("Redirected files and folders are not supported for automatic schedules.")
        resolved = path.resolve(strict=True)
        drive_type = ctypes.windll.kernel32.GetDriveTypeW
        drive_type.argtypes = [ctypes.c_wchar_p]
        drive_type.restype = ctypes.c_uint
        if resolved != path or drive_type(resolved.anchor) not in (2, 3):
            raise ScheduleFileError("Choose a file or folder on a local fixed or removable drive.")
        if directory and not resolved.is_dir():
            raise ScheduleFileError("The selected delivery folder is unavailable.")
        if not directory and (not resolved.is_file() or resolved.suffix.lower() not in (INPUT_SUFFIXES if suffixes is None else suffixes)):
            raise ScheduleFileError("Choose a supported local input file.")
    except OSError as error:
        raise ScheduleFileError("The selected local file or folder is unavailable.") from error
    return resolved


def read_local_input(
    value: str, *, limit: int | None = MAX_BYTES, limit_label: str | None = None, resource_check=None,
) -> bytes:
    path = local_path(value, directory=False)
    if limit is None and resource_check is None:
        raise ScheduleFileError("Could not check the current device resource budget.")
    limit_description = (
        f"{limit_label or limit // (1024 * 1024)} MiB"
        if limit is not None else "the current resource budget"
    )
    try:
        with path.open("rb") as file:
            _check_open_file(file, path)
            before = os.fstat(file.fileno())
            if not stat.S_ISREG(before.st_mode) or (limit is not None and before.st_size > limit):
                raise ScheduleFileError(
                    f"The selected input is not a supported file or exceeds {limit_description}."
                )
            if resource_check is not None:
                resource_check(before.st_size)
            read_limit = before.st_size if limit is None else limit
            data = file.read(read_limit + 1)
            after = os.fstat(file.fileno())
        if not data or len(data) > read_limit or (limit is None and len(data) != before.st_size):
            raise ScheduleFileError(f"The selected input is empty or exceeds {limit_description}.")
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ScheduleFileError("The selected input changed while it was being read.")
        return data
    except OSError as error:
        raise ScheduleFileError("Could not read the selected local input.") from error
