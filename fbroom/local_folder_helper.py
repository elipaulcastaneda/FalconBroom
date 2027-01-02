"""Windows loopback helper that snapshots approved local inputs into the cloud vault."""

import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import stat
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx
import keyring
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import workflow_delivery_windows, workflow_sqlite
from .workflow_local_paths import MAX_BYTES, local_path, read_local_input


logger = logging.getLogger("fbroom.local_folder_helper")
PORT = 47652
SERVICE_NAME = "FalconBroom Local Folder Helper"
POLL_SECONDS = 15
SETTLE_SECONDS = 60
MAX_FILES = 1000
INPUT_SUFFIXES = {".csv", ".tsv", ".json", ".parquet", ".xlsx"}
SQLITE_SUFFIXES = workflow_sqlite.SQLITE_SUFFIXES
ALLOWED_ORIGINS = {
    value.strip().rstrip("/")
    for value in os.environ.get(
        "FALCONBROOM_HELPER_ALLOWED_ORIGINS",
        "https://falconbroom.com",
    ).split(",")
    if value.strip()
}


def _config_path() -> Path:
    root = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if not root:
        root = str(Path.home() / ".local" / "share")
    return Path(root) / "FalconBroom" / "LocalFolderHelper" / "settings.json"


_CONFIG_PATH = _config_path()
_CONFIG_LOCK = threading.RLock()
_PAIR_CODE = f"{int.from_bytes(os.urandom(4), 'big') % 100000000:08d}"
_PAIR_EXPIRES = time.time() + 600
_PAIR_FAILURES = 0
_LAST_ERROR = ""
_stop = asyncio.Event()


def _read_config() -> dict:
    with _CONFIG_LOCK:
        try:
            value = json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {
                "files": [], "folders": [], "sqlite_databases": [],
                "delivery_folders": [], "stability": {}, "seen": {}, "pending": {},
            }
        except (OSError, ValueError) as error:
            raise RuntimeError("Local helper settings are unavailable or invalid") from error
        if not isinstance(value, dict):
            raise RuntimeError("Local helper settings are invalid")
        value.setdefault("folders", [])
        value.setdefault("files", [])
        value.setdefault("sqlite_databases", [])
        value.setdefault("delivery_folders", [])
        value.setdefault("stability", {})
        value.setdefault("seen", {})
        value.setdefault("pending", {})
        return value


