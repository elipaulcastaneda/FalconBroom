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
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from ctypes import wintypes

from . import strict_workflow

MAX_INPUT_BYTES = 100 * 1024 * 1024
MAX_OUTPUT_BYTES = 20 * 1024 * 1024
MAX_CELLS = 1_000_000
WORKER_MEMORY_BYTES = 256 * 1024 * 1024
MIN_WORKER_MEMORY_BYTES = WORKER_MEMORY_BYTES
WORKER_TIMEOUT_SECONDS = 180
RESERVE_BYTES = 384 * 1024 * 1024
MIN_AVAILABLE_DISK = 512 * 1024 * 1024
MIN_OUTPUT_BYTES = 1024 * 1024


@dataclass(frozen=True)
class ResourceLimits:
    max_input_bytes: int
    max_output_bytes: int
    worker_memory_bytes: int


class _RowSummary:
    def __init__(self, count):
        self.count = count

    def __len__(self):
        return self.count


class WorkerTable:
    def __init__(self, columns, count, raw, delimiter, content=None,
                 max_output_bytes=MAX_OUTPUT_BYTES, worker_memory_bytes=WORKER_MEMORY_BYTES,
                 resource_paths=None):
        self.columns = columns
        self.rows = _RowSummary(count)
        self.raw = raw
        self.delimiter = delimiter
        self.content = content
        self.max_output_bytes = max_output_bytes
        self.worker_memory_bytes = worker_memory_bytes
        self.resource_paths = resource_paths
        self.row_ids = self.column_ids = self.structural_edits = None


def inspect(data, delimiter, *, max_output_bytes=MAX_OUTPUT_BYTES,
            worker_memory_bytes=WORKER_MEMORY_BYTES, resource_paths=None):
    result, _ = run_worker(data, {
        "delimiter": delimiter, "output": False,
        "max_output_bytes": max_output_bytes, "worker_memory_bytes": worker_memory_bytes,
    }, resource_paths=resource_paths)
    return WorkerTable(
        result["input_columns"], result["input_rows"], data, delimiter,
        max_output_bytes=max_output_bytes, worker_memory_bytes=worker_memory_bytes,
        resource_paths=resource_paths,
    )


def transform(table, expected, mapping, steps):
    result, _ = run_worker(table.raw, {
        "delimiter": table.delimiter, "expected_columns": expected,
        "mapping": mapping, "steps": steps, "output": True,
        "max_output_bytes": table.max_output_bytes,
        "worker_memory_bytes": table.worker_memory_bytes,
    }, resource_paths=table.resource_paths)
    try:
        content = base64.b64decode(result["content"], validate=True)
    except (binascii.Error, KeyError, TypeError, ValueError) as error:
        raise strict_workflow.WorkflowValidationError("The large-input worker returned invalid output.") from error
    if len(content) > table.max_output_bytes:
        raise strict_workflow.WorkflowValidationError("The large-input worker returned an oversized output.")
    output = WorkerTable(
        result["output_columns"], result["output_rows"], None, table.delimiter, content,
        table.max_output_bytes, table.worker_memory_bytes, table.resource_paths,
    )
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
    if os.name == "nt":
        status = _MemoryStatus()
        status.length = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise OSError("Could not check available memory.")
        return status.available_physical, status.available_pagefile
    if sys.platform.startswith("linux"):
        try:
            available = None
            for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
                if line.startswith("MemAvailable:"):
                    available = int(line.split()[1]) * 1024
                    break
            if available is None:
                raise OSError("Could not read available system memory.")
            for limit_path, current_path in (
                (Path("/sys/fs/cgroup/memory.max"), Path("/sys/fs/cgroup/memory.current")),
                (Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"),
                 Path("/sys/fs/cgroup/memory/memory.usage_in_bytes")),
            ):
                if not limit_path.is_file() or not current_path.is_file():
                    continue
                limit_value = limit_path.read_text(encoding="ascii").strip()
                if limit_value == "max":
                    continue
                limit = int(limit_value)
                current = int(current_path.read_text(encoding="ascii").strip())
                if 0 < limit < 2**60:
                    available = min(available, max(0, limit - current))
                    break
            return available, available
        except (OSError, ValueError, IndexError) as error:
            raise OSError("Could not check available container memory.") from error
    raise strict_workflow.WorkflowValidationError("Large scheduled inputs require Windows or Linux.")


