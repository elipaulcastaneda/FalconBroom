"""Local file access for explicitly configured desktop workflow schedules."""

import ctypes
import os
import stat
import uuid
from pathlib import Path

from . import strict_workflow, workflow_delivery_windows, workflow_large_inputs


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


def read_input(value: str, *, allow_large_csv: bool = False, resource_check=None) -> bytes:
    path = local_path(value, directory=False)
    limit = (workflow_large_inputs.MAX_INPUT_BYTES
             if allow_large_csv and path.suffix.lower() in {".csv", ".tsv"} else MAX_BYTES)
    label = "100" if limit != MAX_BYTES else "20"
    try:
        with path.open("rb") as file:
            _check_open_file(file, path)
            before = os.fstat(file.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
                raise ScheduleFileError(f"The selected input is not a supported file or exceeds {label} MiB.")
            if resource_check is not None:
                resource_check(before.st_size)
            data = file.read(limit + 1)
            after = os.fstat(file.fileno())
        if not data or len(data) > limit:
            raise ScheduleFileError(f"The selected input is empty or exceeds {label} MiB.")
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ScheduleFileError("The selected input changed while it was being read.")
        return data
    except strict_workflow.WorkflowValidationError as error:
        raise ScheduleFileError(str(error)) from error
    except OSError as error:
        raise ScheduleFileError("Could not read the selected local input.") from error


def folder_identity(folder: str) -> dict:
    try:
        return workflow_delivery_windows.folder_identity(folder)
    except workflow_delivery_windows.DeliveryError as error:
        raise ScheduleFileError(str(error)) from error


def deliver(folder: str, filename: str, data: bytes, identity: dict, temporary_name: str | None = None) -> str:
    if len(data) > MAX_BYTES:
        raise ScheduleFileError("Output exceeds the 20 MiB local delivery limit.")
    try:
        return workflow_delivery_windows.publish(folder, filename, data, identity, temporary_name or f".falconbroom-{uuid.uuid4().hex}.tmp")
    except (workflow_delivery_windows.DeliveryError, OSError) as error:
        raise ScheduleFileError(str(error)) from error


def deliver_atomic(folder: str, filename: str, data: bytes, identity: dict, temporary_name: str | None = None) -> str:
    if temporary_name is None:
        return deliver(folder, filename, data, identity)
    return deliver(folder, filename, data, identity, temporary_name)