def _write_config(value: dict) -> None:
    with _CONFIG_LOCK:
        _CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        temporary = _CONFIG_PATH.with_name(f".{_CONFIG_PATH.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_text(json.dumps(value, ensure_ascii=True), encoding="utf-8")
            os.replace(temporary, _CONFIG_PATH)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass


def _api_url(value: str) -> str:
    if not isinstance(value, str) or len(value) > 512:
        raise ValueError("Enter a valid HTTPS API address")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("The helper accepts only an absolute HTTPS API address")
    if parsed.path not in ("", "/"):
        raise ValueError("The API address must not include a path")
    return value.rstrip("/")


def _credential(device_id: str) -> str:
    token = keyring.get_password(SERVICE_NAME, device_id)
    if not token:
        raise RuntimeError("The paired helper credential is missing from Windows Credential Manager")
    return token


def _headers(config: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {_credential(config['device_id'])}"}


def _choose_folder(title: str = "Choose a folder FalconBroom may monitor") -> str | None:
    import tkinter
    from tkinter import filedialog

    root = tkinter.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        selected = filedialog.askdirectory(parent=root, title=title)
        return selected or None
    finally:
        root.destroy()


def _choose_input_file() -> str | None:
    import tkinter
    from tkinter import filedialog

    root = tkinter.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        selected = filedialog.askopenfilename(
            parent=root, title="Choose a local input FalconBroom may monitor",
            filetypes=[("Workflow inputs", "*.csv *.tsv *.json *.parquet *.xlsx")],
        )
        return selected or None
    finally:
        root.destroy()


def _validated_folder(path_value: str, expected_identity: dict | None = None) -> tuple[Path, dict]:
    path = local_path(path_value, directory=True)
    try:
        identity = workflow_delivery_windows.folder_identity(str(path))
    except workflow_delivery_windows.DeliveryError as error:
        raise ValueError(str(error)) from error
    if expected_identity is not None and identity != expected_identity:
        raise ValueError("The monitored folder changed identity; remove and add it again.")
    return path, identity


def _file_identity(path: Path) -> dict[str, str]:
    try:
        info = path.stat(follow_symlinks=False)
    except OSError as error:
        raise ValueError("The selected local file is unavailable") from error
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Redirected local files are not supported")
    return {"device": str(info.st_dev), "file_id": str(info.st_ino)}


def _validated_file(path_value: str, expected_identity: dict | None = None) -> tuple[Path, dict[str, str]]:
    path = local_path(path_value, directory=False, suffixes=INPUT_SUFFIXES)
    identity = _file_identity(path)
    if expected_identity is not None and identity != expected_identity:
        raise ValueError("The monitored file changed identity; remove and add it again.")
    return path, identity


def _folder_entries(folder: Path, allow_large_csv: bool = False) -> dict[str, tuple[Path, os.stat_result]]:
    entries = {}
    suffixes = {".csv", ".tsv"} if allow_large_csv else INPUT_SUFFIXES
    with os.scandir(folder) as contents:
        for entry in contents:
            path = Path(entry.path)
            suffix = path.suffix.lower()
            if suffix not in suffixes:
                continue
            try:
                info = entry.stat(follow_symlinks=False)
                local_path(str(path), directory=False, suffixes=suffixes)
            except (OSError, ValueError) as error:
                raise ValueError("A monitored folder contains an unavailable or redirected input") from error
            if not stat.S_ISREG(info.st_mode):
                continue
            key = path.stem.casefold()
            if key in entries:
                raise ValueError(f"Folder contains ambiguous matching filenames for {path.stem}")
            if not allow_large_csv and info.st_size > MAX_BYTES:
                raise ValueError(f"{path.name} exceeds the 20 MiB local-helper limit")
            entries[key] = (path, info)
            if len(entries) > MAX_FILES:
                raise ValueError("A monitored folder contains more than 1000 supported files")
    return entries


def _sqlite_identity(path: Path) -> dict[str, str]:
    try:
        info = path.stat(follow_symlinks=False)
    except OSError as error:
        raise ValueError("The selected SQLite database is unavailable") from error
    if not stat.S_ISREG(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("Redirected SQLite database files are not supported")
    return {"device": str(info.st_dev), "file_id": str(info.st_ino)}


def _validated_sqlite_database(path_value: str, expected_identity: dict | None = None) -> tuple[Path, dict[str, str]]:
    path = local_path(path_value, directory=False, suffixes=SQLITE_SUFFIXES)
    identity = _sqlite_identity(path)
    if expected_identity is not None and identity != expected_identity:
        raise ValueError("The SQLite database changed identity; remove and add it again.")
    return path, identity


def _choose_sqlite_database() -> str | None:
    import tkinter
    from tkinter import filedialog

    root = tkinter.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        selected = filedialog.askopenfilename(
            parent=root, title="Choose a SQLite database FalconBroom may read",
            filetypes=[("SQLite databases", "*.db *.sqlite *.sqlite3")],
        )
        return selected or None
    finally:
        root.destroy()


class PairRequest(BaseModel):
    pairing_code: str
    api_url: str
    access_token: str
    account_id: str
    device_name: str


class SQLiteSnapshotRequest(BaseModel):
    table_name: str


app = FastAPI(title="FalconBroom Local Folder Helper", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(ALLOWED_ORIGINS),
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-FalconBroom-Local-Helper"],
    max_age=300,
)


@app.middleware("http")
async def localhost_access_controls(request: Request, call_next):
    host = request.headers.get("host", "").lower()
    client = request.client.host if request.client else ""
    origin = request.headers.get("origin", "").rstrip("/")
    try:
        loopback = ipaddress.ip_address(client).is_loopback
    except ValueError:
        loopback = False
    if not loopback or host not in {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}:
        return JSONResponse({"detail": "Loopback access only"}, status_code=403)
    if origin not in ALLOWED_ORIGINS:
        return JSONResponse({"detail": "Untrusted website origin"}, status_code=403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/v1/status")
def status():
    global _PAIR_CODE, _PAIR_EXPIRES, _PAIR_FAILURES
    try:
        config = _read_config()
    except RuntimeError as error:
        return JSONResponse({"running": True, "error": str(error)}, status_code=503)
    paired = bool(config.get("device_id") and keyring.get_password(SERVICE_NAME, config["device_id"]))
    if not paired and time.time() > _PAIR_EXPIRES:
        _PAIR_CODE = f"{int.from_bytes(os.urandom(4), 'big') % 100000000:08d}"
        _PAIR_EXPIRES = time.time() + 600
        _PAIR_FAILURES = 0
    return {
        "running": True, "paired": paired, "device_id": config.get("device_id") if paired else None,
        "pairing_code": _PAIR_CODE if not paired and time.time() < _PAIR_EXPIRES else None,
        "pairing_expires_at": datetime.fromtimestamp(_PAIR_EXPIRES, timezone.utc).isoformat(),
        "files": [{"id": item["id"], "name": item["name"]} for item in config["files"]],
        "folders": [{"id": item["id"], "name": item["name"]} for item in config["folders"]],
        "sqlite_databases": [
            {"id": item["id"], "name": item["name"]} for item in config["sqlite_databases"]
        ],
        "last_error": _LAST_ERROR or None,
    }


@app.post("/v1/pair")
async def pair(spec: PairRequest):
    global _PAIR_CODE, _PAIR_EXPIRES, _PAIR_FAILURES
    if _PAIR_FAILURES >= 5 or time.time() > _PAIR_EXPIRES or not re.fullmatch(r"\d{8}", _PAIR_CODE):
        raise HTTPException(status_code=429, detail="Pairing is unavailable. Restart the helper to generate a new code.")
    if not re.fullmatch(r"\d{8}", spec.pairing_code) or not secrets.compare_digest(spec.pairing_code, _PAIR_CODE):
        _PAIR_FAILURES += 1
        raise HTTPException(status_code=401, detail="The pairing code is incorrect.")
    config = _read_config()
    if config.get("device_id"):
        raise HTTPException(status_code=409, detail="This helper is already paired. Revoke it before pairing again.")
    if not spec.access_token or len(spec.access_token) > 8192:
        raise HTTPException(status_code=400, detail="Sign in to FalconBroom and retry pairing.")
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", spec.account_id):
        raise HTTPException(status_code=400, detail="Could not identify the signed-in account.")
    api = _api_url(spec.api_url)
    if not spec.device_name.strip() or len(spec.device_name) > 100:
        raise HTTPException(status_code=400, detail="Enter a device name of at most 100 characters.")
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                f"{api}/desktop/local-folder-helper/pair",
                headers={
                    "Authorization": f"Bearer {spec.access_token}",
                    "X-FalconBroom-Expected-Account": spec.account_id,
                    "Content-Type": "application/json",
                },
                json={"device_name": spec.device_name.strip()},
            )
    except httpx.HTTPError as error:
        raise HTTPException(status_code=502, detail="Could not reach the FalconBroom account service") from error
    if response.status_code == 401:
        _PAIR_FAILURES += 1
        raise HTTPException(status_code=401, detail="Your FalconBroom sign-in expired. Sign in again and retry.")
    if not response.is_success:
        detail = response.json().get("detail", "Pairing was rejected by the account service")
        raise HTTPException(status_code=response.status_code, detail=detail)
    result = response.json()
    try:
        keyring.set_password(SERVICE_NAME, result["device_id"], result["device_token"])
    except Exception as error:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                await client.post(
                    f"{api}/desktop/local-folder-helper/devices/{result['device_id']}/revoke",
                    headers={"Authorization": f"Bearer {spec.access_token}",
                             "X-FalconBroom-Expected-Account": spec.account_id},
                )
        except httpx.HTTPError:
            logger.exception("Could not revoke a pairing whose credential could not be stored")
        raise HTTPException(status_code=500, detail="Windows Credential Manager could not store the helper credential") from error
    config.update({"api_url": api, "device_id": result["device_id"], "account_id": spec.account_id.lower()})
    _write_config(config)
    _PAIR_CODE = ""
    _PAIR_EXPIRES = 0
    return {"paired": True, "device_id": result["device_id"]}


@app.get("/v1/folders")
def folders():
    config = _read_config()
    if not config.get("device_id"):
        raise HTTPException(status_code=401, detail="Pair this helper before adding folders.")
    return {"folders": [{"id": item["id"], "name": item["name"]} for item in config["folders"]]}


@app.get("/v1/files")
def files():
    config = _read_config()
    if not config.get("device_id"):
        raise HTTPException(status_code=401, detail="Pair this helper before adding files.")
    return {"files": [{"id": item["id"], "name": item["name"]} for item in config["files"]]}


@app.get("/v1/sqlite-databases")
def sqlite_databases():
    config = _read_config()
    if not config.get("device_id"):
        raise HTTPException(status_code=401, detail="Pair this helper before adding a SQLite database.")
    return {
        "databases": [
            {"id": item["id"], "name": item["name"]} for item in config["sqlite_databases"]
        ]
    }


@app.get("/v1/delivery-folders")
def delivery_folders():
    config = _read_config()
    if not config.get("device_id"):
        raise HTTPException(status_code=401, detail="Pair this helper before adding delivery folders.")
    return {
        "folders": [{"id": item["id"], "name": item["name"]}
                    for item in config["delivery_folders"]]
    }


@app.post("/v1/unpair")
def unpair():
    config = _read_config()
    _clear_local_pairing(config)
    return {"paired": False}


def _clear_local_pairing(config: dict) -> None:
    device_id = config.get("device_id")
    if device_id:
        try:
            keyring.delete_password(SERVICE_NAME, device_id)
        except keyring.errors.PasswordDeleteError:
            pass
    config.pop("device_id", None)
    config.pop("api_url", None)
    config.pop("account_id", None)
    config["files"] = []
    config["folders"] = []
    config["sqlite_databases"] = []
    config["delivery_folders"] = []
    config["stability"] = {}
    config["pending"] = {}
    config["seen"] = {}
    _write_config(config)


@app.post("/v1/folders")
async def add_folder():
    config = _read_config()
    if not config.get("device_id"):
        raise HTTPException(status_code=401, detail="Pair this helper before adding folders.")
    selected = await asyncio.to_thread(_choose_folder)
    if not selected:
        return {"cancelled": True}
    try:
        folder, identity = _validated_folder(selected)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    folder_id = uuid4().hex
    config["folders"].append({
        "id": folder_id, "name": folder.name, "path": str(folder), "identity": identity,
    })
    _write_config(config)
    await _register_folders(config)
    return {"folder": {"id": folder_id, "name": folder.name}}


@app.post("/v1/delivery-folders")
async def add_delivery_folder():
    config = _read_config()
    if not config.get("device_id"):
        raise HTTPException(status_code=401, detail="Pair this helper before adding delivery folders.")
    selected = await asyncio.to_thread(
        _choose_folder, "Choose a folder FalconBroom may use for scheduled outputs",
    )
    if not selected:
        return {"cancelled": True}
    try:
        folder, identity = _validated_folder(selected)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    folder_id = uuid4().hex
    config["delivery_folders"].append({
        "id": folder_id, "name": folder.name, "path": str(folder), "identity": identity,
    })
    _write_config(config)
    await _register_delivery_folders(config)
    return {"folder": {"id": folder_id, "name": folder.name}}


@app.post("/v1/files")
async def add_file():
    config = _read_config()
    if not config.get("device_id"):
        raise HTTPException(status_code=401, detail="Pair this helper before adding files.")
    selected = await asyncio.to_thread(_choose_input_file)
    if not selected:
        return {"cancelled": True}
    try:
        file, identity = _validated_file(selected)
        if file.stat().st_size > MAX_BYTES:
            raise ValueError("Large CSV/TSV files must use a large-input schedule.")
    except (OSError, ValueError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    file_id = uuid4().hex
    config["files"].append({
        "id": file_id, "name": file.name, "path": str(file), "identity": identity,
    })
    _write_config(config)
    await _register_files(config)
    return {"file": {"id": file_id, "name": file.name}}


@app.post("/v1/sqlite-databases")
async def add_sqlite_database():
    config = _read_config()
    if not config.get("device_id"):
        raise HTTPException(status_code=401, detail="Pair this helper before adding a SQLite database.")
    selected = await asyncio.to_thread(_choose_sqlite_database)
    if not selected:
        return {"cancelled": True}
    try:
        database, identity = _validated_sqlite_database(selected)
        tables = await asyncio.to_thread(workflow_sqlite.list_tables, str(database))
    except (ValueError, workflow_sqlite.workflow_schedule_files.ScheduleFileError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    database_id = uuid4().hex
    config["sqlite_databases"].append({
        "id": database_id, "name": database.name, "path": str(database),
        "identity": identity,
    })
    _write_config(config)
    await _register_sqlite_databases(config)
    return {"database": {"id": database_id, "name": database.name, "tables": tables}}


@app.get("/v1/sqlite-databases/{database_id}/tables")
def sqlite_database_tables(database_id: str):
    config = _read_config()
    if not config.get("device_id"):
        raise HTTPException(status_code=401, detail="Pair this helper before reading a SQLite database.")
    if not re.fullmatch(r"[0-9a-f]{32}", database_id):
        raise HTTPException(status_code=404, detail="SQLite database not found")
    record = next((item for item in config["sqlite_databases"] if item["id"] == database_id), None)
    if not record:
        raise HTTPException(status_code=404, detail="SQLite database not found")
    try:
        database, _ = _validated_sqlite_database(record["path"], record["identity"])
        tables = workflow_sqlite.list_tables(str(database))
    except (ValueError, workflow_sqlite.workflow_schedule_files.ScheduleFileError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {"tables": tables}


@app.post("/v1/sqlite-databases/{database_id}/snapshot")
async def snapshot_sqlite_database(database_id: str, spec: SQLiteSnapshotRequest):
    config = _read_config()
    if not config.get("device_id"):
        raise HTTPException(status_code=401, detail="Pair this helper before reading a SQLite database.")
    if not re.fullmatch(r"[0-9a-f]{32}", database_id):
        raise HTTPException(status_code=404, detail="SQLite database not found")
    record = next((item for item in config["sqlite_databases"] if item["id"] == database_id), None)
    if not record:
        raise HTTPException(status_code=404, detail="SQLite database not found")
    try:
        database, _ = _validated_sqlite_database(record["path"], record["identity"])
        data = await asyncio.to_thread(workflow_sqlite.snapshot, str(database), spec.table_name)
    except (ValueError, workflow_sqlite.workflow_schedule_files.ScheduleFileError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    filename = f"{Path(record['name']).stem}_{re.sub(r'[^A-Za-z0-9_-]', '_', spec.table_name)[:80]}.csv"
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(
                f"{config['api_url']}/desktop/local-folder-helper/upload",
                headers=_headers(config),
                files={"file": (filename, data, "text/csv")},
            )
    except httpx.HTTPError as error:
        raise HTTPException(status_code=502, detail="Could not upload the SQLite table snapshot") from error
    if not response.is_success:
        try:
            detail = response.json().get("detail", "Could not upload the SQLite table snapshot")
        except ValueError:
            detail = "Could not upload the SQLite table snapshot"
        raise HTTPException(status_code=response.status_code, detail=detail)
    uploaded = response.json()
    return {"path": uploaded["path"], "name": filename}


@app.delete("/v1/sqlite-databases/{database_id}")
async def remove_sqlite_database(database_id: str):
    config = _read_config()
    if not re.fullmatch(r"[0-9a-f]{32}", database_id):
        raise HTTPException(status_code=404, detail="SQLite database not found")
    if not any(item["id"] == database_id for item in config["sqlite_databases"]):
        raise HTTPException(status_code=404, detail="SQLite database not found")
    if not config.get("device_id"):
        raise HTTPException(status_code=401, detail="Pair this helper before removing a SQLite database.")
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.delete(
                f"{config['api_url']}/desktop/local-folder-helper/sqlite-databases/{database_id}",
                headers=_headers(config),
            )
    except httpx.HTTPError as error:
        raise HTTPException(status_code=502, detail="Could not reach the FalconBroom account service") from error
    if not response.is_success:
        try:
            detail = response.json().get("detail", "Could not remove this SQLite database")
        except ValueError:
            detail = "Could not remove this SQLite database"
        raise HTTPException(status_code=response.status_code, detail=detail)
    paused = set(response.json().get("paused_schedules", []))
    config["sqlite_databases"] = [
        item for item in config["sqlite_databases"] if item["id"] != database_id
    ]
    config["stability"] = {
        key: value for key, value in config["stability"].items()
        if not any(key.startswith(f"{schedule_id}:") for schedule_id in paused)
    }
    config["seen"] = {
        key: value for key, value in config["seen"].items()
        if not any(key.startswith(f"{schedule_id}:") for schedule_id in paused)
    }
    config["pending"] = {
        key: value for key, value in config["pending"].items()
        if value.get("schedule_id") not in paused
    }
    _write_config(config)
    return {"removed": True, "paused_schedules": sorted(paused)}


@app.delete("/v1/folders/{folder_id}")
async def remove_folder(folder_id: str):
    config = _read_config()
    if not re.fullmatch(r"[0-9a-f]{32}", folder_id):
        raise HTTPException(status_code=404, detail="Monitored folder not found")
    if not any(item["id"] == folder_id for item in config["folders"]):
        raise HTTPException(status_code=404, detail="Monitored folder not found")
    if not config.get("device_id"):
        raise HTTPException(status_code=401, detail="Pair this helper before removing folders.")
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.delete(
                f"{config['api_url']}/desktop/local-folder-helper/folders/{folder_id}",
                headers=_headers(config),
            )
    except httpx.HTTPError as error:
        raise HTTPException(status_code=502, detail="Could not reach the FalconBroom account service") from error
    if not response.is_success:
        try:
            detail = response.json().get("detail", "Could not remove this monitored folder")
        except ValueError:
            detail = "Could not remove this monitored folder"
        raise HTTPException(status_code=response.status_code, detail=detail)
    paused = set(response.json().get("paused_schedules", []))
    config["folders"] = [item for item in config["folders"] if item["id"] != folder_id]
    config["stability"] = {
        key: value for key, value in config["stability"].items()
        if not any(key.startswith(f"{schedule_id}:") for schedule_id in paused)
    }
    config["seen"] = {
        key: value for key, value in config["seen"].items()
        if not any(key.startswith(f"{schedule_id}:") for schedule_id in paused)
    }
    config["pending"] = {
        key: value for key, value in config["pending"].items()
        if value.get("schedule_id") not in paused
    }
    _write_config(config)
    return {"removed": True, "paused_schedules": sorted(paused)}


@app.delete("/v1/files/{file_id}")
async def remove_file(file_id: str):
    config = _read_config()
    if not re.fullmatch(r"[0-9a-f]{32}", file_id):
        raise HTTPException(status_code=404, detail="Monitored file not found")
    if not any(item["id"] == file_id for item in config["files"]):
        raise HTTPException(status_code=404, detail="Monitored file not found")
    if not config.get("device_id"):
        raise HTTPException(status_code=401, detail="Pair this helper before removing files.")
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.delete(
                f"{config['api_url']}/desktop/local-folder-helper/files/{file_id}",
                headers=_headers(config),
            )
    except httpx.HTTPError as error:
        raise HTTPException(status_code=502, detail="Could not reach the FalconBroom account service") from error
    if not response.is_success:
        try:
            detail = response.json().get("detail", "Could not remove this monitored file")
        except ValueError:
            detail = "Could not remove this monitored file"
        raise HTTPException(status_code=response.status_code, detail=detail)
    paused = set(response.json().get("paused_schedules", []))
    config["files"] = [item for item in config["files"] if item["id"] != file_id]
    config["stability"] = {
        key: value for key, value in config["stability"].items()
        if not any(key.startswith(f"{schedule_id}:") for schedule_id in paused)
    }
    config["seen"] = {
        key: value for key, value in config["seen"].items()
        if not any(key.startswith(f"{schedule_id}:") for schedule_id in paused)
    }
    config["pending"] = {
        key: value for key, value in config["pending"].items()
        if value.get("schedule_id") not in paused
    }
    _write_config(config)
    return {"removed": True, "paused_schedules": sorted(paused)}


async def _register_folders(config: dict) -> None:
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.put(
            f"{config['api_url']}/desktop/local-folder-helper/folders",
            headers=_headers(config),
            json={"folders": [{"id": item["id"], "name": item["name"]} for item in config["folders"]]},
        )
    if not response.is_success:
        raise RuntimeError("Could not register monitored folders with the account service")


async def _register_files(config: dict) -> None:
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.put(
            f"{config['api_url']}/desktop/local-folder-helper/files",
            headers=_headers(config),
            json={"files": [{"id": item["id"], "name": item["name"]} for item in config["files"]]},
        )
    if not response.is_success:
        raise RuntimeError("Could not register monitored files with the account service")


async def _register_delivery_folders(config: dict) -> None:
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.put(
            f"{config['api_url']}/desktop/local-folder-helper/delivery-folders",
            headers=_headers(config),
            json={"folders": [{"id": item["id"], "name": item["name"]}
                              for item in config["delivery_folders"]]},
        )
    if not response.is_success:
        raise RuntimeError("Could not register delivery folders with the account service")


async def _register_sqlite_databases(config: dict) -> None:
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.put(
            f"{config['api_url']}/desktop/local-folder-helper/sqlite-databases",
            headers=_headers(config),
            json={"databases": [{"id": item["id"], "name": item["name"]}
                                for item in config["sqlite_databases"]]},
        )
    if not response.is_success:
        raise RuntimeError("Could not register SQLite databases with the account service")


async def _upload_snapshot_data(
    client: httpx.AsyncClient, config: dict, filename: str, data: bytes, allow_large_csv: bool = False,
) -> str:
    if allow_large_csv:
        response = await client.post(
            f"{config['api_url']}/desktop/local-folder-helper/upload-large-input",
            headers={**_headers(config), "X-FalconBroom-Filename": quote(filename, safe="")},
            content=data,
        )
    else:
        response = await client.post(
            f"{config['api_url']}/desktop/local-folder-helper/upload",
            headers=_headers(config),
            files={"file": (filename, data, "application/octet-stream")},
        )
    if not response.is_success:
        try:
            detail = response.json().get("detail", "")
        except ValueError:
            detail = ""
        raise RuntimeError(detail or "Could not upload a monitored input")
    result = response.json()
    return result["path"]


@app.delete("/v1/delivery-folders/{folder_id}")
async def remove_delivery_folder(folder_id: str):
    if not re.fullmatch(r"[0-9a-f]{32}", folder_id):
        raise HTTPException(status_code=404, detail="Delivery folder not found")
    config = _read_config()
    if not config.get("device_id"):
        raise HTTPException(status_code=401, detail="Pair this helper before removing delivery folders.")
    if not any(item["id"] == folder_id for item in config["delivery_folders"]):
        raise HTTPException(status_code=404, detail="Delivery folder not found")
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.delete(
            f"{config['api_url']}/desktop/local-folder-helper/delivery-folders/{folder_id}",
            headers=_headers(config),
        )
    if not response.is_success:
        raise HTTPException(status_code=response.status_code, detail="Could not remove the delivery folder from the account service")
    result = response.json()
    config["delivery_folders"] = [
        item for item in config["delivery_folders"] if item["id"] != folder_id
    ]
    _write_config(config)
    return result["path"]


async def _file_chunks(path: Path, expected_hash: str):
    digest = hashlib.sha256()
    digest.update(path.name.casefold().encode("utf-8") + b"\0")
    with path.open("rb") as source:
        while True:
            chunk = await asyncio.to_thread(source.read, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            yield chunk
    if digest.hexdigest() != expected_hash:
        raise RuntimeError(f"{path.name} changed while it was being uploaded")


async def _upload_snapshot(
    client: httpx.AsyncClient, config: dict, path: Path, allow_large_csv: bool = False,
    expected_hash: str | None = None,
) -> str:
    if allow_large_csv:
        if expected_hash is None:
            raise ValueError("Large monitored uploads require a verified file fingerprint")
        response = await client.post(
            f"{config['api_url']}/desktop/local-folder-helper/upload-large-input",
            headers={**_headers(config), "X-FalconBroom-Filename": quote(path.name, safe="")},
            content=_file_chunks(path, expected_hash),
        )
        if not response.is_success:
            try:
                detail = response.json().get("detail", "")
            except ValueError:
                detail = ""
            raise RuntimeError(detail or "Could not upload a monitored input")
        return response.json()["path"]
    data = read_local_input(str(path))
    return await _upload_snapshot_data(client, config, path.name, data)


def _large_file_fingerprint(path: Path, name: str) -> str:
    digest = hashlib.sha256()
    digest.update(name.casefold().encode("utf-8") + b"\0")
    with path.open("rb") as source:
        while True:
            chunk = source.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _sqlite_stat_fingerprint(path: Path) -> str:
    state = []
    for candidate in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            state.append((candidate.name, None))
            continue
        if (not stat.S_ISREG(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("A SQLite database or journal is redirected or unavailable")
        state.append((candidate.name, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns))
    return hashlib.sha256(repr(state).encode("utf-8", "surrogatepass")).hexdigest()


async def _process_sqlite_schedule(client: httpx.AsyncClient, config: dict, schedule: dict) -> None:
    schedule_id = schedule["id"]
    work_key = f"{schedule_id}:sqlite-tables"
    databases = {item["id"]: item for item in config["sqlite_databases"]}
    sources = sorted(schedule.get("sources", []), key=lambda source: source["input_index"])
    for pending_key, pending in list(config["pending"].items()):
        if pending.get("schedule_id") == schedule_id:
            await _submit_pending(client, config, pending_key, pending)
            return
    selected = []
    stat_parts = []
    for source in sources:
        database = databases.get(source.get("database_id"))
        if not database:
            raise RuntimeError("A scheduled SQLite database is no longer configured in this helper")
        path, _ = _validated_sqlite_database(database["path"], database["identity"])
        stat_fingerprint = _sqlite_stat_fingerprint(path)
        selected.append((int(source["input_index"]), database, path, source["table_name"], stat_fingerprint))
        stat_parts.append(f"{source['input_index']}:{source['table_name']}:{stat_fingerprint}")
    stat_fingerprint = hashlib.sha256("\0".join(stat_parts).encode("utf-8")).hexdigest()
    previous = config["seen"].get(work_key)
    if isinstance(previous, dict) and previous.get("stat_fingerprint") == stat_fingerprint:
        return
    stability = config.get("stability", {}).get(work_key)
    now = time.time()
    if not stability or stability.get("stat_fingerprint") != stat_fingerprint:
        config.setdefault("stability", {})[work_key] = {
            "stat_fingerprint": stat_fingerprint, "first_seen": now,
        }
        _write_config(config)
        return
    if now - stability["first_seen"] < SETTLE_SECONDS:
        return

    input_paths = {}
    input_names = []
    content_parts = []
    for index, database, path, table_name, before in selected:
        data = await asyncio.to_thread(workflow_sqlite.snapshot, str(path), table_name)
        if _sqlite_stat_fingerprint(path) != before:
            config["stability"].pop(work_key, None)
            _write_config(config)
            return
        filename = f"{Path(database['name']).stem}_{re.sub(r'[^A-Za-z0-9_-]', '_', table_name)[:80]}.csv"
        input_paths[str(index)] = await _upload_snapshot_data(client, config, filename, data)
        input_names.append(filename)
        content_parts.append(hashlib.sha256(
            f"{index}:{table_name}".encode("utf-8") + b"\0" + data
        ).hexdigest())
    fingerprint = hashlib.sha256("\0".join(content_parts).encode("ascii")).hexdigest()
    if isinstance(previous, dict) and previous.get("content_fingerprint") == fingerprint:
        config["seen"][work_key] = {
            "content_fingerprint": fingerprint, "stat_fingerprint": stat_fingerprint,
        }
        config["stability"].pop(work_key, None)
        _write_config(config)
        return
    pending_key = work_key
    pending = {
        "schedule_id": schedule_id, "key": "sqlite-tables", "fingerprint": fingerprint,
        "stat_fingerprint": stat_fingerprint, "input_paths": input_paths, "input_names": input_names,
    }
    config["pending"][pending_key] = pending
    _write_config(config)
    await _submit_pending(client, config, pending_key, pending)
    config["stability"].pop(work_key, None)
    _write_config(config)


async def _process_file_schedule(client: httpx.AsyncClient, config: dict, schedule: dict) -> None:
    schedule_id = schedule["id"]
    sources = sorted(schedule["sources"], key=lambda item: int(item["input_index"]))
    files = {item["id"]: item for item in config["files"]}
    selected = []
    for source in sources:
        file_record = files.get(source.get("file_id"))
        if not file_record:
            raise RuntimeError("A scheduled local file is no longer configured in this helper")
        path, identity = _validated_file(file_record["path"], file_record["identity"])
        selected.append((int(source["input_index"]), source, path, identity))
    large_csv = schedule.get("large_csv_inputs") is True
    if large_csv and (
        len(selected) != 1 or selected[0][2].suffix.lower() not in {".csv", ".tsv"}
    ):
        raise RuntimeError("Large local-file schedules support one CSV or TSV input only")
    work_key = f"{schedule_id}:files"

    for pending_key, pending in list(config["pending"].items()):
        if pending.get("schedule_id") == schedule_id:
            await _submit_pending(client, config, pending_key, pending)
            return

    before_stats = []
    for index, source, path, identity in selected:
        before = path.stat(follow_symlinks=False)
        if not large_csv and before.st_size > MAX_BYTES:
            raise RuntimeError(f"{path.name} exceeds the 20 MiB local-helper limit")
        before_stats.append((index, source, path, identity, before))
    stat_fingerprint = hashlib.sha256("\0".join(
        f"{index}:{identity['device']}:{identity['file_id']}:{before.st_size}:{before.st_mtime_ns}"
        for index, _, _, identity, before in before_stats
    ).encode("ascii")).hexdigest()
    previous = config["seen"].get(work_key)
    if isinstance(previous, dict) and previous.get("stat_fingerprint") == stat_fingerprint:
        return
    stability = config.get("stability", {}).get(work_key)
    now = time.time()
    if not stability or stability.get("stat_fingerprint") != stat_fingerprint:
        config.setdefault("stability", {})[work_key] = {
            "stat_fingerprint": stat_fingerprint, "first_seen": now,
        }
        _write_config(config)
        return
    if now - stability["first_seen"] < SETTLE_SECONDS:
        return

    content_hashes = []
    for _, _, path, identity, before in before_stats:
        if large_csv:
            content_hash = _large_file_fingerprint(path, path.name)
        else:
            content = read_local_input(str(path))
            content_hash = hashlib.sha256(
                path.name.casefold().encode("utf-8") + b"\0" + content
            ).hexdigest()
        after_hash = path.stat(follow_symlinks=False)
        if (identity != _file_identity(path)
                or (before.st_size, before.st_mtime_ns) != (after_hash.st_size, after_hash.st_mtime_ns)):
            config["stability"].pop(work_key, None)
            _write_config(config)
            return
        content_hashes.append(content_hash)
    content_hash = hashlib.sha256("\0".join(
        f"{index}:{value}" for (index, _, _, _, _), value in zip(before_stats, content_hashes)
    ).encode("ascii")).hexdigest()
    if isinstance(previous, dict) and previous.get("content_fingerprint") == content_hash:
        config["seen"][work_key] = {
            "content_fingerprint": content_hash, "stat_fingerprint": stat_fingerprint,
        }
        config["stability"].pop(work_key, None)
        _write_config(config)
        return

    input_paths = {}
    input_names = []
    for index, _, path, identity, before in before_stats:
        uploaded = await _upload_snapshot(
            client, config, path, allow_large_csv=large_csv,
            expected_hash=content_hashes[0] if large_csv else None,
        )
        after_upload = path.stat(follow_symlinks=False)
        if (identity != _file_identity(path)
                or (before.st_size, before.st_mtime_ns) != (after_upload.st_size, after_upload.st_mtime_ns)):
            raise RuntimeError(f"{path.name} changed while it was being uploaded")
        input_paths[str(index)] = uploaded
        input_names.append(path.name)
    pending = {
        "schedule_id": schedule_id, "key": "files", "fingerprint": content_hash,
        "stat_fingerprint": stat_fingerprint,
        "input_paths": input_paths, "input_names": input_names,
    }
    config["pending"][work_key] = pending
    _write_config(config)
    await _submit_pending(client, config, work_key, pending)
    config["stability"].pop(work_key, None)
    _write_config(config)


async def _submit_pending(client: httpx.AsyncClient, config: dict, key: str, pending: dict) -> bool:
    response = await client.post(
        f"{config['api_url']}/desktop/local-folder-helper/schedules/{pending['schedule_id']}/snapshots",
        headers=_headers(config),
        json={
            "key": pending["key"], "fingerprint": pending["fingerprint"],
            "input_paths": pending["input_paths"], "input_names": pending["input_names"],
        },
    )
    if response.status_code in (409, 429, 502, 503):
        return False
    if not response.is_success:
        raise RuntimeError(response.json().get("detail", "Could not queue a monitored folder change"))
    config["seen"][key] = {
        "content_fingerprint": pending["fingerprint"],
        "stat_fingerprint": pending["stat_fingerprint"],
    }
    config["pending"].pop(key, None)
    _write_config(config)
    return True


async def _process_local_deliveries(
    client: httpx.AsyncClient, config: dict, schedule: dict,
) -> None:
    deliveries = schedule.get("deliveries", [])
    if not deliveries:
        return
    destination = schedule.get("delivery_folder")
    folders = {item["id"]: item for item in config["delivery_folders"]}
    folder_record = folders.get((destination or {}).get("id"))
    if not folder_record:
        raise RuntimeError("A scheduled output folder is no longer configured in this helper")
    folder, identity = _validated_folder(folder_record["path"], folder_record["identity"])
    if Path(_CONFIG_PATH.parent).is_symlink():
        raise RuntimeError("Helper temporary storage is redirected")
    _CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)

    for delivery in deliveries:
        delivery_id = delivery.get("id", "")
        filename = delivery.get("filename", "")
        expected_hash = delivery.get("sha256", "")
        if (
            not re.fullmatch(r"[0-9a-f]{32}", delivery_id)
            or not isinstance(filename, str) or not filename or len(filename) > 255
            or Path(filename).name != filename or any(char in filename for char in "\x00/\\:")
            or not re.fullmatch(r"[0-9a-f]{64}", expected_hash)
        ):
            raise RuntimeError("The cloud service returned an invalid scheduled delivery")

        destination_path = folder / filename
        try:
            existing = destination_path.lstat()
        except FileNotFoundError:
            existing = None
        if existing is not None:
            if (not stat.S_ISREG(existing.st_mode)
                    or getattr(existing, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise RuntimeError("A scheduled output destination exists but is not a regular file")
            digest = hashlib.sha256()
            with destination_path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != expected_hash:
                raise RuntimeError(
                    f"{filename} already exists with different contents; it was not overwritten"
                )
        else:
            temporary = _CONFIG_PATH.parent / f".delivery-{uuid4().hex}.tmp"
            try:
                digest = hashlib.sha256()
                url = (
                    f"{config['api_url']}/desktop/local-folder-helper/schedules/"
                    f"{schedule['id']}/deliveries/{delivery_id}"
                )
                async with client.stream("GET", url, headers=_headers(config)) as response:
                    if not response.is_success:
                        raise RuntimeError("Could not download a scheduled local delivery")
                    response_hash = response.headers.get("X-FalconBroom-SHA256", "")
                    if response_hash != expected_hash:
                        raise RuntimeError("The scheduled delivery checksum did not match")
                    with temporary.open("xb") as output:
                        async for block in response.aiter_bytes(1024 * 1024):
                            output.write(block)
                            digest.update(block)
                        output.flush()
                        os.fsync(output.fileno())
                if digest.hexdigest() != expected_hash:
                    raise RuntimeError("The scheduled delivery failed its integrity check")
                workflow_delivery_windows.publish_file(
                    str(folder), filename, temporary, identity,
                    f".falconbroom-{uuid4().hex}.tmp",
                )
            finally:
                temporary.unlink(missing_ok=True)

        response = await client.post(
            f"{config['api_url']}/desktop/local-folder-helper/schedules/"
            f"{schedule['id']}/deliveries/{delivery_id}/ack",
            headers=_headers(config),
        )
        if not response.is_success:
            raise RuntimeError("The scheduled output was saved, but the account service did not acknowledge it")


async def _process_schedule(client: httpx.AsyncClient, config: dict, schedule: dict) -> None:
    schedule_id = schedule["id"]
    await _process_local_deliveries(client, config, schedule)
    if schedule.get("state") != "active":
        return
    sources = sorted(schedule.get("sources", []), key=lambda source: source["input_index"])
    if not sources:
        return
    source_kinds = {source.get("kind", "folder") for source in sources}
    if source_kinds == {"sqlite"}:
        return await _process_sqlite_schedule(client, config, schedule)
    if source_kinds == {"file"}:
        return await _process_file_schedule(client, config, schedule)
    if source_kinds != {"folder"}:
        raise RuntimeError("A local-helper schedule contains unsupported or mixed source types")
    large_csv = schedule.get("large_csv_inputs") is True
    folder_records = {item["id"]: item for item in config["folders"]}
    entries_by_index = {}
    for source in sources:
        folder_record = folder_records.get(source["folder_id"])
        if not folder_record:
            raise RuntimeError("A scheduled folder is no longer configured in this helper")
        folder, _ = _validated_folder(folder_record["path"], folder_record["identity"])
        entries_by_index[int(source["input_index"])] = _folder_entries(folder, allow_large_csv=large_csv)
    if 0 not in entries_by_index:
        raise RuntimeError("Local-folder schedules require a monitored main folder")

    for pending_key, pending in list(config["pending"].items()):
        if pending.get("schedule_id") == schedule_id:
            if await _submit_pending(client, config, pending_key, pending):
                continue
            return

    indexes = [int(source["input_index"]) for source in sources]
    for key in sorted(entries_by_index[0]):
        selected = []
        for index in indexes:
            entry = entries_by_index.get(index, {}).get(key)
            if entry is None:
                selected = []
                break
            selected.append((index, entry[0], entry[1]))
        if not selected:
            continue
        stat_fingerprint = hashlib.sha256(
            "\0".join(f"{index}:{path.name.casefold()}:{info.st_size}:{info.st_mtime_ns}"
                      for index, path, info in selected).encode("utf-8")
        ).hexdigest()
        work_key = f"{schedule_id}:{key}"
        previous = config["seen"].get(work_key)
        if isinstance(previous, dict) and previous.get("stat_fingerprint") == stat_fingerprint:
            continue
        pending = config.get("stability", {}).get(work_key)
        now = time.time()
        if not pending or pending.get("stat_fingerprint") != stat_fingerprint:
            config.setdefault("stability", {})[work_key] = {
                "stat_fingerprint": stat_fingerprint, "first_seen": now,
            }
            _write_config(config)
            continue
        if now - pending["first_seen"] < SETTLE_SECONDS:
            continue

        content_hashes = []
        for index, path, before in selected:
            if large_csv:
                content_hash = _large_file_fingerprint(path, path.name)
            else:
                content = read_local_input(str(path))
            after = path.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise RuntimeError(f"{path.name} changed while it was being scanned")
            if large_csv:
                content_hashes.append(content_hash)
            else:
                content_hashes.append(hashlib.sha256(
                    path.name.casefold().encode("utf-8") + b"\0" + content
                ).hexdigest())
        fingerprint = hashlib.sha256("\0".join(content_hashes).encode("ascii")).hexdigest()
        if isinstance(previous, dict) and previous.get("content_fingerprint") == fingerprint:
            config["seen"][work_key] = {
                "content_fingerprint": fingerprint, "stat_fingerprint": stat_fingerprint,
            }
            config["stability"].pop(work_key, None)
            _write_config(config)
            continue
        input_paths = {}
        input_names = []
        for (index, path, before), content_hash in zip(selected, content_hashes):
            input_paths[str(index)] = await _upload_snapshot(
                client, config, path, allow_large_csv=large_csv,
                expected_hash=content_hash if large_csv else None,
            )
            uploaded_stat = path.stat()
            if (before.st_size, before.st_mtime_ns) != (uploaded_stat.st_size, uploaded_stat.st_mtime_ns):
                raise RuntimeError(f"{path.name} changed while it was being uploaded")
            input_names.append(path.name)
        pending_item = {
            "schedule_id": schedule_id,
            "key": hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest(),
            "fingerprint": fingerprint,
            "stat_fingerprint": stat_fingerprint, "input_paths": input_paths, "input_names": input_names,
        }
        config["pending"][work_key] = pending_item
        _write_config(config)
        await _submit_pending(client, config, work_key, pending_item)
        config["stability"].pop(work_key, None)
        _write_config(config)
        return


async def _consume_account_deletion_request(
    client: httpx.AsyncClient, config: dict,
) -> bool:
    response = await client.get(
        f"{config['api_url']}/desktop/local-folder-helper/deletion",
        headers=_headers(config),
    )
    if response.status_code == 404:
        logger.warning("The account service does not support paired-helper deletion requests")
        return False
    if not response.is_success:
        raise RuntimeError("Could not check for an account-deletion request")
    result = response.json()
    if not isinstance(result, dict) or not isinstance(result.get("required"), bool):
        raise RuntimeError("The account service returned an invalid helper deletion request")
    if not result["required"]:
        return False
    request_id = result.get("request_id")
    if not isinstance(request_id, str) or not re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        request_id,
        re.IGNORECASE,
    ):
        raise RuntimeError("The account service returned an invalid helper deletion request")

    device_id = config["device_id"]
    api_url = config["api_url"]
    credential = _credential(device_id)
    _clear_local_pairing(config)
    try:
        acknowledged = await client.post(
            f"{api_url}/desktop/local-folder-helper/deletion/ack",
            headers={"Authorization": f"Bearer {credential}"},
            json={"request_id": request_id},
        )
        if not acknowledged.is_success:
            logger.warning("Paired-helper cleanup completed locally but could not be acknowledged")
    except httpx.HTTPError:
        logger.warning("Paired-helper cleanup completed locally but could not be acknowledged")
    return True


async def _sync_once() -> None:
    config = _read_config()
    if not config.get("device_id"):
        return
    async with httpx.AsyncClient(timeout=30) as client:
        if await _consume_account_deletion_request(client, config):
            return
        await _register_files(config)
        await _register_folders(config)
        await _register_sqlite_databases(config)
        await _register_delivery_folders(config)
        response = await client.get(
            f"{config['api_url']}/desktop/local-folder-helper/schedules",
            headers=_headers(config),
        )
        if not response.is_success:
            raise RuntimeError("Could not load local-folder schedules")
        for schedule in response.json().get("schedules", []):
            await _process_schedule(client, config, schedule)


async def _sync_loop() -> None:
    global _LAST_ERROR
    while not _stop.is_set():
        try:
            await _sync_once()
            _LAST_ERROR = ""
        except Exception as error:
            _LAST_ERROR = str(error)
            logger.exception("Local folder synchronization failed")
        try:
            await asyncio.wait_for(_stop.wait(), timeout=POLL_SECONDS)
        except asyncio.TimeoutError:
            pass


@app.on_event("startup")
async def start_background_sync():
    _stop.clear()
    app.state.sync_task = asyncio.create_task(_sync_loop())


@app.on_event("shutdown")
async def stop_background_sync():
    _stop.set()
    task = getattr(app.state, "sync_task", None)
    if task:
        await task


def main() -> None:
    log_path = _CONFIG_PATH.parent / "helper.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        filename=log_path,
    )
    if os.name != "nt":
        raise SystemExit("The local folder helper currently supports Windows only.")
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info", log_config=None, access_log=False)


if __name__ == "__main__":
    main()
