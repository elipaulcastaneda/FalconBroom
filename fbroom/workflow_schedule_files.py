"""Local file access for explicitly configured desktop workflow schedules."""

import uuid
from pathlib import Path

from . import strict_workflow, workflow_delivery_windows, workflow_large_inputs
from .workflow_local_paths import (
    INPUT_SUFFIXES,
    MAX_BYTES,
    ScheduleFileError,
    local_path,
    read_local_input,
)


def read_input(value: str, *, allow_large_csv: bool = False, resource_check=None) -> bytes:
    if not isinstance(value, str):
        local_path(value, directory=False)
    suffix = Path(value).suffix.lower()
    limit = (workflow_large_inputs.MAX_INPUT_BYTES
             if allow_large_csv and suffix in {".csv", ".tsv"} else MAX_BYTES)
    label = "100" if limit != MAX_BYTES else "20"
    try:
        return read_local_input(value, limit=limit, limit_label=label, resource_check=resource_check)
    except strict_workflow.WorkflowValidationError as error:
        raise ScheduleFileError(str(error)) from error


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
