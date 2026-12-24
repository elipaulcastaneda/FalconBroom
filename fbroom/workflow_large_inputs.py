"""Resource and workflow restrictions for opt-in large scheduled CSV inputs."""

import ctypes
import csv
import base64
import binascii
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from ctypes import wintypes

from . import strict_workflow

MAX_INPUT_BYTES = 100 * 1024 * 1024
MAX_OUTPUT_BYTES = 20 * 1024 * 1024
MAX_CELLS = 1_000_000
WORKER_MEMORY_BYTES = 256 * 1024 * 1024
WORKER_TIMEOUT_SECONDS = 180
RESERVE_BYTES = 384 * 1024 * 1024
MIN_AVAILABLE_DISK = 512 * 1024 * 1024


class _RowSummary:
    def __init__(self, count):
        self.count = count

    def __len__(self):
        return self.count

class WorkerTable:
    def __init__(self, columns, count, raw, delimiter, content=None):
        self.columns = columns
        self.rows = _RowSummary(count)
        self.raw = raw
        self.delimiter = delimiter
        self.content = content
        self.row_ids = self.column_ids = self.structural_edits = None


def inspect(data, delimiter):
    result, _ = run_worker(data, {"delimiter": delimiter, "output": False})
    return WorkerTable(result["input_columns"], result["input_rows"], data, delimiter)


def transform(table, expected, mapping, steps):
    result, _ = run_worker(table.raw, {
        "delimiter": table.delimiter, "expected_columns": expected,
        "mapping": mapping, "steps": steps, "output": True,
    })
    try:
        content = base64.b64decode(result["content"], validate=True)
    except (binascii.Error, KeyError, TypeError, ValueError) as error:
        raise strict_workflow.WorkflowValidationError("The large-input worker returned invalid output.") from error
    if len(content) > MAX_OUTPUT_BYTES:
        raise strict_workflow.WorkflowValidationError("The large-input worker returned an oversized output.")
    output = WorkerTable(result["output_columns"], result["output_rows"], None, table.delimiter, content)
    return output, result["steps"]


class _MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
        ("total_physical", ctypes.c_uint64), ("available_physical", ctypes.c_uint64),
        ("total_pagefile", ctypes.c_uint64), ("available_pagefile", ctypes.c_uint64),
        ("total_virtual", ctypes.c_uint64), ("available_virtual", ctypes.c_uint64),
        ("available_extended_virtual", ctypes.c_uint64),
    ]


def _available_memory():
    if os.name != "nt":
        raise strict_workflow.WorkflowValidationError("Large scheduled inputs require Windows.")
    status = _MemoryStatus()
    status.length = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("Could not check available memory.")
    return status.available_physical, status.available_pagefile


def check_resources(paths, input_size=0):
    available_physical, available_commit = _available_memory()
    if not 0 <= input_size <= MAX_INPUT_BYTES + 1024 * 1024:
        raise strict_workflow.WorkflowValidationError("The scheduled input exceeds 100 MiB.")
    physical_required = RESERVE_BYTES + WORKER_MEMORY_BYTES + 2 * input_size
    commit_required = RESERVE_BYTES + WORKER_MEMORY_BYTES + 4 * input_size
    if available_physical < physical_required or available_commit < commit_required:
        raise strict_workflow.WorkflowValidationError(
            "Not enough available memory or commit space for this scheduled input."
        )
    for path in paths:
        if shutil.disk_usage(path).free < MIN_AVAILABLE_DISK:
            raise strict_workflow.WorkflowValidationError(
                "Large scheduled inputs need at least 512 MiB of free space in the vault."
            )


