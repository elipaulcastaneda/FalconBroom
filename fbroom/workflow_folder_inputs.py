"""Discover explicitly authorized, matching local workflow inputs."""

import hashlib
import os
import stat
import time
from contextlib import ExitStack
from pathlib import Path

from . import strict_workflow, workflow_delivery_windows, workflow_schedule_files


MAX_FILES = 1000
MAX_SCAN_BYTES = 200 * 1024 * 1024
SETTLE_SECONDS = 60


class FolderWaiting(workflow_schedule_files.ScheduleFileError):
    pass


def _check_scan_size(total, allow_large_csv, resource_check):
    if allow_large_csv:
        if resource_check is None:
            raise workflow_schedule_files.ScheduleFileError(
                "Could not check the current device resource budget."
            )
        try:
            resource_check(total)
        except strict_workflow.WorkflowValidationError as error:
            raise workflow_schedule_files.ScheduleFileError(str(error)) from error
    elif total > MAX_SCAN_BYTES:
        raise workflow_schedule_files.ScheduleFileError("Folder scan exceeds the 200 MiB limit.")


def _entries(folder):
    entries = {}
    with os.scandir(folder) as scan:
        for entry in scan:
            if Path(entry.name).suffix.lower() not in workflow_schedule_files.INPUT_SUFFIXES:
                continue
            info = entry.stat(follow_symlinks=False)
            if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise workflow_schedule_files.ScheduleFileError("A supported input in the folder is redirected.")
            if not stat.S_ISREG(info.st_mode):
                continue
            key = Path(entry.name).stem.casefold()
            if key in entries:
                raise workflow_schedule_files.ScheduleFileError(f"Folder contains ambiguous matching names: {entry.name}")
            entries[key] = (str(Path(folder) / entry.name), info)
            if len(entries) > MAX_FILES:
                raise workflow_schedule_files.ScheduleFileError("An input folder contains more than 1000 supported files.")
    return entries


def freshness_issues(inputs, now_timestamp, max_age_hours):
    issues = []
    for index, item in enumerate(inputs):
        if item["kind"] not in {"local", "folder"}:
            continue
        try:
            if item["kind"] == "folder":
                with workflow_delivery_windows.open_folder(item["path"], item["folder_identity"]):
                    entries = _entries(item["path"])
                    modified = max((info.st_mtime for _, info in entries.values()), default=None)
            else:
                path = workflow_schedule_files.local_path(item["path"], directory=False)
                with path.open("rb") as file:
                    workflow_schedule_files._check_open_file(file, path)
                    modified = os.fstat(file.fileno()).st_mtime
            if modified is None:
                status = "empty"
            elif modified > now_timestamp + 120:
                status = "future_timestamp"
            elif now_timestamp - modified > max_age_hours * 3600:
                status = "stale"
            else:
                continue
        except (OSError, workflow_delivery_windows.DeliveryError, workflow_schedule_files.ScheduleFileError):
            status = "unavailable"
        issues.append({"input": index + 1, "status": status})
    return issues