def _resource_limits_from(available_physical, available_commit, available_disk, input_size=0):
    if input_size < 0:
        raise strict_workflow.WorkflowValidationError("The scheduled input size is invalid.")
    minimum_output_memory = MIN_OUTPUT_BYTES * 4
    minimum_worker = MIN_WORKER_MEMORY_BYTES
    physical_input_budget = available_physical - RESERVE_BYTES - minimum_worker - minimum_output_memory
    commit_input_budget = available_commit - RESERVE_BYTES - minimum_worker - minimum_output_memory
    disk_input_budget = available_disk - MIN_AVAILABLE_DISK - 2 * MIN_OUTPUT_BYTES
    max_input = max(0, min(
        physical_input_budget // 2,
        commit_input_budget // 4,
        disk_input_budget // 2,
    ))
    if input_size > max_input:
        raise strict_workflow.WorkflowValidationError(
            "The input exceeds the current memory and storage budget. Free resources or increase the server capacity."
        )

    physical_remaining = available_physical - RESERVE_BYTES - 2 * input_size
    commit_remaining = available_commit - RESERVE_BYTES - 4 * input_size
    worker_budget = min(physical_remaining, commit_remaining)
    if worker_budget < minimum_worker + minimum_output_memory:
        raise strict_workflow.WorkflowValidationError(
            "Not enough available memory or commit space for this scheduled input."
        )
    worker_memory = max(minimum_worker, worker_budget // 2)
    parent_output_budget = worker_budget - worker_memory
    disk_output_budget = available_disk - MIN_AVAILABLE_DISK - input_size
    max_output = min(
        worker_memory // 3,
        parent_output_budget // 4,
        max(0, disk_output_budget // 2),
    )
    if max_output < MIN_OUTPUT_BYTES:
        raise strict_workflow.WorkflowValidationError(
            "Not enough available memory or storage for workflow output."
        )
    return ResourceLimits(max_input, max_output, worker_memory)


def max_upload_size(paths):
    available_physical, available_commit = _available_memory()
    available_disk = min(shutil.disk_usage(path).free for path in paths)
    return _resource_limits_from(
        available_physical, available_commit, available_disk,
    ).max_input_bytes


def check_resources(paths, input_size=0):
    available_physical, available_commit = _available_memory()
    available_disk = min(shutil.disk_usage(path).free for path in paths)
    if available_disk < MIN_AVAILABLE_DISK:
        raise strict_workflow.WorkflowValidationError(
            "Large scheduled inputs need at least 512 MiB of free space in the vault."
        )
    return _resource_limits_from(available_physical, available_commit, available_disk, input_size)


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


def run_worker(data, options, *, resource_paths=None):
    if os.name != "nt" and not sys.platform.startswith("linux"):
        raise strict_workflow.WorkflowValidationError("Unsupported large scheduled input.")
    limits = check_resources(resource_paths or [Path(tempfile.gettempdir())], len(data))
    options = {
        **options,
        "max_output_bytes": min(options.get("max_output_bytes", limits.max_output_bytes),
                                limits.max_output_bytes),
        "worker_memory_bytes": min(options.get("worker_memory_bytes", limits.worker_memory_bytes),
                                   limits.worker_memory_bytes),
    }
    if sys.platform.startswith("linux"):
        return _run_linux_worker(data, options)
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
        limit.job_memory = options["worker_memory_bytes"]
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
        response_limit = options["max_output_bytes"] * 2 + 2 * 1024 * 1024
        if len(stdout) > response_limit:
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


def _linux_worker_rss(pid):
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="ascii").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return 0
    return 0


def _run_linux_worker(data, options):
    metadata = json.dumps(options, ensure_ascii=True).encode("ascii") + b"\n"
    if len(metadata) > 1024 * 1024:
        raise strict_workflow.WorkflowValidationError("The large-input workflow settings are too large.")
    command = [sys.executable, "-m", "fbroom.sidecar", "--workflow-csv-worker"]
    env = os.environ.copy()
    for key in list(env):
        if key.upper().startswith(("FALCONBROOM_", "SUPABASE_")):
            del env[key]
    worker_memory = options["worker_memory_bytes"]
    env["FALCONBROOM_CSV_WORKER_MEMORY_BYTES"] = str(worker_memory)
    env["FALCONBROOM_CSV_WORKER_CPU_SECONDS"] = str(WORKER_TIMEOUT_SECONDS)
    process = None
    communicator = None
    try:
        process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(Path(__file__).resolve().parent.parent), env=env, start_new_session=True,
        )
        peak_memory = _linux_worker_rss(process.pid)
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
            if handshake.get("ready") != process.pid:
                raise ValueError("Invalid worker process identifier")
        except (IndexError, AttributeError, TypeError, ValueError, UnicodeDecodeError) as error:
            raise strict_workflow.WorkflowValidationError("The large-input worker failed to start.") from error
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
        deadline = time.monotonic() + WORKER_TIMEOUT_SECONDS
        while communicator.is_alive() and time.monotonic() < deadline:
            peak_memory = max(peak_memory, _linux_worker_rss(process.pid))
            communicator.join(timeout=0.05)
        if communicator.is_alive():
            process.kill()
            communicator.join(timeout=5)
            raise strict_workflow.WorkflowValidationError("The large-input worker timed out.")
        peak_memory = max(peak_memory, _linux_worker_rss(process.pid))
        if not communication:
            raise strict_workflow.WorkflowValidationError("The large-input worker communication failed.")
        response_data, error = communication[0]
        if error is not None:
            raise strict_workflow.WorkflowValidationError("The large-input worker stopped unexpectedly.") from error
        stdout, _ = response_data
        response_limit = options["max_output_bytes"] * 2 + 2 * 1024 * 1024
        if len(stdout) > response_limit:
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
        return response["result"], min(peak_memory, worker_memory)
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait()
        if communicator is not None:
            communicator.join(timeout=5)
        if process is not None and (communicator is None or not communicator.is_alive()):
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None and not stream.closed:
                    stream.close()