class _BasicLimit(ctypes.Structure):
    _fields_ = [
        ("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
        ("flags", wintypes.DWORD), ("min_working", ctypes.c_size_t),
        ("max_working", ctypes.c_size_t), ("active_processes", wintypes.DWORD),
        ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
        ("scheduling", wintypes.DWORD),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in (
        "read_ops", "write_ops", "other_ops", "read_bytes", "write_bytes", "other_bytes",
    )]


class _ExtendedLimit(ctypes.Structure):
    _fields_ = [
        ("basic", _BasicLimit), ("io", _IoCounters), ("process_memory", ctypes.c_size_t),
        ("job_memory", ctypes.c_size_t), ("peak_process_memory", ctypes.c_size_t),
        ("peak_job_memory", ctypes.c_size_t),
    ]


def run_worker(data, options):
    if os.name != "nt" or len(data) > MAX_INPUT_BYTES:
        raise strict_workflow.WorkflowValidationError("Unsupported large scheduled input.")
    metadata = json.dumps(options, ensure_ascii=True).encode("ascii") + b"\n"
    if len(metadata) > 1024 * 1024:
        raise strict_workflow.WorkflowValidationError("The large-input workflow settings are too large.")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
    kernel.QueryInformationJobObject.restype = wintypes.BOOL
    kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.TerminateJobObject.restype = wintypes.BOOL
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    kernel.IsProcessInJob.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise OSError("Could not create the large-input worker job.")
    process = None
    communicator = None
    assigned = False
    try:
        limit = _ExtendedLimit()
        limit.basic.flags = 0x2000 | 0x200
        limit.job_memory = WORKER_MEMORY_BYTES
        if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limit), ctypes.sizeof(limit)):
            raise OSError("Could not limit the large-input worker.")
        command = ([sys.executable, "--workflow-csv-worker"] if getattr(sys, "frozen", False)
                   else [sys.executable, "-m", "fbroom.sidecar", "--workflow-csv-worker"])
        env = os.environ.copy()
        for key in list(env):
            if key.upper().startswith(("FALCONBROOM_", "SUPABASE_")):
                del env[key]
        process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(Path(__file__).resolve().parent.parent), env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if not kernel.AssignProcessToJobObject(job, wintypes.HANDLE(process._handle)):
            raise OSError("Could not isolate the large-input worker.")
        assigned = True
        ready = []

        def read_ready():
            try:
                ready.append(process.stdout.readline(4096))
            except OSError:
                ready.append(b"")

        reader = threading.Thread(target=read_ready, daemon=True)
        reader.start()
        reader.join(timeout=60)
        if reader.is_alive():
            raise strict_workflow.WorkflowValidationError("The large-input worker did not start in time.")
        try:
            handshake = json.loads(ready[0])
            pid = handshake["ready"]
            if type(pid) is not int or not 1 <= pid <= 0xFFFFFFFF:
                raise ValueError("Invalid worker process identifier")
        except (IndexError, KeyError, TypeError, ValueError, UnicodeDecodeError) as error:
            raise strict_workflow.WorkflowValidationError("The large-input worker failed to start.") from error
        worker = kernel.OpenProcess(0x1000, False, pid)
        if not worker:
            raise OSError("Could not verify the large-input worker process.")
        try:
            contained = wintypes.BOOL()
            if not kernel.IsProcessInJob(worker, job, ctypes.byref(contained)) or not contained.value:
                raise OSError("The large-input worker is not inside its memory-limited job.")
        finally:
            kernel.CloseHandle(worker)
        communication = []

        def communicate():
            try:
                process.stdin.write(metadata)
                process.stdin.flush()
                communication.append((process.communicate(input=data), None))
            except OSError as error:
                communication.append((None, error))

        communicator = threading.Thread(target=communicate, daemon=True)
        communicator.start()
        communicator.join(timeout=WORKER_TIMEOUT_SECONDS)
        if communicator.is_alive():
            raise strict_workflow.WorkflowValidationError("The large-input worker timed out.")
        if not communication:
            raise strict_workflow.WorkflowValidationError("The large-input worker communication failed.")
        response_data, error = communication[0]
        if error is not None:
            raise strict_workflow.WorkflowValidationError("The large-input worker stopped unexpectedly.") from error
        stdout, _ = response_data
        if not kernel.QueryInformationJobObject(job, 9, ctypes.byref(limit), ctypes.sizeof(limit), None):
            raise OSError("Could not measure the large-input worker.")
        if len(stdout) > 32 * 1024 * 1024:
            raise strict_workflow.WorkflowValidationError("The large-input worker returned too much data.")
        try:
            response = json.loads(stdout)
        except (ValueError, UnicodeDecodeError) as error:
            raise strict_workflow.WorkflowValidationError("The large-input worker failed or exceeded its memory limit.") from error
        if process.returncode:
            message = response.get("error") if isinstance(response, dict) else None
            raise strict_workflow.WorkflowValidationError(message or "The large-input worker failed.")
        if not isinstance(response, dict) or not isinstance(response.get("result"), dict):
            raise strict_workflow.WorkflowValidationError("The large-input worker returned an invalid response.")
        return response["result"], limit.peak_job_memory
    finally:
        if process is not None and process.poll() is None:
            if assigned:
                if not kernel.TerminateJobObject(job, 1):
                    process.terminate()
            else:
                process.terminate()
            process.wait()
        if communicator is not None:
            communicator.join(timeout=5)
        if process is not None and (communicator is None or not communicator.is_alive()):
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None and not stream.closed:
                    stream.close()
        kernel.CloseHandle(job)


def validate_workflow(workflow, inputs):
    if (len(inputs) != 1 or inputs[0]["kind"] not in {"local", "folder"}
            or workflow.get("join_template") or workflow.get("additional_join_templates")
            or workflow.get("branch_graph") or workflow.get("quality_rules")
            or workflow.get("sheet_steps") or workflow.get("sheet_quality_rules")
            or workflow.get("post_steps")):
        raise strict_workflow.WorkflowValidationError(
            "Large CSV schedules require one local file or folder and no joins, branches, or quality rules."
        )
    for step in workflow["steps"]:
        action = step.get("action")
        if action not in {"normalize", "rename", "drop_column", "delete_row", "delete_rows_where"}:
            raise strict_workflow.WorkflowValidationError(
                "Large CSV schedules support only trim, rename, drop column, and delete row steps."
            )
        if action == "normalize" and (step.get("params") or {}).get("case", "lower") != "trim":
            raise strict_workflow.WorkflowValidationError("Large CSV schedules only support trim normalization.")


def validate_output(table):
    class Counter:
        size = 0

        def write(self, text):
            self.size += len(text.encode("utf-8"))
            if self.size > MAX_OUTPUT_BYTES:
                raise strict_workflow.WorkflowValidationError(
                    "Large CSV schedule output exceeds the 20 MiB output limit."
                )
            return len(text)

    writer = csv.writer(Counter(), lineterminator="\n")
    writer.writerow(table.columns)
    writer.writerows(table.rows)