def read_candidate(inputs, key, read_other, *, allow_large_csv=False, resource_check=None):
    """Read one explicitly identified folder set and recheck it did not change."""
    try:
        with ExitStack() as stack:
            folders = {}
            for index, item in enumerate(inputs):
                if item["kind"] == "folder":
                    stack.enter_context(workflow_delivery_windows.open_folder(item["path"], item["folder_identity"]))
                    folders[index] = _entries(item["path"])
            if 0 not in folders or key not in folders[0]:
                raise workflow_schedule_files.ScheduleFileError("The scheduled input is no longer available for review.")
            paths = {}
            for index, entries in folders.items():
                if key not in entries:
                    raise workflow_schedule_files.ScheduleFileError(f"No matching input {index + 1} is available for review.")
                paths[index] = entries[key]
            contents, fingerprints = [], []
            total = 0
            for index, item in enumerate(inputs):
                if index in paths:
                    path, info = paths[index]
                    if time.time_ns() - info.st_mtime_ns < SETTLE_SECONDS * 1_000_000_000:
                        raise FolderWaiting(f"Waiting for {Path(path).name} to remain unchanged for at least 60 seconds.")
                    data = workflow_schedule_files.read_input(path, allow_large_csv=allow_large_csv, resource_check=resource_check)
                    after = os.stat(path, follow_symlinks=False)
                    if (info.st_size, info.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                        raise FolderWaiting(f"Waiting for {Path(path).name} to finish changing.")
                    total += len(data)
                    _check_scan_size(total, allow_large_csv, resource_check)
                elif item["kind"] == "local":
                    data = workflow_schedule_files.read_input(item["path"], allow_large_csv=allow_large_csv, resource_check=resource_check)
                else:
                    data = read_other(item)
                contents.append(data)
                digest = hashlib.sha256()
                if index in paths:
                    digest.update(Path(paths[index][0]).name.casefold().encode("utf-8", "surrogatepass"))
                    digest.update(b"\0")
                digest.update(data)
                fingerprints.append(digest.hexdigest())
            signature = hashlib.sha256("\0".join(fingerprints).encode("ascii")).hexdigest()
            return {"key": key, "signature": signature, "contents": contents,
                    "names": [paths[index][0] if index in paths else item["path"]
                              for index, item in enumerate(inputs)]}
    except workflow_delivery_windows.DeliveryError as error:
        raise workflow_schedule_files.ScheduleFileError(str(error)) from error
    except OSError as error:
        raise workflow_schedule_files.ScheduleFileError("Could not read the scheduled input for review.") from error


def next_changed(inputs, ledger, read_vault, *, allow_large_csv=False, resource_check=None, after_key=None,
                 preferred_key=None):
    """Return one changed matched set and its bytes, or None after a complete scan."""
    try:
        with ExitStack() as stack:
            folders = {}
            for index, item in enumerate(inputs):
                if item["kind"] == "folder":
                    stack.enter_context(workflow_delivery_windows.open_folder(item["path"], item["folder_identity"]))
                    folders[index] = _entries(item["path"])
            main = folders[0]
            remaining = set(main)
            total = 0
            keys = sorted(main)
            if preferred_key in main:
                keys = [preferred_key] + [key for key in keys if key != preferred_key]
            if after_key is not None:
                if preferred_key not in main:
                    keys = [key for key in keys if key > after_key] + [key for key in keys if key <= after_key]
            waiting = None
            for key in keys:
                paths = {}
                for index, entries in folders.items():
                    if key not in entries:
                        raise workflow_schedule_files.ScheduleFileError(f"No matching input {index + 1} for {Path(main[key][0]).name}.")
                    paths[index] = entries[key]
                contents = []
                fingerprints = []
                try:
                    for index, item in enumerate(inputs):
                        if index in paths:
                            path, info = paths[index]
                            if time.time_ns() - info.st_mtime_ns < SETTLE_SECONDS * 1_000_000_000:
                                raise FolderWaiting(f"Waiting for {Path(path).name} to remain unchanged for at least 60 seconds.")
                            data = workflow_schedule_files.read_input(path, allow_large_csv=allow_large_csv, resource_check=resource_check)
                            after = os.stat(path, follow_symlinks=False)
                            if (info.st_size, info.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                                raise FolderWaiting(f"Waiting for {Path(path).name} to finish changing.")
                            total += len(data)
                            _check_scan_size(total, allow_large_csv, resource_check)
                        elif item["kind"] == "local":
                            data = workflow_schedule_files.read_input(item["path"], allow_large_csv=allow_large_csv, resource_check=resource_check)
                        else:
                            data = read_vault(item)
                        contents.append(data)
                        digest = hashlib.sha256()
                        if index in paths:
                            digest.update(Path(paths[index][0]).name.casefold().encode("utf-8", "surrogatepass"))
                            digest.update(b"\0")
                        digest.update(data)
                        fingerprints.append(digest.hexdigest())
                except FolderWaiting as error:
                    waiting = waiting or error
                    continue
                signature = hashlib.sha256("\0".join(fingerprints).encode("ascii")).hexdigest()
                if ledger.get(key) != signature:
                    return {"key": key, "signature": signature, "contents": contents,
                            "names": [paths[index][0] if index in paths else item["path"]
                                      for index, item in enumerate(inputs)]}, remaining
            if waiting:
                raise waiting
            return None, remaining
    except workflow_delivery_windows.DeliveryError as error:
        raise workflow_schedule_files.ScheduleFileError(str(error)) from error
    except OSError as error:
        raise workflow_schedule_files.ScheduleFileError("Could not scan an input folder.") from error