def validate_workflow(workflow, inputs):
    if (len(inputs) != 1 or inputs[0]["kind"] not in {"local", "folder", "vault", "helper_folder", "helper_file"}
            or workflow.get("join_template") or workflow.get("additional_join_templates")
            or workflow.get("branch_graph") or workflow.get("quality_rules")
            or workflow.get("sheet_steps") or workflow.get("sheet_quality_rules")
            or workflow.get("post_steps")):
        raise strict_workflow.WorkflowValidationError(
            "Large CSV schedules require one CSV/TSV file or monitored folder and no joins, branches, or quality rules."
        )
    source_path = inputs[0].get("sample_path") if inputs[0]["kind"] == "folder" else inputs[0].get("path")
    if source_path is not None and Path(source_path).suffix.lower() not in {".csv", ".tsv"}:
        raise strict_workflow.WorkflowValidationError("Large schedules accept CSV or TSV files only.")
    for step in workflow["steps"]:
        action = step.get("action")
        if action not in {"normalize", "rename", "drop_column", "delete_row", "delete_rows_where"}:
            raise strict_workflow.WorkflowValidationError(
                "Large CSV schedules support only trim, rename, drop column, and delete row steps."
            )
        if action == "normalize" and (step.get("params") or {}).get("case", "lower") != "trim":
            raise strict_workflow.WorkflowValidationError("Large CSV schedules only support trim normalization.")


def validate_output(table):
    output_limit = getattr(table, "max_output_bytes", MAX_OUTPUT_BYTES)

    class Counter:
        size = 0

        def write(self, text):
            self.size += len(text.encode("utf-8"))
            if self.size > output_limit:
                raise strict_workflow.WorkflowValidationError(
                    "Large CSV schedule output exceeds the available output budget."
                )
            return len(text)

    writer = csv.writer(Counter(), lineterminator="\n")
    writer.writerow(table.columns)
    writer.writerows(table.rows)
