from pathlib import Path
from uuid import UUID, uuid4
from urllib.parse import quote
import json
import asyncio
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
import shutil
import tempfile
import io
import pyzipper
import zipfile

from fastapi import FastAPI, File, Form, HTTPException, UploadFile, Request, Response, WebSocket, WebSocketDisconnect
import logging
import os
import stat
from celery import Celery
import threading
import time
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse
from starlette.background import BackgroundTask
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, SecretStr, StrictInt
if __name__ == '__main__' and __package__ is None:
    # When running this file directly (python fbroom/main.py), ensure the
    # package root is on sys.path so relative imports work.
    import sys, os
    pkg_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if pkg_root not in sys.path:
        sys.path.insert(0, pkg_root)
    __package__ = 'fbroom'

from .connectors import resolve_source
from . import desktop_vault
from . import account_backup
from . import account_deletion_gate
from . import desktop_audit
from . import desktop_profiles, desktop_recovery
from . import desktop_remote_services as remote_services
from .desktop_workspace import WorkspaceDirectory, account_workspace, current_account, snapshot_directory
from .desktop_account_identity import verify_account as verify_desktop_account
from .desktop_request_gate import DesktopRequestGate, desktop_startup_gate
from .desktop_inspection_store import InspectionProtectionError, migrate_inspections, read_inspection, write_inspection
from .engine import (
    Cleaner,
    _is_polars_df,
    _read_table,
    _df_head_records,
    _suggest_buckets,
    _write_parquet,
    _write_csv,
    _write_managed_csv,
    _copy_text_columns,
    _string_transform_column,
    _fill_null_column,
    _unicode_normalize_column,
    _regex_replace,
    _cast_column,
)
# Optional polars import for DataFrame operations used in join/export paths
try:
    import polars as pl
except Exception:
    pl = None
import re
import csv
import shutil
import hashlib
import secrets
from .ingest import convert_uploaded_file, generate_plain_language_suggestions
from .step_catalog import TEMPLATE_ACTIONS, parse_instruction, parse_machine_template
from .ingest import _google_drive_access_token
from .recipe_schema import Recipe
from . import strict_workflow, strict_workbook, strict_transforms, workflow_quality, workflow_suggestions, workflow_test_cases, workflow_schedule_files, workflow_folder_inputs, workflow_graph, workflow_calendar, workflow_reconciliation, workflow_sqlite, workflow_large_inputs, workflow_financial_matching
from typing import Optional, Any, List
import jwt
try:
    # PyJWT >=2.0 provides PyJWKClient for JWKS handling
    from jwt import PyJWKClient
except Exception:
    PyJWKClient = None
import smtplib
from email.message import EmailMessage
import httpx
from .workflow_rules import (
    explain_recipe,
    infer_columns_from_text,
    infer_action,
    recipe_from_plain_english,
    suggest_columns_to_clean,
    suggest_join_rules,
)
import traceback
import ipaddress
import time
import threading
try:
    import redis as _redis_lib
except Exception:
    _redis_lib = None
try:
    from prometheus_client import generate_latest, CONTENT_TYPE_LATEST, Counter
except Exception:
    generate_latest = None
    CONTENT_TYPE_LATEST = 'text/plain; version=0.0.4'
    Counter = None
# create preview requests counter if prometheus client available
if Counter is not None:
    try:
        PREVIEW_COUNTER = Counter('fbroom_preview_requests_total', 'Total preview requests handled')
    except Exception:
        PREVIEW_COUNTER = None
else:
    PREVIEW_COUNTER = None
# pydantic models used below

app = FastAPI(title="FalconBroom Prototype API")
app.state.ready = False
app.state.desktop_vault_missing_key = False
app.state.desktop_vault_unlock_error = False
# cache last generated recipe per source_path for preview fallback
app.state.generated_recipes_cache = {}

# Central logging configuration
LOG_LEVEL = os.environ.get('LOG_LEVEL', 'INFO').upper()
LOG_FORMAT = os.environ.get('LOG_FORMAT', '%(asctime)s %(levelname)s %(name)s: %(message)s')
logging.basicConfig(level=getattr(logging, LOG_LEVEL, logging.INFO), format=LOG_FORMAT)
# Ensure uvicorn and FastAPI logs are visible at the configured level
logging.getLogger('uvicorn').setLevel(getattr(logging, LOG_LEVEL, logging.INFO))
logging.getLogger('uvicorn.error').setLevel(getattr(logging, LOG_LEVEL, logging.INFO))
logging.getLogger('uvicorn.access').setLevel(getattr(logging, LOG_LEVEL, logging.INFO))
logger = logging.getLogger(__name__)


# Temporary startup hook for diagnostics: log when FastAPI startup event completes
@app.on_event('startup')
def _log_startup_ready():
    try:
        logger.info('fbroom: startup event fired — application ready')
        # also print to stdout to ensure the external runner sees it in logs
        print('fbroom: startup event fired — application ready', flush=True)
        # start background outputs watcher to auto-ingest join outputs
        try:
            t = threading.Thread(target=_outputs_watcher, args=(5.0,), daemon=True)
            t.start()
            logger.info('Started outputs watcher thread')
        except Exception:
            logger.exception('Failed to start outputs watcher')
    except Exception:
        pass


class ClientLog(BaseModel):
    entries: list = Field(..., description="Array of early client log entries")


@app.post('/_client_log')
def client_log(payload: ClientLog, request: Request):
    try:
        logs_dir = Path(os.getcwd())
        out = logs_dir.joinpath('client_early_failures.jsonl')
        with out.open('a', encoding='utf-8') as fh:
            for e in payload.entries:
                fh.write(json.dumps({'ts': time.time(), 'remote': request.client.host if request.client else None, 'entry': e}) + "\n")
        return {"ok": True}
    except Exception as exc:
        logger.exception("Failed to write client_log")
        raise HTTPException(status_code=500, detail=str(exc))

# JWKS cache (in-memory). For multi-process deployments consider using Redis.
_jwks_cache = {
    "jwks": None,
    "fetched_at": 0,
    "etag": None,
    "max_age": None,
    "url": None,
}
_jwks_lock = threading.Lock()
_JWKS_TTL = int(os.environ.get("JWKS_TTL_SECONDS", "300"))

# Temporary delete tokens issued when a download_all is performed.
_delete_tokens = {}
_delete_tokens_lock = threading.Lock()
_DELETE_TOKEN_TTL = int(os.environ.get("DELETE_TOKEN_TTL_SECONDS", "3600"))

def _parse_cache_control_max_age(header_value: str):
    try:
        parts = [p.strip() for p in header_value.split(',')]
        for p in parts:
            if p.startswith('max-age'):
                k, v = p.split('=', 1)
                return int(v)
    except Exception:
        return None
    return None

def _fetch_jwks_cached(jwks_url: str):
    """Fetch JWKS with simple in-memory caching, ETag support, and TTL.

    Returns the JWKS dict on success or raises Exception if no JWKS available.
    """
    now = time.time()
    with _jwks_lock:
        # If cache is for a different URL, reset
        if _jwks_cache.get("url") != jwks_url:
            _jwks_cache.update({"jwks": None, "fetched_at": 0, "etag": None, "max_age": None, "url": jwks_url})

        # determine if cached JWKS is fresh
        max_age = _jwks_cache.get("max_age") or _JWKS_TTL
        if _jwks_cache.get("jwks") and (now - float(_jwks_cache.get("fetched_at", 0)) < int(max_age)):
            return _jwks_cache.get("jwks")

        # perform conditional GET using ETag when available
        headers = {}
        if _jwks_cache.get("etag"):
            headers["If-None-Match"] = _jwks_cache.get("etag")

        try:
            r = httpx.get(jwks_url, headers=headers, timeout=5)
        except Exception as e:
            # network error: return cached jwks if present
            if _jwks_cache.get("jwks"):
                return _jwks_cache.get("jwks")
            raise

        if r.status_code == 200:
            try:
                jwks = r.json()
            except Exception:
                jwks = None
            _jwks_cache["jwks"] = jwks
            _jwks_cache["fetched_at"] = now
            _jwks_cache["etag"] = r.headers.get("ETag")
            cc = r.headers.get("Cache-Control")
            if cc:
                ma = _parse_cache_control_max_age(cc)
                if ma:
                    _jwks_cache["max_age"] = ma
            return _jwks_cache.get("jwks")
        elif r.status_code == 304:
            # Not modified: update fetched_at
            _jwks_cache["fetched_at"] = now
            return _jwks_cache.get("jwks")
        else:
            # non-success: fall back to cache if present
            if _jwks_cache.get("jwks"):
                return _jwks_cache.get("jwks")
            r.raise_for_status()

def _find_jwk_for_kid(jwks: dict, kid: str):
    try:
        keys = jwks.get("keys") or []
        for k in keys:
            if k.get("kid") == kid:
                return k
    except Exception:
        return None
    return None

# Prometheus counters for per-recipe runs (optional)
if Counter is not None:
    try:
        RECIPE_RUNS = Counter('fbroom_recipe_runs_total', 'Total recipe runs by recipe and status', ['recipe_id', 'status'])
    except Exception:
        # If metrics were already registered (e.g., tests re-importing module), reuse existing collector if possible.
        try:
            from prometheus_client import REGISTRY
            names_map = getattr(REGISTRY, '_names_to_collectors', {})
            RECIPE_RUNS = names_map.get('fbroom_recipe_runs_total') or names_map.get('fbroom_recipe_runs') or None
        except Exception:
            RECIPE_RUNS = None
else:
    RECIPE_RUNS = None


# -- Sensitive file encryption helpers -------------------------------------------------
def _get_fernet():
    try:
        from cryptography.fernet import Fernet
    except Exception:
        return None
    key = os.environ.get('DATA_ENC_KEY')
    key_file = os.environ.get('DATA_ENC_KEY_FILE')
    if key_file:
        try:
            kf = Path(key_file)
            if kf.exists():
                key = kf.read_text(encoding='utf-8').strip()
        except Exception:
            key = key
    if not key:
        return None
    try:
        return Fernet(key.encode('utf-8'))
    except Exception:
        try:
            # maybe key already bytes/base64
            return Fernet(key)
        except Exception:
            return None


def save_sensitive_bytes(path: Path, data: bytes) -> Path:
    f = _get_fernet()
    if f:
        out = Path(str(path) + '.enc') if not str(path).endswith('.enc') else path
        out.write_bytes(f.encrypt(data))
        try:
            out.chmod(0o600)
        except Exception:
            pass
        return out
    else:
        path.write_bytes(data)
        try:
            path.chmod(0o600)
        except Exception:
            pass
        return path


def save_sensitive_json(path: Path, obj) -> Path:
    b = json.dumps(obj, ensure_ascii=False).encode('utf-8')
    return save_sensitive_bytes(path, b)


def load_sensitive_json(path: Path):
    if not path.exists():
        return None
    f = _get_fernet()
    try:
        # prefer reading bytes for encrypted files
        raw = path.read_bytes()
        if f:
            try:
                raw = f.decrypt(raw)
            except Exception:
                # if decryption fails, fall back to attempting utf-8 decode
                pass
        try:
            return json.loads(raw.decode('utf-8'))
        except Exception:
            return None
    except Exception:
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except Exception:
            return None

# -------------------------------------------------------------------------------------

# Application-wide JWT settings (cache a secret so tokens remain verifiable across calls)
JWT_SECRET = os.environ.get("JWT_SECRET") or uuid4().hex
JWT_ALGO = os.environ.get("JWT_ALGO") or "HS256"
TEAM_FEATURES_ENABLED = False

# Allow the Vite dev server and Tauri webview during local development.
# Configure CORS: in production use explicit origins via `CORS_ALLOW_ORIGINS` env (comma-separated).
if os.environ.get('ENV') == 'production':
    origins = []
    ao = os.environ.get('CORS_ALLOW_ORIGINS')
    if ao:
        origins = [o.strip() for o in ao.split(',') if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization", "Content-Type", "X-FalconBroom-Expected-Account",
            "X-FalconBroom-Filename",
        ],
    )
else:
    # Development: allow localhost and tauri schemes
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^(https?://(localhost|127\.0\.0\.1)(:\d+)?)$|^(tauri://localhost)$|^(https?://tauri\.localhost)$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


app.add_middleware(DesktopRequestGate)
app.add_middleware(account_deletion_gate.AccountRequestLockMiddleware)

@app.get("/desktop/remote-services")
def get_desktop_remote_services():
    if not remote_services.desktop_mode():
        raise HTTPException(status_code=404, detail="Not available")
    try:
        return remote_services.read_policy()
    except (OSError, ValueError) as error:
        logger.exception("Could not read desktop remote-service preferences")
        raise HTTPException(status_code=503, detail="Could not read remote-service preferences") from error


@app.post("/desktop/remote-services")
def set_desktop_remote_services(payload: dict):
    if not remote_services.desktop_mode():
        raise HTTPException(status_code=404, detail="Not available")
    try:
        if set(payload) != {"expected", "policy"} or not isinstance(payload["expected"], dict):
            raise ValueError("Invalid remote-service preferences request")
        policy = payload["policy"]
        remote_services.write_policy(policy, expected=payload["expected"])
        return policy
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except remote_services.RemoteServiceConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except remote_services.RemoteServiceError as error:
        raise HTTPException(status_code=423, detail=str(error)) from error
    except OSError as error:
        logger.exception("Could not save desktop remote-service preferences")
        raise HTTPException(status_code=503, detail="Could not save remote-service preferences") from error


@app.get("/desktop/remote-lease")
async def desktop_remote_lease():
    if not remote_services.desktop_mode():
        raise HTTPException(status_code=404, detail="Not available")
    try:
        policy = remote_services.read_policy()
    except (OSError, ValueError) as error:
        logger.exception("Could not read desktop remote-service preferences")
        raise HTTPException(status_code=503, detail="Could not read remote-service preferences") from error
    if not all(policy.values()):
        raise HTTPException(status_code=403, detail="Remote backend is blocked by your remote-service preferences")

    async def keep_open():
        while True:
            yield b"\n"
            await asyncio.sleep(1)

    return StreamingResponse(keep_open(), media_type="application/octet-stream")


@app.middleware("http")
async def _secure_headers_middleware(request: Request, call_next):
    desktop_secret = os.environ.get("FALCONBROOM_DESKTOP_SECRET")
    if desktop_secret and request.method != "OPTIONS":
        import hmac
        supplied = request.headers.get("X-FalconBroom-Desktop-Token", "")
        if not hmac.compare_digest(supplied.encode("utf-8"), desktop_secret.encode("utf-8")):
            return Response(status_code=401, content="Desktop session required")
    if (
        app.state.desktop_vault_missing_key
        and request.method != "OPTIONS"
        and not (
            request.url.path == "/health"
            or (request.method == "GET" and request.url.path == "/desktop/vault/profiles")
            or (request.method == "POST" and request.url.path in {"/desktop/vault/fresh", "/desktop/vault/restore", "/desktop/vault/select"})
        )
    ):
        return JSONResponse({"detail": "Desktop vault key is missing"}, status_code=503)
    # Enforce TLS in production
    if os.environ.get('ENV') == 'production':
        try:
            if request.url.scheme != 'https':
                return Response(status_code=400, content="HTTPS required")
        except Exception:
            pass
    exempt = (
        request.method == "OPTIONS"
        or request.url.path in {
            "/health", "/ready", "/me", "/signup", "/login", "/refresh",
            "/_client_log", "/desktop/remote-services", "/desktop/remote-lease",
            "/desktop/vault/fresh", "/desktop/vault/restore", "/desktop/vault/export",
            "/desktop/vault/profiles", "/desktop/vault/select",
        }
        or request.url.path.startswith("/desktop/account-workflow/")
    )
    scoped = (
        not exempt
        and _is_local_desktop_mode()
        and bool(desktop_secret)
        and os.environ.get("FALCONBROOM_DESKTOP_ACCOUNT_ISOLATION") == "1"
    )
    if scoped:
        if not desktop_vault.is_initialized():
            return JSONResponse({"detail": "Desktop account workspace is unavailable"}, status_code=503)
        project = os.environ.get("FALCONBROOM_DESKTOP_ACCOUNT_URL", "")
        try:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
                user = await verify_desktop_account(
                    client,
                    project,
                    request.headers.get("X-FalconBroom-Account-Publishable-Key", ""),
                    request.headers.get("authorization", ""),
                )
            if request.headers.get("X-FalconBroom-Expected-Account", "") != user["id"]:
                raise HTTPException(status_code=409, detail="Desktop account changed; retry the operation")
        except HTTPException as error:
            return JSONResponse({"detail": error.detail}, status_code=error.status_code)
        request.state.desktop_verified_user = user
        with account_workspace(project, user["id"]):
            try:
                for root in (UPLOAD_DIR, OUTPUTS_DIR, RECIPES_DIR, HISTORY_DIR, INSPECTIONS_DIR):
                    root.resolve()
            except (OSError, ValueError):
                logger.exception("Desktop account workspace is unavailable")
                return JSONResponse({"detail": "Desktop account workspace is unavailable"}, status_code=503)
            with desktop_vault.request_workspace():
                resp = await call_next(request)
    elif desktop_vault.is_initialized():
        with desktop_vault.request_workspace():
            resp = await call_next(request)
    else:
        resp = await call_next(request)
    # Standard security headers
    try:
        resp.headers['Strict-Transport-Security'] = 'max-age=63072000; includeSubDomains; preload'
        resp.headers['X-Frame-Options'] = 'DENY'
        resp.headers['X-Content-Type-Options'] = 'nosniff'
        resp.headers['Referrer-Policy'] = 'no-referrer-when-downgrade'
        resp.headers['Permissions-Policy'] = 'interest-cohort=()'
        # Conservative CSP; adjust for your frontend origins if needed
        resp.headers['Content-Security-Policy'] = "default-src 'self'; connect-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'"
        # Expose custom headers to browser (needed for download-delete token flow)
        try:
            # allow client JS to read the X-Delete-Token header returned on download_all
            existing = resp.headers.get('Access-Control-Expose-Headers')
            if existing:
                resp.headers['Access-Control-Expose-Headers'] = existing + ', X-Delete-Token'
            else:
                resp.headers['Access-Control-Expose-Headers'] = 'X-Delete-Token'
        except Exception:
            pass
    except Exception:
        logger.exception("Error in _get_user_from_token")
        pass
    return resp

cleaner = Cleaner()
UPLOAD_DIR = Path("data") / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
RECIPES_DIR = Path("data") / "recipes"
RECIPES_DIR.mkdir(parents=True, exist_ok=True)
HISTORY_DIR = Path("data") / "history"
HISTORY_DIR.mkdir(parents=True, exist_ok=True)
OUTPUTS_DIR = Path("data") / "outputs"
OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
INSPECTIONS_DIR = Path("data") / "inspections"
INSPECTIONS_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR = WorkspaceDirectory(UPLOAD_DIR)
RECIPES_DIR = WorkspaceDirectory(RECIPES_DIR)
HISTORY_DIR = WorkspaceDirectory(HISTORY_DIR)
OUTPUTS_DIR = WorkspaceDirectory(OUTPUTS_DIR)
INSPECTIONS_DIR = WorkspaceDirectory(INSPECTIONS_DIR)
JOBS_DIR = Path("data") / "jobs"
JOBS_DIR.mkdir(parents=True, exist_ok=True)
PRIVACY_DIR = Path("data") / "privacy"
PRIVACY_DIR.mkdir(parents=True, exist_ok=True)


def _record_files(root: Path, pattern: str = "*.json"):
    if current_account() is not None:
        for path in root.iterdir():
            if path.is_symlink():
                raise HTTPException(status_code=409, detail="Desktop account records are redirected")
    if desktop_vault.is_initialized():
        return [path for path in desktop_vault.logical_files(root) if path.match(pattern)]
    return list(root.glob(pattern))


def _read_record(path: Path):
    if current_account() is not None and (path.is_symlink() or desktop_vault.encrypted_path(path).is_symlink()):
        raise HTTPException(status_code=409, detail="Desktop account record is redirected")
    return json.loads(desktop_vault.read_text(path))


def _write_record(path: Path, record):
    data = json.dumps(record, indent=2, ensure_ascii=False).encode("utf-8")
    if desktop_vault.is_initialized():
        desktop_vault.write_encrypted_bytes(path, data)
    else:
        path.write_bytes(data)


def _delete_record(path: Path):
    if desktop_vault.is_initialized():
        desktop_vault.delete(path)
    else:
        path.unlink()


def _record_mtime(path: Path):
    encrypted = desktop_vault.encrypted_path(path)
    return (encrypted if desktop_vault.is_initialized() and encrypted.is_file() else path).stat().st_mtime


def _desktop_default_output(path: str) -> str:
    if desktop_vault.is_initialized() and Path(path).resolve() == (Path.cwd() / "output_from_text.csv"):
        return str(OUTPUTS_DIR / "output_from_text.csv")
    return path


def _desktop_legacy_output(path: str) -> str:
    if desktop_vault.is_initialized() and Path(path).resolve() == (Path.cwd() / "output_from_text.csv"):
        migrated = OUTPUTS_DIR / "output_from_text_legacy.csv"
        if desktop_vault.exists(migrated):
            return str(migrated)
    return path


def _create_join_history_for_file(out_path: Path):
    """Create a minimal join history record for an existing output file if none exists.
    This is used by the background watcher to automatically ingest externally-created join files.
    """
    try:
        # only create for files that look like join exports
        name = out_path.name.lower()
        if 'join' not in name:
            return False
        # avoid duplicate history for same output_path
        resolved = str(out_path.resolve())
        for p in _record_files(HISTORY_DIR, 'join_*.json'):
            try:
                j = _read_record(p)
                if j.get('output_path') and str(Path(j.get('output_path')).resolve()) == resolved:
                    return False
            except Exception:
                continue

        now = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
        rec = {
            'id': f"join_{uuid4().hex}",
            'type': 'join',
            'status': 'success',
            'created_at': now,
            'finished_at': now,
            'export_format': out_path.suffix.lstrip('.'),
            'output_path': str(out_path),
            'filename': out_path.name,
            # unknown provenance when ingested from filesystem
            'left_path': None,
            'right_path': None,
            'left_on': None,
            'right_on': None,
            'join_type': None,
        }
        dest = HISTORY_DIR / f"{rec['id']}.json"
        _write_record(dest, rec)
        logger.info('Created join history record for %s as %s', out_path, dest)
        return True
    except Exception:
        logger.exception('Failed to create join history for file: %s', out_path)
        return False


def _outputs_watcher(poll_interval: float = 5.0):
    """Background thread that polls OUTPUTS_DIR for new join-like files and ingests them into HISTORY_DIR.
    Runs in a daemon thread started at app startup.
    """
    if os.environ.get("FALCONBROOM_DESKTOP_ACCOUNT_ISOLATION") == "1":
        return
    try:
        seen = set()
        # initialize seen set from existing outputs
        for p in desktop_vault.logical_files(OUTPUTS_DIR):
            try:
                if desktop_vault.exists(p) and not p.name.endswith(".meta.json"):
                    seen.add(str(p.resolve()))
            except Exception:
                continue
        while True:
            try:
                for p in desktop_vault.logical_files(OUTPUTS_DIR):
                    try:
                        if not desktop_vault.exists(p) or p.name.endswith(".meta.json"):
                            continue
                        rp = str(p.resolve())
                        if rp in seen:
                            continue
                        # new file found
                        _create_join_history_for_file(p)
                        seen.add(rp)
                    except Exception:
                        continue
            except Exception:
                logger.exception('Error scanning outputs directory')
            time.sleep(poll_interval)
    except Exception:
        logger.exception('Outputs watcher exiting unexpectedly')



def _privacy_file(name: str) -> Path:
    return PRIVACY_DIR / name


def _load_privacy_json(name: str, default=None):
    p = _privacy_file(name)
    if not p.exists():
        return default if default is not None else {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default if default is not None else {}


def _save_privacy_json(name: str, data):
    p = _privacy_file(name)
    p.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _privacy_audit(event: str, payload: dict):
    if _is_local_desktop_mode() and desktop_vault.is_desktop_enabled():
        _append_audit_event(PRIVACY_DIR, event, payload or {})
        return
    rec = {"id": f"rec_{uuid4().hex[:8]}", "event": event, "timestamp": datetime.now(timezone.utc).isoformat().replace('+00:00','Z'), "payload": payload}
    logs = _load_privacy_json("privacy_records.json", []) or []
    logs.insert(0, rec)
    # keep most recent 1000
    _save_privacy_json("privacy_records.json", logs[:1000])
    # also write single record file for audit
    try:
        p = PRIVACY_DIR / f"{rec['id']}.json"
        p.write_text(json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    try:
        _append_audit_event(PRIVACY_DIR, event, payload or {})
    except Exception:
        pass


def _append_audit_event(audit_dir: Path, event: str, payload: dict):
    """Append a tamper-evident audit record using an HMAC chain.
    Stores `audit.log` and a small `audit.prev` file containing the last HMAC.
    Requires `AUDIT_HMAC_KEY` env var to enable HMAC; otherwise falls back to plain append.
    """
    if _is_local_desktop_mode() and desktop_vault.is_desktop_enabled():
        try:
            _require_desktop_consent_storage()
            source = audit_dir.resolve().relative_to(Path("data").resolve()).as_posix()
            desktop_audit.append(source, event, payload or {}, datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
            return True
        except Exception:
            logger.exception("Desktop audit storage failed")
            raise
    try:
        audit_dir.mkdir(parents=True, exist_ok=True)
        audit_file = audit_dir / "audit.log"
        prev_file = audit_dir / "audit.prev"
        now_ts = datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
        entry = {"event": event, "payload": payload or {}, "ts": now_ts}
        # compact deterministic JSON for HMAC
        raw = json.dumps(entry, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
        key = os.environ.get("AUDIT_HMAC_KEY")
        if key:
            try:
                import hmac, hashlib
                prev = prev_file.read_text(encoding='utf-8') if prev_file.exists() else ""
                mac = hmac.new(key.encode('utf-8'), (prev + raw).encode('utf-8'), hashlib.sha256).hexdigest()
                rec = {"data": entry, "hmac": mac}
                with open(audit_file, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                try:
                    prev_file.write_text(mac, encoding='utf-8')
                except Exception:
                    pass
                return True
            except Exception:
                # fall through to plain append
                pass
        # fallback plain append
        try:
            with open(audit_file, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            return True
        except Exception:
            return False
    except Exception:
        return False


def _is_opted_out(user_id: Optional[str] = None, email: Optional[str] = None) -> bool:
    outs = _load_privacy_json("opt_outs.json", []) or []
    for o in outs:
        if user_id and o.get("user_id") and str(o.get("user_id")) == str(user_id):
            return True
        if email and o.get("email") and str(o.get("email")).lower() == str(email).lower():
            return True
    return False


# Connected websockets for broadcasting shared-upload updates
_connected_ws = set()

async def _broadcast_shared_update_message(message: dict):
    import asyncio
    to_remove = []
    # broadcasts are change notifications only; never include file paths or names
    text = json.dumps({"type": message.get("type")}, default=str)
    for ws in list(_connected_ws):
        try:
            await ws.send_text(text)
        except Exception:
            try:
                await ws.close()
            except Exception:
                pass
            to_remove.append(ws)
    for ws in to_remove:
        _connected_ws.discard(ws)



class SourceSpec(BaseModel):
    path: str


class ReviewOptionsSpec(BaseModel):
    path: str
    text: str
    column: Optional[str] = None


@app.post("/review-options")
def review_options_endpoint(spec: ReviewOptionsSpec, request: Request):
    from .review_options import review_options
    try:
        _require_owned_file(spec.path, _file_access_user(request))
        return {"options": review_options(spec.path, spec.text, spec.column)}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


class SourceInspectSpec(BaseModel):
    path: str
    offset: int = 0
    limit: int = 100
    sheet_name: Optional[str] = None


class TextRecipeSpec(BaseModel):
    instruction: str
    source_path: str
    output_path: str = "output.csv"
    suggested_steps: Optional[list[dict[str, Any]]] = None
    regression_model: Optional[str] = None
    regression_features: Optional[list] = None
    regression_group_by: Optional[str] = None
    treat_as_missing: Optional[list] = None


class JoinSuggestionSpec(BaseModel):
    left_path: str
    right_path: str


class JoinPreviewSpec(BaseModel):
    left_path: str
    right_path: str
    left_on: Optional[list] = None
    right_on: Optional[list] = None
    join_type: Optional[str] = "inner"  # inner,left,right,outer,anti
    sample: Optional[int] = 10
    conflict_resolution: Optional[dict] = None


class JoinExportSpec(JoinPreviewSpec):
    export_format: Optional[str] = "csv"  # csv,xlsx,pandas,sql
    filename: Optional[str] = None


class SourceResolveSpec(BaseModel):
    path: str


class PatchSpec(BaseModel):
    path: str
    patches: list = []
    recipe: Optional[dict] = None


class SnapshotCleanupSpec(BaseModel):
    days: int = 30


class SnapshotRollbackSpec(BaseModel):
    snapshot_path: str
    dest_name: Optional[str] = None


@app.get("/health")
def health():
    if app.state.desktop_vault_missing_key:
        code = "vault_key_unavailable" if app.state.desktop_vault_unlock_error else "vault_key_missing"
        return JSONResponse({"status": "error", "code": code}, status_code=503)
    return {"status": "ok"}


@app.post("/desktop/vault/fresh")
def start_fresh_desktop_vault(payload: dict):
    if not app.state.desktop_vault_missing_key or not _is_local_desktop_mode() or not desktop_vault.is_desktop_enabled():
        raise HTTPException(status_code=409, detail="A fresh start is not available")
    if payload != {"confirmation": "START FRESH"}:
        raise HTTPException(status_code=400, detail="Confirm the fresh start")
    base = os.environ.get("FALCONBROOM_DESKTOP_PROFILE_BASE")
    profile = os.environ.get("FALCONBROOM_DESKTOP_PROFILE")
    if not base or not profile:
        raise HTTPException(status_code=503, detail="Desktop profile coordination is unavailable")
    try:
        desktop_profiles.create_fresh_profile(Path(base), profile)
    except (desktop_vault.DesktopVaultError, OSError) as error:
        logger.exception("Could not create a fresh desktop profile")
        raise HTTPException(status_code=409, detail="Could not create a fresh profile; existing data was preserved") from error
    return {"status": "restart_required"}


@app.get("/desktop/vault/profiles")
def get_desktop_vault_profiles():
    if not _is_local_desktop_mode() or not desktop_vault.is_desktop_enabled():
        raise HTTPException(status_code=404, detail="Not available")
    base = os.environ.get("FALCONBROOM_DESKTOP_PROFILE_BASE")
    current = os.environ.get("FALCONBROOM_DESKTOP_PROFILE")
    if not base or not current:
        raise HTTPException(status_code=503, detail="Desktop profile coordination is unavailable")
    try:
        return {"current": current, "profiles": desktop_profiles.list_profiles(Path(base))}
    except (desktop_vault.DesktopVaultError, OSError) as error:
        logger.exception("Could not list desktop profiles")
        raise HTTPException(status_code=503, detail="Could not list desktop profiles") from error


@app.post("/desktop/vault/select")
def select_desktop_vault_profile(payload: dict):
    if not _is_local_desktop_mode() or not desktop_vault.is_desktop_enabled():
        raise HTTPException(status_code=404, detail="Not available")
    if set(payload) != {"profile", "confirmation"} or payload["confirmation"] != "OPEN PROFILE" or not isinstance(payload["profile"], str):
        raise HTTPException(status_code=400, detail="Confirm the profile selection")
    base = os.environ.get("FALCONBROOM_DESKTOP_PROFILE_BASE")
    current = os.environ.get("FALCONBROOM_DESKTOP_PROFILE")
    if not base or not current:
        raise HTTPException(status_code=503, detail="Desktop profile coordination is unavailable")
    try:
        desktop_profiles.select_profile(Path(base), current, payload["profile"])
    except (desktop_vault.DesktopVaultError, OSError) as error:
        logger.exception("Could not select desktop profile")
        raise HTTPException(status_code=409, detail="Could not select profile; existing data was preserved") from error
    return {"status": "restart_required"}


@app.post("/desktop/vault/export")
def export_desktop_vault(payload: dict):
    if not _is_local_desktop_mode() or not desktop_vault.is_desktop_enabled() or not desktop_vault.is_initialized():
        raise HTTPException(status_code=404, detail="Not available")
    if set(payload) != {"destination", "passphrase"} or not isinstance(payload["destination"], str):
        raise HTTPException(status_code=400, detail="Invalid recovery export request")
    base = os.environ.get("FALCONBROOM_DESKTOP_PROFILE_BASE")
    local = os.environ.get("LOCALAPPDATA")
    if not base or not local:
        raise HTTPException(status_code=503, detail="Desktop recovery coordination is unavailable")
    try:
        desktop_recovery.export_recovery_file(
            Path(payload["destination"]), payload["passphrase"],
            (Path(base), Path(local) / "com.falconbroom.ui"),
        )
    except desktop_vault.DesktopVaultError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except (OSError, ValueError) as error:
        logger.exception("Could not save desktop recovery file")
        raise HTTPException(status_code=500, detail="Could not save recovery file; choose another destination") from error
    return {"status": "saved"}


@app.post("/desktop/vault/restore")
def restore_desktop_vault(payload: dict):
    if not app.state.desktop_vault_missing_key or not _is_local_desktop_mode() or not desktop_vault.is_desktop_enabled():
        raise HTTPException(status_code=409, detail="Vault recovery is not available")
    import base64
    import binascii
    if set(payload) != {"recovery_file", "passphrase"} or not isinstance(payload["recovery_file"], str):
        raise HTTPException(status_code=400, detail="Invalid recovery request")
    if len(payload["recovery_file"]) > 256:
        raise HTTPException(status_code=400, detail="Invalid recovery file")
    try:
        bundle = base64.b64decode(payload["recovery_file"], validate=True)
        desktop_recovery.restore_key(Path.cwd() / "data", bundle, payload["passphrase"])
    except (binascii.Error, ValueError, desktop_vault.DesktopVaultError, OSError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {"status": "restart_required"}


def _account_temporary_directory(user_id: str) -> Path:
    if not isinstance(user_id, str) or not user_id or len(user_id) > 128:
        raise ValueError("Invalid account identifier for temporary storage")
    digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()
    base = Path("data") / "temporary"
    accounts = base / "accounts"
    target = accounts / digest
    for path in (Path("data"), base, accounts, target):
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError("Account temporary storage is redirected")
    accounts.mkdir(parents=True, exist_ok=True)
    target.mkdir(exist_ok=True)
    if target.resolve().parent != accounts.resolve():
        raise ValueError("Account temporary storage is redirected")
    return target.resolve()


def _remove_account_temporary_data(user_id: str) -> None:
    if not isinstance(user_id, str) or not user_id or len(user_id) > 128:
        raise ValueError("Invalid account identifier for temporary storage")
    base = Path("data") / "temporary"
    accounts = base / "accounts"
    target = accounts / hashlib.sha256(user_id.encode("utf-8")).hexdigest()
    for path in (Path("data"), base, accounts, target):
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError("Account temporary storage is redirected")
    if not target.exists():
        return
    if target.resolve().parent != accounts.resolve():
        raise ValueError("Account temporary storage is redirected")
    for folder, directories, files in os.walk(target, topdown=True, followlinks=False):
        current = Path(folder)
        for name in directories + files:
            child = current / name
            if child.is_symlink() or getattr(child, "is_junction", lambda: False)():
                raise ValueError("Account temporary storage contains a redirected path")
    shutil.rmtree(target)


def _account_backup_roots():
    return {
        "uploads": UPLOAD_DIR,
        "outputs": OUTPUTS_DIR,
        "recipes": RECIPES_DIR,
        "history": HISTORY_DIR,
        "inspections": INSPECTIONS_DIR,
    }


@app.post("/account/vault-backup/export")
def export_account_vault_backup(payload: dict, request: Request):
    if not desktop_vault.is_cloud_enabled():
        raise HTTPException(status_code=404, detail="Not available")
    if set(payload) != {"passphrase"} or not isinstance(payload["passphrase"], str):
        raise HTTPException(status_code=400, detail="Invalid account backup request")
    user = _file_access_user(request)
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=401, detail="Authenticated account required")
    temp_root = _account_temporary_directory(str(user["id"]))
    try:
        backup_path = account_backup.create_backup(
            str(user["id"]), _account_backup_roots(), temp_root, payload["passphrase"],
        )
    except account_backup.AccountBackupError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not create encrypted account backup")
        raise HTTPException(status_code=500, detail="Could not create the encrypted account backup") from error
    return FileResponse(
        backup_path, media_type="application/octet-stream",
        filename="falconbroom-account-backup.fbaccountbackup",
        headers={
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
        background=BackgroundTask(_remove_account_temporary_data, str(user["id"])),
    )


@app.post("/account/vault-backup/restore")
def restore_account_vault_backup(
    request: Request, backup_file: UploadFile = File(...), passphrase: str = Form(...),
):
    if not desktop_vault.is_cloud_enabled():
        raise HTTPException(status_code=404, detail="Not available")
    user = _file_access_user(request)
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=401, detail="Authenticated account required")
    try:
        result = account_backup.restore_backup(
            str(user["id"]), _account_backup_roots(),
            _account_temporary_directory(str(user["id"])),
            backup_file.file, passphrase,
        )
    except account_backup.AccountBackupError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not restore encrypted account backup")
        raise HTTPException(status_code=500, detail="Could not restore the encrypted account backup") from error
    return result


@app.get("/ready")
def ready():
    """Readiness endpoint: true when essential startup completed."""
    try:
        return {"ready": bool(getattr(app.state, 'ready', False))}
    except Exception:
        return {"ready": False}


@app.get("/metrics")
def metrics_endpoint():
    """Prometheus metrics endpoint (if prometheus_client installed)."""
    try:
        if generate_latest is None:
            raise HTTPException(status_code=501, detail="Prometheus metrics not available")
        data = generate_latest()
        return Response(content=data, media_type=CONTENT_TYPE_LATEST)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="metrics error")


@app.get("/monitor")
def monitor_page():
    """Simple monitoring page that displays Prometheus metrics."""
    html = """
    <html><head><title>FalconBroom Monitor</title></head>
    <body>
    <h1>FalconBroom Monitor</h1>
    <div id="metrics">Loading metrics…</div>
    <script>
    async function load(){
      try{
        const r = await fetch('/metrics');
        const t = await r.text();
        document.getElementById('metrics').innerText = t;
      }catch(e){document.getElementById('metrics').innerText = 'Metrics not available: '+e}
    }
    load();
    </script>
    </body></html>
    """
    return Response(content=html, media_type='text/html')


@app.get('/lineage')
def lineage_page(request: Request):
    """Simple lineage/ history viewer that lists recent run history files."""
    user = _file_access_user(request)
    try:
        files = []
        for p in sorted(_record_files(HISTORY_DIR, 'run_*.json'), reverse=True)[:50]:
            try:
                data = _read_record(p)
            except Exception:
                data = {"id": p.name}
            if not _record_is_owned(data, user):
                continue
            files.append((p.name, data))
        rows = ''
        for name, data in files:
            rows += f"<li><strong>{name}</strong>: {data.get('status') or ''} - {data.get('started_at') or ''}</li>"
        html = f"<html><body><h1>Lineage / History</h1><ul>{rows}</ul></body></html>"
        return Response(content=html, media_type='text/html')
    except Exception:
        raise HTTPException(status_code=500, detail='lineage error')


@app.get('/admin/metrics')
def admin_metrics_tab(request: Request):
        """Admin-only metrics tab for the desktop app. Requires admin token or admin user."""
        # enforce admin access
        try:
                _require_admin(request)
        except HTTPException:
                raise
        except Exception:
                raise HTTPException(status_code=403, detail='Admin required')

        # serve a simple tab page that fetches /metrics
        html = """
        <html><head><title>Admin Metrics</title></head>
        <body>
        <h1>Admin Metrics</h1>
        <p>This tab is visible only to admins. It fetches the Prometheus metrics endpoint.</p>
        <pre id="metrics">Loading metrics…</pre>
        <script>
        async function load(){
            try{
                const token = window.localStorage.getItem('falconbroom_access_token') || '';
                const headers = token ? {'Authorization': 'Bearer ' + token} : {};
                const r = await fetch('/metrics', {headers: headers, credentials: 'include'});
                const t = await r.text();
                document.getElementById('metrics').innerText = t;
            }catch(e){document.getElementById('metrics').innerText = 'Metrics not available: '+e}
        }
        load();
        </script>
        </body></html>
        """
        return Response(content=html, media_type='text/html')


@app.post("/upload")
async def upload_file(request: Request, file: UploadFile = File(...)):
    return await _process_upload(request, file)


@app.post("/desktop/upload-stream")
async def upload_desktop_stream(request: Request):
    from urllib.parse import unquote

    if not remote_services.desktop_mode() or not desktop_vault.is_initialized():
        raise HTTPException(status_code=404, detail="Streaming upload requires the local desktop backend")
    encoded_name = request.headers.get("X-FalconBroom-Filename", "")
    if not encoded_name or len(encoded_name) > 2048:
        raise HTTPException(status_code=400, detail="Invalid upload filename")
    try:
        filename = unquote(encoded_name, encoding="utf-8", errors="strict")
    except UnicodeError as error:
        raise HTTPException(status_code=400, detail="Invalid upload filename") from error
    if not filename or len(filename) > 255 or any(char in filename for char in "\x00/\\"):
        raise HTTPException(status_code=400, detail="Invalid upload filename")

    class RequestUpload:
        def __init__(self):
            self.filename = filename
            self.chunks = request.stream().__aiter__()
            self.pending = b""

        async def read(self, size):
            while not self.pending:
                try:
                    self.pending = await self.chunks.__anext__()
                except StopAsyncIteration:
                    return b""
            chunk, self.pending = self.pending[:size], self.pending[size:]
            return chunk

    return await _process_upload(request, RequestUpload())


async def _process_upload(request: Request, file):
    try:
        user = _file_access_user(request)
        filename = file.filename or "upload"
        source_path = Path(filename)
        suffix = source_path.suffix.lower() or ".bin"
        stem = source_path.stem.strip() or "upload"
        safe_stem = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in stem)
        encrypted_desktop = desktop_vault.is_initialized()
        if encrypted_desktop:
            target = desktop_vault.current_workspace() / f"{safe_stem}_{uuid4().hex[:8]}{suffix}"
            conversion_dir = desktop_vault.current_workspace()
        else:
            target = UPLOAD_DIR / f"{safe_stem}_{uuid4().hex[:8]}{suffix}"
            conversion_dir = UPLOAD_DIR

        first_chunk = await file.read(1024 * 1024)
        if not first_chunk:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")

        uploaded_size = 0
        with target.open("wb") as target_file:
            chunk = first_chunk
            while chunk:
                target_file.write(chunk)
                uploaded_size += len(chunk)
                chunk = await file.read(1024 * 1024)

        if encrypted_desktop:
            conversion = convert_uploaded_file(
                target,
                conversion_dir,
                wait_for_extended_diags=True,
                logical_source_path=UPLOAD_DIR / target.name,
            )
        else:
            conversion = convert_uploaded_file(target, conversion_dir)
        if encrypted_desktop:
            source_logical = UPLOAD_DIR / target.name
            normalized_logical = UPLOAD_DIR / Path(conversion["normalized_path"]).name
            metadata_logical = normalized_logical.with_suffix(".json")
            source_temp = Path(conversion["source_path"])
            normalized_temp = Path(conversion["normalized_path"])
            metadata_temp = Path(conversion["metadata_path"])
            conversion["source_path"] = str(source_logical)
            conversion["normalized_path"] = str(normalized_logical)
            conversion["metadata_path"] = str(metadata_logical)
            conversion["path"] = str(normalized_logical)

            try:
                conversion_metadata = json.loads(metadata_temp.read_text(encoding="utf-8"))
                conversion_metadata["source_path"] = str(source_logical)
                conversion_metadata["normalized_path"] = str(normalized_logical)
                conversion_metadata["path"] = str(normalized_logical)
                metadata_temp.write_text(
                    json.dumps(conversion_metadata, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
            except (OSError, ValueError, TypeError) as error:
                raise HTTPException(status_code=500, detail="Could not secure upload metadata") from error

            metadata_user = user
            if metadata_user is None and _desktop_test_ownership_enabled():
                metadata_user = await _desktop_test_verified_user(request)
            elif metadata_user is None:
                try:
                    metadata_user = _require_auth(request)
                except HTTPException as error:
                    if error.status_code != 401:
                        raise
            owner_metadata = {
                "uploaded_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            }
            if metadata_user:
                owner_metadata["owner"] = {
                    "user_id": metadata_user.get("id"),
                    "username": metadata_user.get("username"),
                    "email": metadata_user.get("email"),
                }

            desktop_vault.seal_file(
                source_temp, desktop_vault.encrypted_path(source_logical)
            )
            desktop_vault.seal_file(
                normalized_temp, desktop_vault.encrypted_path(normalized_logical)
            )
            desktop_vault.seal_file(
                metadata_temp, desktop_vault.encrypted_path(metadata_logical)
            )
            for created in {source_logical, normalized_logical, metadata_logical}:
                desktop_vault.write_encrypted_bytes(
                    created.with_name(created.name + ".meta.json"),
                    json.dumps(owner_metadata, indent=2, ensure_ascii=False).encode("utf-8"),
                )
        if not encrypted_desktop and user:
            for created in {str(target), conversion.get("path"), conversion.get("normalized_path"), conversion.get("source_path"), conversion.get("metadata_path")}:
                if created:
                    created_path = Path(created).resolve()
                    if not created_path.is_relative_to(UPLOAD_DIR.resolve()) or not created_path.is_file():
                        raise HTTPException(status_code=500, detail="Invalid upload conversion path")
                    _write_file_owner(created_path, user)
        if not encrypted_desktop:
            # Preserve optional owner metadata for authenticated desktop uploads.
            metadata_user = user
            if metadata_user is None:
                try:
                    metadata_user = _require_auth(request)
                except HTTPException as error:
                    if error.status_code != 401:
                        raise
            meta = Path(conversion["path"]).parent / (Path(conversion["path"]).name + ".meta.json")
            existing = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}
            if metadata_user:
                existing["owner"] = {"user_id": metadata_user.get("id"), "username": metadata_user.get("username"), "email": metadata_user.get("email")}
            existing.setdefault("uploaded_at", datetime.now(timezone.utc).isoformat().replace('+00:00','Z'))
            meta.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")
        # notify websocket clients of updated uploads list
        try:
            import asyncio
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(_broadcast_shared_update_message({"type": "uploads_changed"}))
            except RuntimeError:
                # no running loop in this thread/process — skip scheduling
                pass
        except Exception:
            pass
        resp = {
            "path": conversion["path"],
            "normalized_path": conversion["normalized_path"],
            "source_path": conversion["source_path"],
            "source_kind": conversion["source_kind"],
            "name": file.filename,
            "size": uploaded_size,
            "row_count": conversion["row_count"],
            "warnings": conversion["warnings"],
        }
        # include immediate diagnostics if present (profile, inspect_preview, suggestions)
        try:
            if conversion.get('profile') is not None:
                resp['profile'] = conversion.get('profile')
            if conversion.get('inspect_preview') is not None:
                resp['inspect_preview'] = conversion.get('inspect_preview')
            if conversion.get('suggestions') is not None:
                resp['suggestions'] = conversion.get('suggestions')
            # include plain-language suggestions generated at conversion time
            if conversion.get('plain_language_suggestions') is not None:
                resp['plain_language_suggestions'] = conversion.get('plain_language_suggestions')
        except Exception:
            pass
        return resp
    except HTTPException:
        raise
    except Exception as e:
        logger.exception('Unhandled error in /debug/recipe_from_text')
        # Return a concise error message but ensure the stacktrace is logged.
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/profile")
def profile(spec: SourceSpec, request: Request):
    try:
        user = _file_access_user(request)
        _require_owned_file(spec.path, user)
        profile = cleaner.profile(spec.path)
        return {"profile": profile}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _source_xlsx_bytes(path: str, user: Optional[dict]) -> Optional[bytes]:
    source = Path(path)
    if source.suffix.lower() == ".xlsx":
        _require_owned_file(path, user)
        return desktop_vault.read_bytes(source)

    metadata_path = source.with_suffix(".json")
    if not desktop_vault.exists(metadata_path):
        return None
    _require_owned_file(str(metadata_path), user)
    try:
        metadata = _read_record(metadata_path)
    except (OSError, ValueError, TypeError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not read protected upload metadata for worksheet preview")
        raise HTTPException(status_code=500, detail="Could not read upload metadata") from error
    if not isinstance(metadata, dict) or metadata.get("source_kind") != "xlsx":
        return None

    original_path = metadata.get("source_path")
    if not isinstance(original_path, str) or Path(original_path).suffix.lower() != ".xlsx":
        raise HTTPException(status_code=409, detail="The uploaded workbook reference is invalid")
    owned_source = _require_owned_file(original_path, user)
    try:
        return desktop_vault.read_bytes(owned_source)
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not read protected workbook for worksheet preview")
        raise HTTPException(status_code=500, detail="Could not read uploaded workbook") from error


def _inspect_xlsx_table(table, path: str, sheet_name: str, offset: int, limit: int) -> dict:
    def is_number(value: Any) -> bool:
        if value is None:
            return False
        text = str(value).strip()
        if not text:
            return False
        if text.startswith("(") and text.endswith(")"):
            text = "-" + text[1:-1]
        text = re.sub(r"[\$\£\€\¥\₹]", "", text).replace(",", "").replace(" ", "")
        try:
            float(text)
            return True
        except ValueError:
            return False

    columns = list(table.columns)
    rows = [
        {
            column: value.expression if isinstance(value, strict_workflow.WorkflowFormula) else value
            for column, value in zip(columns, row)
        }
        for row in table.rows
    ]
    diagnostics = {}
    total = len(rows)
    for column in columns:
        values = [row.get(column) for row in rows]
        missing_positions = [
            index + 1 for index, value in enumerate(values)
            if value is None or (isinstance(value, str) and not value.strip())
        ][:20]
        missing_count = sum(
            1 for value in values
            if value is None or (isinstance(value, str) and not value.strip())
        )
        unique_count = len({
            value for value in values
            if value is not None and value != ""
        })
        numeric_count = sum(
            1 for value in values
            if value is not None and value != "" and is_number(value)
        )
        diagnostics[column] = {
            "missing_count": missing_count,
            "missing_positions_sample": missing_positions,
            "missing_pct": round(100 * missing_count / total, 2) if total else 0,
            "unique_count": unique_count,
            "mixed_type": numeric_count > 0 and numeric_count < total - missing_count,
            "constant": unique_count <= 1,
        }

    safe_offset = max(0, int(offset))
    safe_limit = max(1, min(int(limit), 500))
    page = rows[safe_offset:safe_offset + safe_limit]
    return {
        "path": path,
        "sheet_name": sheet_name,
        "row_count": total,
        "column_count": len(columns),
        "columns": columns,
        "rows": page,
        "offset": safe_offset,
        "limit": safe_limit,
        "returned_rows": len(page),
        "has_prev": safe_offset > 0,
        "has_next": safe_offset + safe_limit < total,
        "diagnostics": diagnostics,
    }


@app.post("/inspect")
async def inspect(spec: SourceInspectSpec, request: Request):
    try:
        user = _file_access_user(request)
        _require_owned_file(spec.path, user)
        if user is None and _desktop_test_ownership_enabled():
            candidate = await _desktop_test_verified_user(request)
            if candidate is not None:
                try:
                    _require_owned_file(spec.path, candidate)
                except HTTPException as error:
                    if error.status_code != 404:
                        raise
                    logger.info("Desktop inspection source ownership requires review")
                else:
                    user = candidate
        workbook_bytes = _source_xlsx_bytes(spec.path, user)
        if workbook_bytes is None:
            if spec.sheet_name:
                raise HTTPException(status_code=400, detail="Worksheet selection requires an XLSX file")
            inspection = cleaner.inspect_source(spec.path, offset=spec.offset, limit=spec.limit)
            sheets = []
            selected_sheet = None
        else:
            try:
                sheets = strict_workbook.list_sheets(workbook_bytes)
                if spec.sheet_name is None and len(sheets) != 1:
                    return {"inspection": None, "sheets": sheets, "sheet_name": None}
                selected_sheet = spec.sheet_name or sheets[0]
                table = strict_workbook.read_xlsx(workbook_bytes, selected_sheet)
                inspection = _inspect_xlsx_table(
                    table, spec.path, selected_sheet, spec.offset, spec.limit
                )
            except strict_workflow.WorkflowValidationError as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
        # persist full inspection JSON for auditing and later retrieval
        insp_id = f"inspection_{uuid4().hex[:8]}"
        dest = INSPECTIONS_DIR / f"{insp_id}.json"
        payload = {"id": insp_id, "created_at": datetime.now(timezone.utc).isoformat().replace('+00:00','Z'), "path": spec.path, "inspection": inspection}
        if selected_sheet:
            payload["sheet_name"] = selected_sheet
        if user:
            payload["owner"] = {"user_id": str(user["id"])}
        write_inspection(dest, payload)
        return {
            "inspection": inspection,
            "sheets": sheets,
            "sheet_name": selected_sheet,
            "dump_id": insp_id,
            "dump_path": str(dest),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/resolve-source")
def resolve_source_endpoint(spec: SourceResolveSpec, request: Request):
    try:
        user = _file_access_user(request)
        _require_owned_file(spec.path, user)
        resolved = resolve_source(spec.path)
        return {"source": resolved.to_dict()}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/suggest")
def suggest(spec: SourceSpec, request: Request):
    try:
        user = _file_access_user(request)
        _require_owned_file(spec.path, user)
        profile = cleaner.profile(spec.path)
        # get a sample of rows to allow cross-column type inference (move/swap suggestions)
        inspection = cleaner.inspect_source(spec.path, offset=0, limit=500)
        sample_rows = inspection.get('rows') if isinstance(inspection, dict) else None
        suggestions = cleaner.suggest_fixes(profile, sample_rows=sample_rows, path=spec.path)
        return {"suggestions": suggestions}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/metadata")
def metadata(spec: SourceSpec, request: Request):
    """Return persisted metadata for a normalized upload and regenerate suggestions if missing.

    This endpoint is useful for the frontend to fetch the upload's diagnostics and
    editable plain-English suggestions after upload or on-demand.
    """
    try:
        user = _file_access_user(request)
        _require_owned_file(spec.path, user)
        path = spec.path
        metadata = {}
        md_path = Path(path).with_suffix('.json')
        if desktop_vault.exists(md_path):
            if user:
                _require_owned_file(str(md_path), user)
            metadata = json.loads(desktop_vault.read_text(md_path))

        # ensure basic fields
        metadata.setdefault('normalized_path', path)
        metadata['path'] = path

        # populate profile/inspect if absent
        try:
            if 'profile' not in metadata:
                metadata['profile'] = cleaner.profile(path)
        except Exception:
            pass
        try:
            if 'inspect_preview' not in metadata:
                metadata['inspect_preview'] = cleaner.inspect_source(path, offset=0, limit=20)
                try:
                    metadata['diagnostics'] = metadata['inspect_preview'].get('diagnostics') if isinstance(metadata.get('inspect_preview'), dict) else None
                except Exception:
                    pass
        except Exception:
            pass

        # suggestions from profile if missing
        try:
            if 'suggestions' not in metadata and isinstance(metadata.get('profile'), dict):
                metadata['suggestions'] = [
                    {"column": col, "score": score, "reason": reason}
                    for col, score, reason in suggest_columns_to_clean(metadata.get('profile'))
                ]
        except Exception:
            pass

        # Preserve the upload-time suggestions; older metadata may not have them.
        if not isinstance(metadata.get('plain_language_suggestions'), list):
            metadata['plain_language_suggestions'] = generate_plain_language_suggestions(metadata)

        return {"metadata": metadata}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/debug/recipe_from_text")
async def debug_recipe_from_text(request: Request):
    """Debug endpoint: accept either a plain-English `instruction` (string) or a
    deterministic `json_step` (dict). When `json_step` is provided the server
    will build a `Recipe` containing that single step and return a preview.
    """
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid JSON body: {exc}")

    try:
        # Support: { instruction: <str> , source_path: <path>, output_path: <path> }
        # or: { json_step: <dict>, source_path: <path>, output_path: <path> }
        instruction = payload.get('instruction')
        json_step = payload.get('json_step')
        # Accept alternative key names for structured step payloads
        if json_step is None:
            for alt in ('jsonStep', 'json-step', 'step', 'action_step'):
                if alt in payload:
                    json_step = payload.get(alt)
                    break
        # If json_step is a JSON string, attempt to parse it
        if isinstance(json_step, str):
            try:
                parsed = json.loads(json_step)
                json_step = parsed
            except Exception:
                # leave as-is (will be rejected later)
                pass
        # If caller passed a dict as `instruction`, treat it as `json_step`
        if isinstance(instruction, dict) and not json_step:
            json_step = instruction
            instruction = None

        source_path = payload.get('source_path') or payload.get('sourcePath') or payload.get('source')
        output_path = payload.get('output_path') or payload.get('outputPath') or payload.get('output') or 'output.csv'
        user = _file_access_user(request)
        if source_path:
            _require_owned_file(source_path, user)

        recipe = None
        recipe_json = None

        if json_step is not None:
            # Build a minimal recipe dict containing the single provided step
            recipe_json = {
                'cleaning_steps': [json_step],
                'sources': [{'path': source_path}] if source_path else [],
                'outputs': [],
                'output_path': output_path,
            }
            try:
                recipe = Recipe.model_validate(recipe_json)
            except Exception:
                try:
                    recipe = Recipe(**recipe_json)
                except Exception:
                    # Fall back to keeping recipe_json as-is and let preview handle dict
                    recipe = None
        else:
            if not instruction or not source_path:
                raise HTTPException(status_code=400, detail='instruction (string) and source_path are required when json_step is not provided')
            # Fallback to existing NL->recipe pathway
            profile = cleaner.profile(source_path)
            recipe = recipe_from_plain_english(instruction, profile, source_path, output_path)
            try:
                recipe_json = recipe.model_dump()
            except Exception:
                try:
                    recipe_json = recipe.dict()
                except Exception:
                    recipe_json = json.loads(json.dumps(recipe, default=str))

        # Defensive sanitization: same as before (keep behavior for map steps)
        try:
            if recipe is None and isinstance(recipe_json, dict):
                # rebuild pydantic Recipe if possible
                try:
                    recipe = Recipe.model_validate(recipe_json)
                except Exception:
                    try:
                        recipe = Recipe(**recipe_json)
                    except Exception:
                        recipe = None

            recipe_dict = recipe_json if isinstance(recipe_json, dict) else (recipe_json if hasattr(recipe_json, 'copy') else dict(recipe_json)) if recipe_json is not None else {}
            cs = recipe_dict.get('cleaning_steps') or []
            sanitized = []
            forbidden_tokens = set(['coerce', 'convert', 'cast', 'the', 'values', 'unparsable', 'intended', 'type'])
            prof_for_check = None
            try:
                prof_for_check = cleaner.profile(source_path) if source_path else None
            except Exception:
                prof_for_check = None
            for step in cs:
                try:
                    if (step.get('action') == 'map'):
                        params = step.get('params') or {}
                        col = step.get('column')
                        if not col or (prof_for_check and col not in prof_for_check):
                            continue
                        allowed_param_keys = set(['mapping', 'map'])
                        param_keys = set(params.keys())
                        mapping = {}
                        if 'mapping' in params and isinstance(params.get('mapping'), dict):
                            mapping = params.get('mapping')
                        elif 'map' in params and isinstance(params.get('map'), dict):
                            mapping = params.get('map')
                        elif 'mapping' in step and isinstance(step.get('mapping'), dict):
                            mapping = step.get('mapping')
                        else:
                            if param_keys and not (param_keys <= allowed_param_keys):
                                continue
                        bad = False
                        for k, v in (mapping.items() if isinstance(mapping, dict) else []):
                            ks = str(k).strip().lower()
                            vs = str(v).strip().lower()
                            if ks in forbidden_tokens or vs in forbidden_tokens or len(ks) <= 1 or len(vs) <= 1:
                                bad = True
                                break
                        if bad:
                            continue
                    sanitized.append(step)
                except Exception:
                    sanitized.append(step)
            if isinstance(recipe_json, dict):
                recipe_json['cleaning_steps'] = sanitized
            # rebuild pydantic Recipe if we modified recipe_json
            try:
                if recipe is None and isinstance(recipe_json, dict):
                    recipe = Recipe.model_validate(recipe_json)
            except Exception:
                try:
                    if recipe is None and isinstance(recipe_json, dict):
                        recipe = Recipe(**recipe_json)
                except Exception:
                    pass
        except Exception:
            pass

        # Compute preview
        _require_recipe_sources_owned(recipe if recipe is not None else recipe_json, user)
        preview = cleaner.preview_recipe(
            recipe if recipe is not None else recipe_json,
            n=5,
            source_path=source_path,
        )
        try:
            if PREVIEW_COUNTER is not None:
                PREVIEW_COUNTER.inc()
        except Exception:
            pass

        try:
            recipe_json_str = json.dumps(recipe_json, indent=2, ensure_ascii=False) if recipe_json is not None else None
            logger.debug('DEBUG RECIPE JSON: %s', recipe_json_str)
        except Exception:
            recipe_json_str = None
            logger.debug('DEBUG RECIPE JSON (non-serializable)')

        return {"recipe": recipe_json, "recipe_json_str": recipe_json_str, "preview": preview}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# Pydantic models for bucket suggestion and parquet write endpoints
class Bucket(BaseModel):
    min: Optional[float] = None
    max: Optional[float] = None
    label: str


class SuggestBucketsResponse(BaseModel):
    buckets: list[Bucket]

    class Config:
        schema_extra = {
            "example": {
                "buckets": [
                    {"min": 1.0, "max": 25.0, "label": "low"},
                    {"min": 25.1, "max": 75.0, "label": "medium"},
                    {"min": 75.1, "max": 100.0, "label": "high"},
                ]
            }
        }


class WriteParquetSpec(BaseModel):
    path: str = Field(..., example="data/uploads/sample.csv")
    out_path: Optional[str] = Field(None, example="reports/output.parquet")
    compression: Optional[str] = Field(None, example="snappy")
    atomic: Optional[bool] = Field(True, example=True)


# Explainability/OpenAPI models
class ExplainedStepPreview(BaseModel):
    column: Optional[str] = None
    before: Optional[List[Any]] = None
    after: Optional[List[Any]] = None
    class Config:
        schema_extra = {
            "examples": {
                "normalize": {"summary": "Normalized text preview", "value": {"column": "name", "before": ["Alice", "Bob"], "after": ["alice", "bob"]}},
                "impute": {"summary": "Imputation preview", "value": {"column": "age", "before": [None, 25], "after": [30, 25]}},
                "map": {"summary": "Mapping preview", "value": {"column": "status", "before": ["A","B"], "after": ["active","blocked"]}},
            }
        }


class ExplainedStepResponse(BaseModel):
    step: dict
    reason: str
    confidence: float
    preview: Optional[ExplainedStepPreview] = None
    class Config:
        schema_extra = {
            "examples": {
                "normalize": {
                    "summary": "Normalize step",
                    "value": {
                        "step": {"action": "normalize", "column": "name", "params": {"case": "lower"}},
                        "reason": "name appears to be a text column, so normalization is safe and deterministic.",
                        "confidence": 0.75,
                        "preview": {"column": "name", "before": ["Alice", "Bob"], "after": ["alice", "bob"]},
                    },
                },
                "impute": {
                    "summary": "Impute step",
                    "value": {
                        "step": {"action": "impute", "column": "age", "params": {"strategy": "median"}},
                        "reason": "age has missing values; using median imputation.",
                        "confidence": 0.8,
                        "preview": {"column": "age", "before": [None, 25], "after": [30, 25]},
                    },
                },
                "map": {
                    "summary": "Map values",
                    "value": {
                        "step": {"action": "map", "column": "status", "params": {"mapping": {"A": "active", "B": "blocked"}}},
                        "reason": "status mapped from short codes to readable labels.",
                        "confidence": 0.85,
                        "preview": {"column": "status", "before": ["A","B"], "after": ["active","blocked"]},
                    },
                },
                "cast": {
                    "summary": "Cast to datetime",
                    "value": {
                        "step": {"action": "cast", "column": "ts", "params": {"to": "datetime", "fmt": "%Y-%m-%d"}},
                        "reason": "attempt to coerce column to datetime",
                        "confidence": 0.6,
                        "preview": {"column": "ts", "before": ["2025-01-01", "2025-02-02"], "after": ["2025-01-01T00:00:00", "2025-02-02T00:00:00"]},
                    },
                },
                "regex_replace": {
                    "summary": "Regex replace",
                    "value": {
                        "step": {"action": "regex_replace", "column": "desc", "params": {"pattern": r"\d+", "replace": "#"}},
                        "reason": "remove numeric tokens from descriptions",
                        "confidence": 0.7,
                        "preview": {"column": "desc", "before": ["item 123","foo 45"], "after": ["item #","foo #"]},
                    },
                },
                "drop_column": {
                    "summary": "Drop column",
                    "value": {
                        "step": {"action": "drop_column", "column": "legacy_id", "params": {}},
                        "reason": "legacy_id is deprecated and will be removed.",
                        "confidence": 0.9,
                        "preview": {"column": "legacy_id", "before": ["x1","x2"], "after": [None, None]},
                    },
                },
            }
        }


class ExplainResponse(BaseModel):
    id: str
    explanations: List[ExplainedStepResponse]
    class Config:
        schema_extra = {
            "examples": {
                "single_normalize": {
                    "summary": "Single normalize explanation",
                    "value": {
                        "id": "test_explain_abcdef",
                        "explanations": [
                            {
                                "step": {"action": "normalize", "column": "name", "params": {"case": "lower"}},
                                "reason": "name appears to be a text column, so normalization is safe and deterministic.",
                                "confidence": 0.75,
                                "preview": {"column": "name", "before": ["Alice", "Bob"], "after": ["alice", "bob"]},
                            }
                        ],
                    },
                },
                "multi_steps": {
                    "summary": "Multiple-step explanation",
                    "value": {
                        "id": "test_explain_multi",
                        "explanations": [
                            {
                                "step": {"action": "impute", "column": "age", "params": {"strategy": "median"}},
                                "reason": "age has missing values; using median imputation.",
                                "confidence": 0.8,
                                "preview": {"column": "age", "before": [None, 25], "after": [30, 25]},
                            },
                            {
                                "step": {"action": "map", "column": "status", "params": {"mapping": {"A": "active"}}},
                                "reason": "status mapped from short codes to readable labels.",
                                "confidence": 0.85,
                                "preview": {"column": "status", "before": ["A"], "after": ["active"]},
                            }
                        ],
                    },
                },
            }
        }


class WriteParquetResponse(BaseModel):
    path: str

    class Config:
        schema_extra = {"example": {"path": "data/outputs/sample_abc123.parquet"}}


class ExplanationsLogSpec(BaseModel):
    source_path: str
    recipe_id: str
    explanations: list


class ConsentSpec(BaseModel):
    user_id: Optional[str] = None
    consents: dict
    user_agent: Optional[str] = None
    ip: Optional[str] = None


def _require_desktop_consent_storage():
    if _is_local_desktop_mode() and desktop_vault.is_desktop_enabled() and not desktop_vault.is_initialized():
        raise desktop_vault.DesktopVaultError("Desktop consent storage is unavailable")


def _consent_record_files(directory: Path):
    _require_desktop_consent_storage()
    if desktop_vault.is_initialized() and directory.is_symlink():
        raise desktop_vault.DesktopVaultError("Consent storage is redirected")
    if not directory.exists():
        return []
    if not desktop_vault.is_initialized():
        return list(directory.glob("*.json"))
    for path in directory.iterdir():
        if path.is_symlink() and (path.name.endswith(".json") or path.name.endswith(".json.fbenc")):
            raise desktop_vault.DesktopVaultError("Consent record is redirected")
    paths = _record_files(directory)
    for path in paths:
        if path.is_symlink() or desktop_vault.encrypted_path(path).is_symlink():
            raise desktop_vault.DesktopVaultError("Consent record is redirected")
        if path.exists() and desktop_vault.encrypted_path(path).exists():
            raise desktop_vault.DesktopVaultError("Conflicting consent record copies require review")
    return paths


def _read_consent_record(path: Path):
    _require_desktop_consent_storage()
    if desktop_vault.is_initialized() and (
        path.is_symlink() or desktop_vault.encrypted_path(path).is_symlink()
        or (path.exists() and desktop_vault.encrypted_path(path).exists())
    ):
        raise desktop_vault.DesktopVaultError("Consent record copies require review")
    record = json.loads(desktop_vault.read_text(path))
    if not isinstance(record, dict):
        raise ValueError("Invalid consent record")
    return record


def _consent_audit(action: str, payload: dict):
    """Append an audit entry for consent-related operations."""
    if _is_local_desktop_mode() and desktop_vault.is_desktop_enabled():
        _append_audit_event(Path("data") / "consents", action, payload or {})
        return
    try:
        CONSENT_DIR = Path("data") / "consents"
        CONSENT_DIR.mkdir(parents=True, exist_ok=True)
        audit_file = CONSENT_DIR / "audit.log"
        # redact any tokens from payload to avoid leaking secrets in logs
        def _redact(d):
            try:
                if not isinstance(d, dict):
                    return d
                out = {}
                for k, v in d.items():
                    lk = k.lower() if isinstance(k, str) else k
                    if lk in ("refresh_token", "access_token", "token"):
                        out[k] = "<redacted>"
                    else:
                        out[k] = v
                return out
            except Exception:
                return d

        entry = {"action": action, "payload": _redact(payload or {}), "ts": datetime.now(timezone.utc).isoformat().replace('+00:00','Z')}
        try:
            _append_audit_event(CONSENT_DIR, action, _redact(payload or {}))
        except Exception:
            # fallback to plain write
            try:
                with open(audit_file, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except Exception:
                pass
    except Exception:
        pass


# Celery initialization: if CELERY_BROKER_URL is not set, enable eager mode
CELERY_BROKER = os.getenv('CELERY_BROKER_URL')
if CELERY_BROKER:
    celery_app = Celery('fbroom_tasks', broker=CELERY_BROKER)
else:
    # run tasks eagerly (synchronous) when no broker configured — convenient for local dev/tests
    celery_app = Celery('fbroom_tasks', broker='memory://')
    celery_app.conf.task_always_eager = True



@app.get("/suggest-buckets", response_model=SuggestBucketsResponse)
def suggest_buckets(request: Request, path: str, col: str, strategy: str = "quantile", n_buckets: int = 5):
    """Suggest numeric buckets for a column.

    Query params:
    - `path`: source path (materialized CSV/parquet)
    - `col`: column name to analyze
    - `strategy`: one of `quantile`|`equal`|`kmeans`
    - `n_buckets`: number of buckets to propose

    Returns a JSON object with `buckets` list of `{min,max,label}` entries.

    Example cURL (quantile):

    ```bash
    curl -G 'http://127.0.0.1:3009/suggest-buckets' \
      --data-urlencode 'path=data/demo/customers.csv' \
      --data-urlencode 'col=age' \
      --data-urlencode 'strategy=quantile' \
      --data-urlencode 'n_buckets=4'
    ```

    Example response:
    ```json
    {"buckets": [{"min":1.0,"max":25.0,"label":"b1"}, {"min":26.0,"max":50.0,"label":"b2"}]}
    ```
    """
    try:
        _require_owned_file(path, _file_access_user(request))
        df = _read_table(path)
        buckets = _suggest_buckets(df, col, strategy=strategy, n_buckets=int(n_buckets))
        return {"buckets": buckets}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/write-parquet", response_model=WriteParquetResponse)
def write_parquet(spec: WriteParquetSpec, request: Request):
    """Write a materialized source to Parquet.

    Body JSON fields (`WriteParquetSpec`):
    - `path` (required): source path to read (CSV/parquet)
    - `out_path` (optional): destination path (relative to `data/outputs` if not absolute)
    - `compression` (optional): snappy|gzip|zstd|brotli
    - `atomic` (optional): whether to write atomically (default true)

    Example cURL:

    ```bash
    curl -X POST 'http://127.0.0.1:3009/write-parquet' \
      -H 'Content-Type: application/json' \
      -d '{"path":"data/demo/customers.csv","out_path":"customers.parquet","compression":"snappy"}'
    ```

    Example response:
    ```json
    {"path": "data/outputs/customers_abc123.parquet"}
    ```
    """
    try:
        user = _file_access_user(request)
        _require_owned_file(spec.path, user)
        if user and spec.out_path:
            raise HTTPException(status_code=400, detail="Custom output paths are not supported")
        df = _read_table(spec.path)
        if not spec.out_path:
            out = OUTPUTS_DIR / f"{Path(spec.path).stem}_{uuid4().hex[:8]}.parquet"
        else:
            out = Path(spec.out_path)
            if not out.is_absolute():
                out = OUTPUTS_DIR / out
        out.parent.mkdir(parents=True, exist_ok=True)
        staged = desktop_vault.stage_managed_output(out)
        res = _write_parquet(df, str(staged), compression=spec.compression, atomic=bool(spec.atomic))
        if not res:
            raise HTTPException(status_code=500, detail="Failed to write parquet file")
        desktop_vault.publish_staged_output(staged, out)
        _write_file_owner(out, user)
        _seal_desktop_artifact(out)
        return {"path": str(out)}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/recipe-from-text")
def recipe_from_text(spec: TextRecipeSpec, request: Request):
    try:
        user = _file_access_user(request)
        _require_owned_file(spec.source_path, user)
        spec.output_path = _desktop_default_output(spec.output_path)
        # Build a profile from the materialized source. If the ingestion
        # produced long-form rows (unit_kind/text), prefer a reconstructed
        # table profile so the parser sees the wide table columns rather than
        # the low-level extraction columns like `text`/`notes`.
        try:
            inspection = cleaner.inspect_source(spec.source_path, offset=0, limit=200)
            cols = inspection.get("columns") or []
            rows = inspection.get("rows") or []
            if cols and isinstance(cols, list) and len(cols) > 0 and not (set(cols) <= set(cleaner.META_KEYS) or set(cols) == {"text", "style_json", "notes"}):
                # build a lightweight profile from the reconstructed rows
                profile = {}
                for c in cols:
                    vals = [r.get(c) for r in rows if isinstance(r, dict)]
                    total = len(vals)
                    missing = sum(1 for v in vals if v is None or (isinstance(v, str) and v.strip() == ""))
                    unique = len(set([v for v in vals if v is not None and v != ""]))
                    dtype = "str"
                    profile[c] = {"dtype": dtype, "nulls": missing, "unique": unique}
            else:
                profile = cleaner.profile(spec.source_path)
        except Exception:
            profile = cleaner.profile(spec.source_path)
        # pass optional regression parameters to the parser only when features are provided
        reg_opts = None
        if spec.regression_features and isinstance(spec.regression_features, list) and len(spec.regression_features) > 0:
            reg_opts = {
                "model": spec.regression_model or None,
                "features": spec.regression_features,
                "group_by": spec.regression_group_by or None,
            }
        valid_columns = set(profile.keys())

        def _step_column_references(step):
            references = []

            def add(value):
                if isinstance(value, str):
                    if value and value not in references:
                        references.append(value)
                elif isinstance(value, (list, tuple)):
                    for item in value:
                        add(item)

            def add_condition(condition):
                if not isinstance(condition, dict):
                    return
                add(condition.get("column"))
                add_condition(condition.get("cond"))
                for child in condition.get("conds") or []:
                    add_condition(child)

            add(step.get("column"))
            params = step.get("params") or {}
            for key in ("source", "target", "sources", "group_by", "keys"):
                add(params.get(key))
            add_condition(params.get("condition"))
            for move in params.get("moves") or []:
                if isinstance(move, dict):
                    add(move.get("source"))
                    add(move.get("target"))
            return references

        # Template lines and catalog clauses map 1:1 to steps and bypass the legacy NL heuristics.
        template_steps = list(spec.suggested_steps or [])
        if not spec.suggested_steps:
            template_heads = "|".join(TEMPLATE_ACTIONS)
            for line in (spec.instruction or "").splitlines():
                if re.match(rf"^\s*(?:{template_heads})(?:\s+\w+=|\s*$)", line, flags=re.IGNORECASE):
                    st = parse_machine_template(line)
                    if st:
                        template_steps.append(st)
            if not template_steps:
                template_steps = parse_instruction(spec.instruction, list(profile.keys())) or []
        if template_steps:
            allowed_actions = {
                "normalize", "unicode_normalize", "regex_replace", "map", "cast", "impute",
                "replace", "numeric_transform", "deduplicate", "drop_column", "rename",
                "conditional", "bucketize", "remove_by_type", "move_by_type", "swap_by_types", "join", "drop_rows",
            }
            checked_steps = []
            for step in template_steps:
                if not isinstance(step, dict) or step.get("action") not in allowed_actions:
                    raise HTTPException(status_code=400, detail="Suggested recipe contains an unsupported action")
                for col in _step_column_references(step):
                    if col and col not in valid_columns:
                        raise HTTPException(status_code=400, detail=f"Suggested recipe references unknown column: {col}")
                checked_steps.append(step)
            # Clean text first, then drop flagged rows, then cast, scale/round, impute, dedupe, rename, and drop columns last.
            phase = {
                'normalize': 0, 'unicode_normalize': 0, 'regex_replace': 0, 'replace': 0, 'map': 0, 'move_by_type': 0, 'swap_by_types': 0,
                'drop_rows': 1, 'cast': 2, 'numeric_transform': 3, 'bucketize': 3, 'impute': 4, 'deduplicate': 5, 'rename': 6, 'drop_column': 7,
            }
            checked_steps.sort(key=lambda step: phase.get(step.get('action'), 2))
            recipe = Recipe(sources=[{"path": spec.source_path}], cleaning_steps=checked_steps, joins=[], outputs=[{"path": spec.output_path}])
        else:
            recipe = recipe_from_plain_english(spec.instruction, profile, spec.source_path, spec.output_path, regression_options=reg_opts)
        for step in recipe.cleaning_steps:
            step_data = step.model_dump() if hasattr(step, "model_dump") else step.dict()
            for col in _step_column_references(step_data):
                if col and col not in valid_columns:
                    raise HTTPException(status_code=400, detail=f"Recipe references unknown column: {col}")
        explanations = explain_recipe(recipe, profile)
        # ensure parser output does not include metadata-targeting steps
        try:
            recipe_dict = recipe.model_dump() if hasattr(recipe, "model_dump") else recipe.dict()
            def _is_meta_column(col):
                try:
                    if not col or not isinstance(col, str):
                        return False
                    if col in cleaner.META_KEYS:
                        return True
                    if col.startswith("_"):
                        return True
                    return False
                except Exception:
                    return False

            # Filter out any cleaning steps that target metadata or columns not present
            # in the source profile. Use the profile we built above (which may be
            # reconstructed from the long-form inspection) so generated steps that
            # reference reconstructed columns are preserved rather than being
            # dropped by comparing against the low-level extraction profile.
            src_profile = profile
            valid_columns = set(src_profile.keys())

            # attempt to allow steps that reference columns present in a reconstructed
            # wide table (from long-form extraction) even if the lightweight profile
            # built above did not include them.
            recon_columns = set()
            try:
                # try to reconstruct a wide table from the source and read its first row
                df_raw = _read_table(spec.source_path)
                recon_rows = cleaner._reconstruct_table_from_df(df_raw, offset=0, limit=1)
                if recon_rows and isinstance(recon_rows, list) and len(recon_rows) > 0:
                    recon_columns = set(recon_rows[0].keys())
            except Exception:
                recon_columns = set()

            def _is_valid_step(s):
                if not s or not isinstance(s, dict):
                    return False
                col = s.get("column")
                if _is_meta_column(col):
                    return False
                # allow steps without a column (e.g., joins) to pass
                if not col:
                    return True
                # valid if in the lightweight profile, or present in reconstructed preview
                return (col in valid_columns) or (col in recon_columns)

            recipe_dict["cleaning_steps"] = [s for s in recipe_dict.get("cleaning_steps", []) if _is_valid_step(s)]
        except Exception:
            recipe_dict = recipe.model_dump() if hasattr(recipe, "model_dump") else recipe.dict()

        # determine column candidates: prefer explicitly mentioned columns in the instruction
        try:
            tnorm = spec.instruction or ""
            mentioned_cols = []
            for c in (profile.keys() if isinstance(profile, dict) else []):
                try:
                    if re.search(rf"\b{re.escape(c)}\b", tnorm, flags=re.IGNORECASE):
                        mentioned_cols.append(c)
                except Exception:
                    continue
            if mentioned_cols:
                # present as [(col, score, reason), ...] to match infer_columns_from_text output
                column_candidates = [(c, 1.0, "explicitly mentioned in instruction") for c in mentioned_cols]
            else:
                column_candidates = infer_columns_from_text(spec.instruction, profile)
        except Exception:
            column_candidates = infer_columns_from_text(spec.instruction, profile)

        _require_recipe_sources_owned(recipe_dict, user)
        # cache the generated recipe so preview calls can fallback when UI omits steps
        try:
            if spec.source_path:
                # cache the generated recipe dict (store full dict)
                app.state.generated_recipes_cache[spec.source_path] = recipe_dict
                logger.debug('Cached generated recipe for %s', spec.source_path)
        except Exception as e:
            logger.debug('Failed to cache generated recipe: %s', e)

        try:
            recipe_json_str = json.dumps(recipe_dict, indent=2, ensure_ascii=False)
            logger.debug('Generated recipe returned: %s', recipe_json_str)
        except Exception:
            recipe_json_str = None
            logger.debug('Generated recipe returned (non-serializable)')

        # Attempt to generate a lightweight preview for the UI. Preview generation
        # may be expensive or fail if the recipe is invalid; capture and log any
        # exception so callers can surface an explanation for why no preview
        # was returned (helps debug why the frontend shows no before/after).
        preview = None
        preview_error = None
        try:
            # Reconstruct a Recipe model from the sanitized dict for preview
            try:
                recipe_obj = Recipe.model_validate(recipe_dict) if hasattr(Recipe, 'model_validate') else Recipe(**recipe_dict)
            except Exception:
                try:
                    recipe_obj = Recipe(**recipe_dict)
                except Exception as e:
                    recipe_obj = None
                    preview_error = f"recipe_validation_failed: {e}"
                    logger.exception('Failed to validate recipe for preview: %s', e)

            if recipe_obj is not None:
                try:
                    preview = cleaner.preview_recipe(recipe_obj, n=5)
                except Exception as e:
                    preview = None
                    preview_error = f"preview_generation_failed: {e}"
                    logger.exception('Failed to generate preview for recipe_from_text: %s', e)
            else:
                # If model validation failed, try a best-effort preview using the
                # sanitized dict and the provided source path as fallback.
                try:
                    preview = cleaner.preview_recipe(recipe_dict, n=5, source_path=spec.source_path)
                except Exception as e:
                    preview = None
                    if not preview_error:
                        preview_error = f"preview_generation_failed_dict: {e}"
                    logger.exception('Failed to generate preview from dict for recipe_from_text: %s', e)
        except Exception as e:
            preview = None
            preview_error = f"unexpected_preview_error: {e}"
            logger.exception('Unexpected error during preview attempt: %s', e)

        result = {
            "instruction": spec.instruction,
            "action": infer_action(spec.instruction),
            "column_candidates": column_candidates,
            "recipe": recipe_dict,
            "recipe_json_str": recipe_json_str,
            "explanations": [
                {
                    "step": exp.step.model_dump() if hasattr(exp.step, "model_dump") else exp.step.dict(),
                    "reason": exp.reason,
                    "confidence": exp.confidence,
                }
                for exp in explanations
            ],
            "preview": preview,
            "preview_error": preview_error,
            "server": {
                "pid": os.getpid(),
                "time": datetime.now(timezone.utc).isoformat(),
            },
        }

        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


class SaveRecipeSpec(BaseModel):
    name: str
    recipe: Recipe


def _recipe_path(rid: str) -> Path:
    recipe_root = RECIPES_DIR.resolve()
    path = (RECIPES_DIR / f"{rid}.json").resolve()
    if path.parent != recipe_root:
        raise HTTPException(status_code=404, detail="Recipe not found")
    return path


def _require_owned_recipe_source(source_path: str, user: dict):
    if not user or not user.get("id"):
        raise HTTPException(status_code=401, detail="Authentication required")
    if desktop_vault.is_initialized():
        _require_owned_file(source_path, user)
        return
    upload_root = UPLOAD_DIR.resolve()
    try:
        resolved = Path(source_path).resolve(strict=True)
        resolved.relative_to(upload_root)
    except (OSError, ValueError):
        raise HTTPException(status_code=404, detail="Recipe source not found")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="Recipe source not found")

    metadata_path = resolved.with_name(f"{resolved.name}.meta.json")
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise HTTPException(status_code=404, detail="Recipe source not found")
    owner = metadata.get("owner") or {}
    if str(owner.get("user_id") or "") != str(user["id"]):
        raise HTTPException(status_code=404, detail="Recipe source not found")


def _file_access_user(request: Request):
    verified = getattr(request.state, "desktop_verified_user", None) if request is not None else None
    if verified is not None:
        return verified
    if _is_local_desktop_mode() and os.environ.get("FALCONBROOM_DESKTOP_ACCOUNT_ISOLATION") == "1":
        raise HTTPException(status_code=401, detail="Verified desktop account required")
    if _is_local_desktop_mode() and os.environ.get("ENV", "").strip().lower() != "production":
        return None
    user = _require_auth(request)
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=401, detail="Authenticated user has no identifier")
    return user


def _require_owned_file(path: str, user: Optional[dict], roots=None):
    if user is None:
        return Path(path)
    roots = roots or (UPLOAD_DIR,)
    try:
        resolved = Path(path).resolve()
        stored_path = desktop_vault.encrypted_path(resolved) if desktop_vault.is_initialized() else resolved
        if not desktop_vault.exists(resolved) or stored_path.is_symlink() or not any(
            resolved.is_relative_to(root.resolve()) for root in roots
        ):
            raise ValueError("Invalid file path")
        metadata_path = resolved.with_name(f"{resolved.name}.meta.json")
        if metadata_path.is_symlink() or desktop_vault.encrypted_path(metadata_path).is_symlink():
            raise ValueError("Invalid metadata path")
        metadata = json.loads(desktop_vault.read_text(metadata_path))
        if not isinstance(metadata, dict) or not isinstance(metadata.get("owner"), dict):
            raise ValueError("Invalid metadata")
        if str(metadata["owner"].get("user_id") or "") != str(user["id"]):
            raise ValueError("Not owned")
    except (OSError, ValueError, TypeError):
        raise HTTPException(status_code=404, detail="File not found")
    return resolved


def _write_file_owner(path: Path, user: Optional[dict]):
    if user is None:
        return
    metadata_path = path.with_name(f"{path.name}.meta.json")
    metadata = {}
    if desktop_vault.is_initialized():
        if desktop_vault.exists(metadata_path):
            metadata = json.loads(desktop_vault.read_text(metadata_path))
    elif metadata_path.exists():
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["owner"] = {"user_id": str(user["id"])}
    serialized = json.dumps(metadata, indent=2, ensure_ascii=False).encode("utf-8")
    if desktop_vault.is_initialized():
        desktop_vault.write_encrypted_bytes(metadata_path, serialized)
    else:
        metadata_path.write_bytes(serialized)


def _desktop_join_artifact_owner(request: Request, paths: tuple[str, str], user: Optional[dict]):
    if (
        user is not None
        or not desktop_vault.is_initialized()
        or os.environ.get("FALCONBROOM_TEST_ACCOUNT_DELETION") != "1"
    ):
        return user
    try:
        candidate = _require_auth(request)
    except HTTPException as error:
        if error.status_code != 401:
            raise
        return None
    if not isinstance(candidate.get("id"), str) or not candidate["id"]:
        return None
    for path in paths:
        try:
            _require_owned_file(path, candidate)
        except HTTPException as error:
            if error.status_code != 404:
                raise
            logger.info("Desktop join output ownership requires review")
            return None
    return candidate


def _seal_desktop_artifact(path: Path) -> Path:
    path = Path(path)
    if (
        desktop_vault.is_initialized()
        and path.is_file()
        and any(path.resolve().is_relative_to(root.resolve()) for root in (UPLOAD_DIR, OUTPUTS_DIR))
    ):
        desktop_vault.seal_file(path)
    return path


def _save_export_workbook(workbook, path: Path) -> None:
    if not desktop_vault.is_initialized():
        workbook.save(path)
        return
    from openpyxl.drawing.spreadsheet_drawing import SpreadsheetDrawing
    from openpyxl.worksheet._writer import WorksheetWriter
    from openpyxl.writer.excel import ExcelWriter
    import zipfile

    # openpyxl's default worksheet writer uses the system temporary directory.
    class DesktopExcelWriter(ExcelWriter):
        def write_worksheet(self, ws):
            ws._drawing = SpreadsheetDrawing()
            ws._drawing.charts = ws._charts
            ws._drawing.images = ws._images
            xml_path = desktop_vault.current_workspace() / f"{uuid4().hex}.xml"
            writer = WorksheetWriter(ws, out=str(xml_path))
            try:
                writer.write()
                ws._rels = writer._rels
                self._archive.write(writer.out, ws.path[1:])
                self.manifest.append(ws)
            finally:
                writer.close()
                xml_path.unlink(missing_ok=True)

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        DesktopExcelWriter(workbook, archive).save()


def _write_snapshot_owner(result, user: Optional[dict]):
    if not user or not isinstance(result, dict):
        return
    snapshot = result.get("snapshot")
    if not isinstance(snapshot, dict) or not snapshot.get("path"):
        return
    path = Path(snapshot["path"]).resolve()
    if not path.is_relative_to(snapshot_directory(HISTORY_DIR).resolve()):
        raise HTTPException(status_code=500, detail="Invalid snapshot path")
    if not desktop_vault.exists(path):
        raise HTTPException(status_code=500, detail="Snapshot not found")
    _write_file_owner(path, user)


def _record_is_owned(record: dict, user: Optional[dict]) -> bool:
    if user is None:
        return True
    owner = record.get("owner") if isinstance(record, dict) else None
    return isinstance(owner, dict) and str(owner.get("user_id") or "") == str(user["id"])


def _owned_record(root: Path, record_id: str, user: Optional[dict]):
    path = (root / f"{record_id}.json").resolve()
    if path.parent != root.resolve() or not desktop_vault.exists(path):
        raise HTTPException(status_code=404, detail="Record not found")
    try:
        record = read_inspection(path) if root == INSPECTIONS_DIR else _read_record(path)
    except (OSError, json.JSONDecodeError):
        raise HTTPException(status_code=404, detail="Record not found")
    if not isinstance(record, dict) or not _record_is_owned(record, user):
        raise HTTPException(status_code=404, detail="Record not found")
    return path, record


def _require_recipe_sources_owned(recipe, user: Optional[dict]):
    if not user:
        return
    sources = recipe.get("sources") if isinstance(recipe, dict) else getattr(recipe, "sources", None)
    for source in sources or []:
        source_path = source.get("path") if isinstance(source, dict) else getattr(source, "path", None)
        if not source_path:
            raise HTTPException(status_code=400, detail="Recipe source path is required")
        _require_owned_recipe_source(str(source_path), user)
    steps = recipe.get("cleaning_steps") if isinstance(recipe, dict) else getattr(recipe, "cleaning_steps", None)
    for step in steps or []:
        params = step.get("params") if isinstance(step, dict) else getattr(step, "params", None)
        action = step.get("action") if isinstance(step, dict) else getattr(step, "action", None)
        if not isinstance(params, dict):
            continue
        if current_account() is not None and action in ("external_lookup", "lookup_join") and params.get("mode") == "sqlite":
            if not isinstance(params.get("db"), str) or not params["db"]:
                raise HTTPException(status_code=400, detail="A managed SQLite database is required")
            _require_owned_file(params["db"], user, (UPLOAD_DIR, OUTPUTS_DIR))
        for key in ("right", "right_path"):
            if params.get(key):
                _require_owned_file(str(params[key]), user)
        for rule in params.get("rules") or []:
            if isinstance(rule, dict) and rule.get("map_path"):
                _require_owned_file(str(rule["map_path"]), user)


def _recipe_auth_user(request: Request):
    return _file_access_user(request)


def _load_recipe_for_request(rid: str, request: Request):
    user = _recipe_auth_user(request)
    path = _recipe_path(rid)
    if not desktop_vault.exists(path):
        raise HTTPException(status_code=404, detail="Recipe not found")
    try:
        data = _read_record(path)
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=500, detail="Could not read recipe") from exc

    if data.get("type") in {"reusable_workflow", "reusable_workflow_schedule", "reusable_workflow_test_case", "reusable_workflow_automatic_schedule"}:
        raise HTTPException(status_code=404, detail="Recipe not found")
    if user:
        owner = data.get("owner") or {}
        if str(owner.get("user_id") or "") != str(user.get("id") or ""):
            raise HTTPException(status_code=404, detail="Recipe not found")
    return path, data, user


class ReusableWorkflowSpec(BaseModel):
    name: str
    source_path: str
    steps: list[dict]
    base_workflow_id: Optional[str] = None
    sheet_name: Optional[str] = None


class ReusableWorkflowJoinSpec(BaseModel):
    source_path: str
    left_key: str
    right_key: str
    join_type: str
    sheet_name: Optional[str] = None


class ReusableWorkflowJoinTemplateStageSpec(ReusableWorkflowJoinSpec):
    input_workflow_id: Optional[str] = None


class ReusableWorkflowJoinChainSpec(ReusableWorkflowJoinTemplateStageSpec):
    additional_joins: list[ReusableWorkflowJoinTemplateStageSpec] = Field(default_factory=list)


class ReusableWorkflowStructuralVersionSpec(BaseModel):
    step: dict


class ReusableWorkflowSheetVersionSpec(BaseModel):
    source_path: str
    sheet_name: str
    step: dict


class ReusableWorkflowQualitySpec(BaseModel):
    rules: list[dict]
    sheet_rules: Optional[list[dict]] = None
    source_path: Optional[str] = None
    main_sheet_name: Optional[str] = None


class ReusableWorkflowFinancialMatchSpec(BaseModel):
    stage: StrictInt
    rule: Optional[dict] = None


class ReusableWorkflowCompareSpec(BaseModel):
    run_id: str
    other_run_id: str


class ReusableWorkflowCompareValuesSpec(ReusableWorkflowCompareSpec):
    key_column: str
    columns: list[str]
    include_values: bool = False
    output_name: Optional[str] = None


class ReusableWorkflowTransformSpec(BaseModel):
    step: dict
    stage: str = "main"


class ReusableWorkflowGraphSpec(BaseModel):
    graph: dict


class ReusableWorkflowReviewSpec(BaseModel):
    source_path: str
    column_mapping: dict[str, str] = Field(default_factory=dict)
    join: Optional[ReusableWorkflowJoinSpec] = None
    sheet_name: Optional[str] = None
    additional_joins: list[ReusableWorkflowJoinSpec] = Field(default_factory=list)


class ReusableWorkflowProfileSpec(ReusableWorkflowReviewSpec):
    baseline_source_path: str
    baseline_sheet_name: Optional[str] = None
    key_column: Optional[str] = None


class ReusableWorkflowTestFileSpec(BaseModel):
    format: str
    content: str
    sheet_name: Optional[str] = None


class ReusableWorkflowTestCaseSpec(BaseModel):
    name: str
    input_file: ReusableWorkflowTestFileSpec
    join_inputs: list[ReusableWorkflowTestFileSpec] = Field(default_factory=list)
    expected_file: Optional[ReusableWorkflowTestFileSpec] = None
    expected_outputs: dict[str, ReusableWorkflowTestFileSpec] = Field(default_factory=dict)
    column_mapping: dict[str, str] = Field(default_factory=dict)
    expected_blocked: bool = False
    confirm_synthetic: bool = False


class ReusableWorkflowRunSpec(BaseModel):
    review_token: str
    confirm: bool
    accept_quality_failures: bool = False


class ReusableWorkflowApprovalSpec(BaseModel):
    confirm: bool


class ReusableWorkflowArchiveSpec(BaseModel):
    archive: bool
    confirm: bool


class ReusableWorkflowScheduleSpec(BaseModel):
    workflow_id: str
    input_kind: str
    input_path: str
    first_due: datetime
    interval_days: int


class ReusableWorkflowAutomaticInputSpec(BaseModel):
    kind: str
    path: str
    sheet_name: Optional[str] = None
    sample_path: Optional[str] = None
    folder_identity: Optional[dict[str, str]] = None
    table_name: Optional[str] = None
    helper_device_id: Optional[str] = None
    helper_folder_id: Optional[str] = None
    helper_file_id: Optional[str] = None
    helper_database_id: Optional[str] = None


class ReusableWorkflowAutomaticScheduleSpec(BaseModel):
    workflow_id: str
    inputs: list[ReusableWorkflowAutomaticInputSpec]
    column_mapping: dict[str, str] = Field(default_factory=dict)
    first_due: datetime
    interval_days: int
    calendar: Optional[dict] = None
    output_folder: Optional[str] = None
    output_folder_identity: Optional[dict[str, str]] = None
    delivery_format: str = "plaintext"
    remember_passphrase: bool = False
    passphrase: Optional[SecretStr] = None
    allow_extra_columns: bool = False
    large_csv_inputs: bool = False
    warn_unmatched_joins: bool = False
    freshness_hours: Optional[StrictInt] = None
    incremental_key: Optional[str] = None
    delivery_outputs: list[str] = Field(default_factory=list)
    helper_delivery_device_id: Optional[str] = None
    helper_delivery_folder_id: Optional[str] = None
    confirm: bool = False


class AutomaticSchedulePassphraseSpec(BaseModel):
    passphrase: Optional[SecretStr] = None
    confirm: bool = False


class AutomaticScheduleSchemaReviewSpec(BaseModel):
    review_token: Optional[str] = None
    column_mapping: dict[str, str] = Field(default_factory=dict)
    allow_extra_columns: bool = False
    confirm: bool = False


class AutomaticWorkflowConnectionSpec(BaseModel):
    upstream_schedule_id: str
    downstream_schedule_id: str
    output_name: Optional[str] = None
    confirm: bool = False


class AutomaticScheduleFolderSpec(BaseModel):
    output_folder: str
    output_folder_identity: Optional[dict[str, str]] = None
    confirm: bool = False


class ReusableWorkflowLocalDeliverySpec(BaseModel):
    output_folder: str
    output_folder_identity: dict[str, str]
    confirm: bool = False


class ReusableWorkflowCleanupSpec(BaseModel):
    cleanup_id: str
    file_identity: Optional[dict[str, str]] = None
    folder_identity: Optional[dict[str, str]] = None
    confirm: bool = False


class AutomaticScheduleTickSpec(BaseModel):
    passphrases: dict[str, str] = Field(default_factory=dict)


class LocalFolderHelperPairSpec(BaseModel):
    device_name: str


class LocalHelperDeletionAckSpec(BaseModel):
    request_id: str


class LocalFolderHelperFoldersSpec(BaseModel):
    folders: list[dict[str, str]]


class LocalFolderHelperFilesSpec(BaseModel):
    files: list[dict[str, str]]


class LocalFolderHelperSQLiteDatabasesSpec(BaseModel):
    databases: list[dict[str, str]]


class LocalFolderHelperDeliveryFoldersSpec(BaseModel):
    folders: list[dict[str, str]]


class LocalFolderHelperSnapshotSpec(BaseModel):
    key: str
    fingerprint: str
    input_paths: dict[str, str]
    input_names: list[str]


class AutomaticScheduleCalendarSpec(BaseModel):
    calendar: dict


class AutomaticScheduleSQLiteSpec(BaseModel):
    path: str


class AutomaticScheduleRetentionSpec(BaseModel):
    schedule_id: str
    mode: str
    value: int


class AutomaticScheduleRetentionRemoveSpec(AutomaticScheduleRetentionSpec):
    kind: str
    identifier: str
    confirm: bool = False


class AutomaticLedgerPreviewSpec(BaseModel):
    scope: str
    key: str
    run_id: Optional[str] = None
    remove_file: Optional[str] = None


class AutomaticLedgerCommitSpec(BaseModel):
    token: str
    confirm: bool = False


_WORKFLOW_CHAIN_MAX_BYTES = 400 * 1024 * 1024
_WORKFLOW_CHAIN_MAX_CELLS = 10_000_000
_WORKFLOW_CHAIN_STAGE_OVERHEAD = 4096


class _WorkflowChainBudget:
    def __init__(self):
        self.bytes = 0
        self.cells = 0

    def add(self, table, byte_count, *, input_stage=False):
        self.bytes += byte_count + (_WORKFLOW_CHAIN_STAGE_OVERHEAD if input_stage else 0)
        self.cells += len(table.columns) * len(table.rows)
        if self.bytes > _WORKFLOW_CHAIN_MAX_BYTES or self.cells > _WORKFLOW_CHAIN_MAX_CELLS:
            raise HTTPException(status_code=400, detail="This join chain exceeds the total processing limit")


def _reusable_workflow_user(request: Request):
    user = _file_access_user(request)
    if desktop_vault.is_cloud_enabled() and not _is_local_desktop_mode():
        if not user:
            raise HTTPException(status_code=401, detail="Authenticated account required")
        if request.headers.get("X-FalconBroom-Expected-Account", "") != str(user["id"]):
            raise HTTPException(status_code=409, detail="Account changed; reload workflow data")
        return user
    if not remote_services.desktop_mode() or not desktop_vault.is_initialized() or current_account() is None or not user:
        raise HTTPException(status_code=403, detail="A verified local desktop account is required")
    return user


def _reusable_workflow_record(workflow_id: str, user: dict):
    if not re.fullmatch(r"workflow_[0-9a-f]{32}", workflow_id):
        raise HTTPException(status_code=404, detail="Workflow not found")
    _, record = _owned_record(RECIPES_DIR, workflow_id, user)
    if record.get("type") != "reusable_workflow":
        raise HTTPException(status_code=404, detail="Workflow not found")
    return record


def _check_large_schedule_resources(input_size=0):
    return workflow_large_inputs.check_resources([UPLOAD_DIR, OUTPUTS_DIR], input_size)


def _reusable_workflow_input(source_path: str, user: dict, sheet_name: Optional[str] = None, *, sheets_only: bool = False, roots=None, allow_large_csv: bool = False):
    source = _require_owned_file(source_path, user, roots=roots)
    if source.suffix.lower() not in {".csv", ".tsv", ".xlsx", ".json", ".parquet"}:
        raise HTTPException(status_code=400, detail="Choose a supported CSV, TSV, XLSX, JSON or Parquet file")
    encrypted = desktop_vault.encrypted_path(source)
    if source.exists() or not encrypted.is_file() or encrypted.is_symlink():
        raise HTTPException(status_code=409, detail="The input is not protected by the desktop vault")
    large_csv = allow_large_csv and source.suffix.lower() in {".csv", ".tsv"}
    if not large_csv and encrypted.stat().st_size > 20 * 1024 * 1024 + 1024 * 1024:
        raise HTTPException(status_code=413, detail="The input file exceeds the supported size")
    try:
        limits = None
        if large_csv:
            limits = workflow_large_inputs.check_resources([UPLOAD_DIR, OUTPUTS_DIR], encrypted.stat().st_size)
        raw = desktop_vault.read_bytes(source)
        if source.suffix.lower() == ".xlsx":
            table = strict_workbook.list_sheets(raw) if sheets_only else strict_workbook.read_xlsx(raw, sheet_name)
        else:
            if sheet_name or sheets_only:
                raise HTTPException(status_code=400, detail="Worksheet selection requires an XLSX file")
            if source.suffix.lower() == ".json":
                table = strict_workflow.read_json_records(raw)
            elif source.suffix.lower() == ".parquet":
                table = strict_workflow.read_parquet(raw)
            else:
                delimiter = "\t" if source.suffix.lower() == ".tsv" else ","
                table = (workflow_large_inputs.inspect(
                    raw, delimiter, max_output_bytes=limits.max_output_bytes,
                    worker_memory_bytes=limits.worker_memory_bytes,
                    resource_paths=[UPLOAD_DIR, OUTPUTS_DIR],
                ) if large_csv
                         else strict_workflow.read_csv(raw, delimiter=delimiter))
        return raw, table
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not read protected workflow input")
        raise HTTPException(status_code=500, detail="Could not read protected input") from error


@app.post("/desktop/reusable-workflows/{workflow_id}/upload-input")
async def upload_reusable_workflow_input(workflow_id: str, request: Request):
    from urllib.parse import unquote

    user = _reusable_workflow_user(request)
    _reusable_workflow_record(workflow_id, user)
    encoded_name = request.headers.get("X-FalconBroom-Filename", "")
    if not encoded_name or len(encoded_name) > 2048:
        raise HTTPException(status_code=400, detail="Invalid upload filename")
    try:
        filename = unquote(encoded_name, encoding="utf-8", errors="strict")
    except UnicodeError as error:
        raise HTTPException(status_code=400, detail="Invalid upload filename") from error
    if not filename or len(filename) > 255 or any(char in filename for char in "\x00/\\"):
        raise HTTPException(status_code=400, detail="Invalid upload filename")
    suffix = Path(filename).suffix.lower()
    if suffix not in {".json", ".parquet"}:
        raise HTTPException(status_code=400, detail="Choose a JSON or Parquet file")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 20 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="The input file exceeds the supported size")
        data.extend(chunk)
    if not data:
        raise HTTPException(status_code=400, detail="The input file is empty")
    try:
        raw = bytes(data)
        if suffix == ".json":
            strict_workflow.read_json_records(raw)
        else:
            strict_workflow.read_parquet(raw)
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    path = UPLOAD_DIR / f"workflowinput_{uuid4().hex}{suffix}"
    try:
        desktop_vault.write_encrypted_bytes(path, raw)
        _write_file_owner(path, user)
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not protect workflow input")
        try:
            desktop_vault.delete(path)
            desktop_vault.delete(path.with_name(path.name + ".meta.json"))
        except (OSError, desktop_vault.DesktopVaultError):
            logger.exception("Could not remove incomplete workflow input")
        raise HTTPException(status_code=500, detail="Could not protect workflow input") from error
    return {"source_path": str(path.resolve())}


def _reusable_workflow_preview(record: dict, table, column_mapping: dict[str, str]):
    expected = record["expected_columns"]
    if set(column_mapping) - set(expected):
        raise HTTPException(status_code=400, detail="Column mapping contains an unknown workflow column")
    mapping = {column: column_mapping.get(column, column) for column in expected}
    missing = [column for column, actual in mapping.items() if actual not in table.columns]
    if missing:
        raise HTTPException(status_code=400, detail=f"Map the required columns: {', '.join(missing)}")
    if len(set(mapping.values())) != len(mapping):
        raise HTTPException(status_code=400, detail="Each workflow column must use a different input column")
    reverse = {actual: column for column, actual in mapping.items()}
    mapped_columns = [reverse.get(column, column) for column in table.columns]
    if len(set(mapped_columns)) != len(mapped_columns):
        raise HTTPException(status_code=400, detail="Column mapping would create duplicate output names")
    if isinstance(table, workflow_large_inputs.WorkerTable):
        try:
            return workflow_large_inputs.transform(table, expected, column_mapping, record["steps"])
        except strict_workflow.WorkflowValidationError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
    mapped = strict_workflow.WorkflowTable(columns=mapped_columns, rows=table.rows, row_ids=table.row_ids,
                                           column_ids=table.column_ids, structural_edits=table.structural_edits)
    try:
        return strict_workflow.apply_steps(mapped, record["steps"])
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _apply_workbook_sheets(raw, table, output, sheet_name, sheet_steps):
    if len(sheet_steps) > 10:
        raise strict_workflow.WorkflowValidationError("At most 10 additional worksheets are supported.")
    content = strict_workbook.write_xlsx(raw, table, output, sheet_name)
    names = set()
    before = {}
    results = []
    for item in sheet_steps:
        name = item["sheet_name"]
        if name == sheet_name or name in names:
            raise strict_workflow.WorkflowValidationError("Each selected worksheet must be different.")
        names.add(name)
        original = strict_workbook.read_xlsx(content, name)
        before[name] = original
        strict_workbook.validate_xlsx_steps(item["steps"], content)
        changed, step_results = _reusable_workflow_preview(item, original, {})
        content = strict_workbook.write_xlsx(content, original, changed, name)
        results.extend({**result, "sheet_name": name} for result in step_results)
    previews = []
    for name in before:
        final = strict_workbook.read_xlsx(content, name)
        previews.append({"sheet_name": name, "input_columns": before[name].columns,
                         "output_columns": final.columns, "before": _reusable_workflow_preview_rows(before[name].rows[:5]),
                         "after": _reusable_workflow_preview_rows(final.rows[:5])})
    return content, results, previews


def _reusable_workflow_join(output, right_table, join, index=0):
    try:
        prefix = "right." if index == 0 else f"right{index + 1}."
        return strict_workflow.join_tables(output, right_table, join["left_key"], join["right_key"], join["join_type"], right_prefix=prefix)
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _workflow_final_columns(steps, expected_columns, templates, post_steps=None):
    try:
        left = strict_workflow.WorkflowTable(strict_workflow.output_columns(steps, expected_columns), [])
        for index, template in enumerate(templates):
            left = _reusable_workflow_join(left, strict_workflow.WorkflowTable(template.get("output_columns", template["expected_columns"]), []), template, index)[0]
        if post_steps:
            if not templates:
                raise strict_workflow.WorkflowValidationError("Steps after joins need a saved join.")
            left = strict_workflow.WorkflowTable(strict_workflow.output_columns(post_steps, left.columns), [])
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return left.columns


def _validate_workflow_financial_matches(record):
    matches = record.get("financial_matches") or []
    templates = _workflow_templates(record)
    if not isinstance(matches, list) or len(matches) > len(templates):
        raise HTTPException(status_code=400, detail="Choose at most one financial check per saved join.")
    by_stage = {}
    for item in matches:
        if (not isinstance(item, dict) or set(item) != {"stage", "rule"}
                or isinstance(item["stage"], bool) or not isinstance(item["stage"], int)
                or not 1 <= item["stage"] <= len(templates) or item["stage"] in by_stage):
            raise HTTPException(status_code=400, detail="Choose a distinct saved join for each financial check.")
        by_stage[item["stage"]] = item["rule"]
    try:
        left = strict_workflow.WorkflowTable(strict_workflow.output_columns(record["steps"], record["expected_columns"]), [])
        normalized = []
        for index, template in enumerate(templates):
            right = strict_workflow.WorkflowTable(template.get("output_columns", template["expected_columns"]), [])
            if index + 1 in by_stage:
                rule = workflow_financial_matching.validate(by_stage[index + 1], left.columns, right.columns)
                normalized.append({"stage": index + 1, "rule": rule})
            left = _reusable_workflow_join(left, right, template, index)[0]
        return normalized
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _financial_match_findings(record, index, left, right, template):
    match = next((item for item in record.get("financial_matches", []) if item["stage"] == index + 1), None)
    if not match:
        return []
    try:
        return [{**finding, "input_index": index + 2} for finding in workflow_financial_matching.evaluate(
            match["rule"], left, right, template["left_key"], template["right_key"],
        )]
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _next_workflow_version(base, user):
    version = base["version"] + 1
    for path in _record_files(RECIPES_DIR, "workflow_*.json"):
        try:
            previous = _read_record(path)
        except (OSError, ValueError, desktop_vault.DesktopVaultError) as error:
            logger.exception("Could not read protected workflow version")
            raise HTTPException(status_code=500, detail="Could not read workflow library") from error
        if previous.get("type") == "reusable_workflow" and _record_is_owned(previous, user) and previous.get("family_id") == base["family_id"]:
            version = max(version, previous["version"] + 1, previous.get("version_high_water", 0) + 1)
    return version


def _workflow_templates(record):
    template = record.get("join_template")
    return [template, *(record.get("additional_join_templates") or [])] if template else []


def _workflow_graph_columns(record):
    try:
        if any(step.get("action") == "pivot" for step in record["steps"] + (record.get("post_steps") or [])):
            raise strict_workflow.WorkflowValidationError("Branching cannot follow a pivot with data-dependent columns.")
        main = strict_workflow.WorkflowTable(strict_workflow.output_columns(record["steps"], record["expected_columns"]), [])
        anchors = {"main": main.columns}
        for index, template in enumerate(_workflow_templates(record), start=1):
            right = strict_workflow.WorkflowTable(template.get("output_columns", template["expected_columns"]), [])
            anchors[f"input{index + 1}"] = right.columns
            main, _ = strict_workflow.join_tables(main, right, template["left_key"], template["right_key"],
                                                   template["join_type"], right_prefix="right." if index == 1 else f"right{index}.")
            anchors[f"join{index}"] = main.columns
        if record.get("post_steps"):
            main = strict_workflow.WorkflowTable(strict_workflow.output_columns(record["post_steps"], main.columns), [])
        anchors["result"] = main.columns
        return anchors
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _checked_workflow_graph(record):
    try:
        graph = workflow_graph.validate(record["branch_graph"], _workflow_graph_columns(record))
        total_rules = (len(record.get("quality_rules") or [])
                       + sum(len(item["rules"]) for item in record.get("sheet_quality_rules") or [])
                       + sum(len(item["rules"]) for item in graph["outputs"]))
        if total_rules > workflow_quality.MAX_RULES:
            raise strict_workflow.WorkflowValidationError(f"Choose at most {workflow_quality.MAX_RULES} quality rules in total.")
        return graph
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _carry_quality_rules(base, steps, expected_columns, templates, post_steps=None):
    rules = base.get("quality_rules")
    if not rules:
        return None
    try:
        return workflow_quality.validate_rules(rules, _workflow_final_columns(steps, expected_columns, templates, post_steps))
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=f"The saved data-quality rules are incompatible with these changes: {error}") from error


def _quality_findings(record, output, workbook_content=None, main_sheet_name=None):
    try:
        rules = record.get("quality_rules") or []
        main_formulas = (strict_workbook.quality_formula_values(workbook_content, main_sheet_name)
                         if workbook_content is not None and any("formula_policy" in rule for rule in rules) else None)
        findings = workflow_quality.evaluate_rules(rules, output, main_formulas)
        sheet_rules = record.get("sheet_quality_rules") or []
        if sheet_rules and workbook_content is None:
            raise strict_workflow.WorkflowValidationError("Worksheet quality rules require an XLSX input.")
        if sheet_rules and main_sheet_name is None:
            main_sheet_name = strict_workbook.list_sheets(workbook_content)[0]
        for item in sheet_rules:
            if item["sheet_name"] == main_sheet_name:
                raise strict_workflow.WorkflowValidationError("An additional-sheet rule cannot target the selected main sheet.")
            sheet = strict_workbook.read_xlsx(workbook_content, item["sheet_name"])
            formula_values = (strict_workbook.quality_formula_values(workbook_content, item["sheet_name"])
                              if any("formula_policy" in rule for rule in item["rules"]) else None)
            findings.extend({**finding, "sheet_name": item["sheet_name"]}
                            for finding in workflow_quality.evaluate_rules(item["rules"], sheet, formula_values))
        return findings
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _previous_family_run(record, user, exclude_run_id=None):
    latest = None
    for path in _record_files(HISTORY_DIR, "workflowrun_*.json"):
        try:
            run = _read_record(path)
        except (OSError, ValueError, desktop_vault.DesktopVaultError) as error:
            logger.exception("Could not read protected workflow history")
            raise HTTPException(status_code=500, detail="Could not read workflow history") from error
        if (run.get("type") == "reusable_workflow_run" and run.get("status") == "completed"
                and _record_is_owned(run, user) and run.get("id") != exclude_run_id
                and run.get("workflow_family_id") == record.get("family_id")
                and (latest is None or run.get("finished_at", "") > latest.get("finished_at", ""))):
            latest = run
    return latest


def _compare_named_outputs(previous_run, manifest):
    previous = {item["name"]: item for item in previous_run.get("output_manifest") or []}
    current = {item["name"]: item for item in manifest or []}
    if not previous or not current:
        return None
    return {
        "previous_run_id": previous_run["id"],
        "previous_finished_at": previous_run.get("finished_at"),
        "added": [name for name in current if name not in previous],
        "removed": [name for name in previous if name not in current],
        "outputs": [{
            "name": name, "previous_rows": previous[name]["rows"], "current_rows": item["rows"],
            "columns_added": [column for column in item["columns"] if column not in previous[name]["columns"]],
            "columns_removed": [column for column in previous[name]["columns"] if column not in item["columns"]],
        } for name, item in current.items() if name in previous],
    }


def _reusable_workflow_preview_rows(rows, formula_values=None):
    formula_values = formula_values or {}
    return [
        [
            (f"Formula: {cell.expression} (calculated: {formula_values[(row_index, column_index)]})"
             if (row_index, column_index) in formula_values else f"Formula: {cell.expression}")
            if isinstance(cell, strict_workflow.WorkflowFormula) else cell
            for column_index, cell in enumerate(row, start=1)
        ]
        for row_index, row in enumerate(rows, start=2)
    ]


def _reusable_workflow_key():
    if desktop_vault.is_cloud_enabled():
        return desktop_vault.derive_key("reusable workflow review tokens")
    secret = os.environ.get("FALCONBROOM_DESKTOP_SECRET", "")
    if not secret:
        raise HTTPException(status_code=503, detail="Desktop session is unavailable")
    return hashlib.sha256(("FalconBroom workflow review v1:" + secret).encode("utf-8")).digest()


def _reusable_schedule_record(schedule_id: str, user: dict):
    if not re.fullmatch(r"workflowschedule_[0-9a-f]{32}", schedule_id):
        raise HTTPException(status_code=404, detail="Reminder not found")
    path, record = _owned_record(RECIPES_DIR, schedule_id, user)
    if record.get("type") != "reusable_workflow_schedule":
        raise HTTPException(status_code=404, detail="Reminder not found")
    return path, record


@app.get("/desktop/reusable-workflows/schedules")
def list_reusable_workflow_schedules(request: Request):
    user = _reusable_workflow_user(request)
    records = []
    for path in _record_files(RECIPES_DIR, "workflowschedule_*.json"):
        try:
            record = _read_record(path)
        except (OSError, ValueError, desktop_vault.DesktopVaultError) as error:
            logger.exception("Could not read protected workflow reminder")
            raise HTTPException(status_code=500, detail="Could not read workflow reminders") from error
        if record.get("type") == "reusable_workflow_schedule" and _record_is_owned(record, user):
            records.append(record)
    return {"schedules": sorted(records, key=lambda item: item["next_due"])}


@app.post("/desktop/reusable-workflows/schedules")
def create_reusable_workflow_schedule(spec: ReusableWorkflowScheduleSpec, request: Request):
    user = _reusable_workflow_user(request)
    workflow = _reusable_workflow_record(spec.workflow_id, user)
    if workflow.get("status") != "approved":
        raise HTTPException(status_code=400, detail="Choose an approved workflow version")
    if spec.interval_days not in {1, 7, 30}:
        raise HTTPException(status_code=400, detail="Choose a supported reminder interval")
    if spec.first_due.tzinfo is None or spec.first_due.utcoffset() is None:
        raise HTTPException(status_code=400, detail="Reminder time must include a time zone")
    due = spec.first_due.astimezone(timezone.utc)
    if due <= datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="Choose a future reminder time")
    if spec.input_kind == "vault":
        _reusable_workflow_input(spec.input_path, user, sheets_only=Path(spec.input_path).suffix.lower() == ".xlsx")
    elif spec.input_kind == "folder":
        if not spec.input_path.strip() or len(spec.input_path) > 1024 or "\x00" in spec.input_path:
            raise HTTPException(status_code=400, detail="Choose a folder for this reminder")
    else:
        raise HTTPException(status_code=400, detail="Choose a supported input type")
    schedule_id = f"workflowschedule_{uuid4().hex}"
    record = {
        "id": schedule_id, "type": "reusable_workflow_schedule",
        "owner": {"user_id": str(user["id"])},
        "workflow_id": workflow["id"], "workflow_name": workflow["name"],
        "workflow_version": workflow["version"], "input_kind": spec.input_kind,
        "input_path": spec.input_path, "interval_days": spec.interval_days,
        "next_due": due.isoformat(),
    }
    _write_record(RECIPES_DIR / f"{schedule_id}.json", record)
    return {"schedule": record}


@app.post("/desktop/reusable-workflows/schedules/{schedule_id}/acknowledge")
def acknowledge_reusable_workflow_schedule(schedule_id: str, request: Request):
    user = _reusable_workflow_user(request)
    path, record = _reusable_schedule_record(schedule_id, user)
    now = datetime.now(timezone.utc)
    due = datetime.fromisoformat(record["next_due"])
    if now < due:
        raise HTTPException(status_code=400, detail="This reminder is not due yet")
    interval = timedelta(days=record["interval_days"])
    record["next_due"] = (due + interval * ((now - due) // interval + 1)).isoformat()
    _write_record(path, record)
    return {"schedule": record}


@app.post("/desktop/reusable-workflows/schedules/{schedule_id}/remove")
def remove_reusable_workflow_schedule(schedule_id: str, request: Request):
    user = _reusable_workflow_user(request)
    path, _ = _reusable_schedule_record(schedule_id, user)
    _delete_record(path)
    return {"removed": True}


@app.post("/desktop/reusable-workflows")
def create_reusable_workflow(spec: ReusableWorkflowSpec, request: Request):
    user = _reusable_workflow_user(request)
    name = spec.name.strip()
    if not name or len(name) > 100:
        raise HTTPException(status_code=400, detail="Enter a workflow name of at most 100 characters")
    normalized = _require_owned_file(spec.source_path, user)
    metadata_path = normalized.with_suffix(".json")
    _require_owned_file(str(metadata_path), user)
    try:
        metadata = _read_record(metadata_path)
    except (OSError, ValueError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not read protected upload metadata")
        raise HTTPException(status_code=500, detail="Could not read upload metadata") from error
    if metadata.get("source_kind") not in {"csv", "tsv", "xlsx"} or not isinstance(metadata.get("source_path"), str):
        raise HTTPException(status_code=400, detail="Workflows support CSV, TSV and limited XLSX uploads only")
    original_bytes, table = _reusable_workflow_input(metadata["source_path"], user, spec.sheet_name)
    try:
        strict_workflow.validate_steps(spec.steps, table.columns)
        if metadata["source_kind"] == "xlsx":
            strict_workbook.validate_xlsx_steps(spec.steps, original_bytes)
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    family_id = uuid4().hex
    version = 1
    join_template = None
    additional_templates = []
    if spec.base_workflow_id:
        base = _reusable_workflow_record(spec.base_workflow_id, user)
        family_id = base["family_id"]
        join_template = base.get("join_template")
        additional_templates = base.get("additional_join_templates") or []
        if join_template:
            try:
                left = strict_workflow.WorkflowTable(strict_workflow.output_columns(spec.steps, table.columns), [])
                for index, template in enumerate([join_template, *additional_templates]):
                    left = _reusable_workflow_join(left, strict_workflow.WorkflowTable(template.get("output_columns", template["expected_columns"]), []), template, index)[0]
            except strict_workflow.WorkflowValidationError as error:
                raise HTTPException(status_code=400, detail=f"The saved join is incompatible with these steps: {error}") from error
        version = _next_workflow_version(base, user)
    quality_rules = None
    post_steps = None
    if spec.base_workflow_id:
        post_steps = base.get("post_steps") or None
        templates = [join_template, *additional_templates] if join_template else []
        if post_steps:
            _workflow_final_columns(spec.steps, table.columns, templates, post_steps)
        quality_rules = _carry_quality_rules(base, spec.steps, table.columns, templates, post_steps)
    workflow_id = f"workflow_{uuid4().hex}"
    record = {
        "id": workflow_id,
        "type": "reusable_workflow",
        "name": name,
        "family_id": family_id,
        "version": version,
        "status": "draft",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "owner": {"user_id": str(user["id"])},
        "expected_columns": table.columns,
        "steps": spec.steps,
        "sheet_name": spec.sheet_name,
    }
    if join_template:
        record["join_template"] = join_template
        if additional_templates:
            record["additional_join_templates"] = additional_templates
    if spec.base_workflow_id and base.get("financial_matches"):
        record["financial_matches"] = base["financial_matches"]
        record["financial_matches"] = _validate_workflow_financial_matches(record)
    if quality_rules:
        record["quality_rules"] = quality_rules
    if post_steps:
        record["post_steps"] = post_steps
    if spec.base_workflow_id and base.get("sheet_steps"):
        record["sheet_steps"] = base["sheet_steps"]
    if spec.base_workflow_id and base.get("sheet_quality_rules"):
        if metadata["source_kind"] != "xlsx":
            raise HTTPException(status_code=400, detail="Worksheet quality rules require an XLSX input")
        record["sheet_quality_rules"] = base["sheet_quality_rules"]
        _quality_findings({"sheet_quality_rules": record["sheet_quality_rules"]}, table, original_bytes, spec.sheet_name)
    if spec.base_workflow_id and base.get("branch_graph"):
        record["branch_graph"] = base["branch_graph"]
        _checked_workflow_graph(record)
    _write_record(RECIPES_DIR / f"{workflow_id}.json", record)
    return {"workflow": record}


@app.get("/desktop/reusable-workflows")
def list_reusable_workflows(request: Request):
    user = _reusable_workflow_user(request)
    records = []
    for path in _record_files(RECIPES_DIR, "workflow_*.json"):
        try:
            record = _read_record(path)
        except (OSError, ValueError, desktop_vault.DesktopVaultError) as error:
            logger.exception("Could not read protected workflow")
            raise HTTPException(status_code=500, detail="Could not read workflow library") from error
        if record.get("type") == "reusable_workflow" and _record_is_owned(record, user):
            records.append(record)
    return {"workflows": sorted(records, key=lambda item: item["created_at"], reverse=True)}


@app.post("/desktop/reusable-workflows/{workflow_id}/approve")
def approve_reusable_workflow(workflow_id: str, spec: ReusableWorkflowApprovalSpec, request: Request):
    user = _reusable_workflow_user(request)
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm approval before continuing")
    record = _reusable_workflow_record(workflow_id, user)
    if record.get("status") != "draft":
        raise HTTPException(status_code=409, detail="This workflow version is already approved")
    if record.get("financial_matches"):
        _validate_workflow_financial_matches(record)
    record["status"] = "approved"
    record["approved_at"] = datetime.now(timezone.utc).isoformat()
    _write_record(RECIPES_DIR / f"{workflow_id}.json", record)
    return {"workflow": record}


def _workflow_test_case_record(case_id, workflow, user):
    if not re.fullmatch(r"workflowcase_[0-9a-f]{32}", case_id):
        raise HTTPException(status_code=404, detail="Test case not found")
    path, case = _owned_record(RECIPES_DIR, case_id, user)
    if case.get("type") != "reusable_workflow_test_case" or case.get("family_id") != workflow.get("family_id"):
        raise HTTPException(status_code=404, detail="Test case not found")
    return path, case


def _workflow_test_case_summary(case):
    return {"id": case["id"], "name": case["name"], "created_at": case["created_at"],
            "expected_blocked": case["expected_blocked"], "join_count": len(case["join_inputs"]),
            "input_format": case["input_file"]["format"]}


@app.get("/desktop/reusable-workflows/{workflow_id}/test-cases")
def list_reusable_workflow_test_cases(workflow_id: str, request: Request):
    user = _reusable_workflow_user(request)
    workflow = _reusable_workflow_record(workflow_id, user)
    cases = []
    for path in _record_files(RECIPES_DIR, "workflowcase_*.json"):
        try:
            case = _read_record(path)
        except (OSError, ValueError, desktop_vault.DesktopVaultError) as error:
            logger.exception("Could not read protected workflow test case")
            raise HTTPException(status_code=500, detail="Could not read workflow test cases") from error
        if (case.get("type") == "reusable_workflow_test_case" and _record_is_owned(case, user)
                and case.get("family_id") == workflow.get("family_id")):
            cases.append(_workflow_test_case_summary(case))
    return {"test_cases": sorted(cases, key=lambda item: item["created_at"])}


@app.post("/desktop/reusable-workflows/{workflow_id}/test-cases")
def create_reusable_workflow_test_case(workflow_id: str, spec: ReusableWorkflowTestCaseSpec, request: Request):
    user = _reusable_workflow_user(request)
    workflow = _reusable_workflow_record(workflow_id, user)
    if workflow.get("status") not in {"draft", "approved"}:
        raise HTTPException(status_code=409, detail="Restore the workflow version before adding a test case")
    if not spec.confirm_synthetic:
        raise HTTPException(status_code=400, detail="Confirm that the example files contain synthetic data")
    name = spec.name.strip()
    if not name or len(name) > 100:
        raise HTTPException(status_code=400, detail="Enter a test case name of at most 100 characters")
    if len(spec.join_inputs) != len(_workflow_templates(workflow)):
        raise HTTPException(status_code=400, detail="Provide one example for each saved join input")
    def as_dict(item):
        return item.model_dump() if hasattr(item, "model_dump") else item.dict()
    input_file = as_dict(spec.input_file)
    join_inputs = [as_dict(item) for item in spec.join_inputs]
    graph = _checked_workflow_graph(workflow) if workflow.get("branch_graph") else None
    expected_outputs = {name: as_dict(item) for name, item in spec.expected_outputs.items()}
    if graph:
        names = {item["name"] for item in graph["outputs"]}
        if spec.expected_file is not None or set(expected_outputs) != names or any(item["format"] != "csv" for item in expected_outputs.values()):
            raise HTTPException(status_code=400, detail="Provide one expected CSV for every named output")
        expected_file = None
    else:
        if spec.expected_file is None or expected_outputs:
            raise HTTPException(status_code=400, detail="Provide one expected output")
        expected_file = as_dict(spec.expected_file)
    expected_format = "xlsx" if input_file["format"] == "xlsx" and not join_inputs else "csv"
    if expected_file and expected_file["format"] != expected_format:
        raise HTTPException(status_code=400, detail=f"Choose an expected {expected_format.upper()} output")
    if expected_file and expected_format == "xlsx" and expected_file["sheet_name"] != input_file["sheet_name"]:
        raise HTTPException(status_code=400, detail="Choose the same main worksheet for the input and expected workbook")
    if (workflow.get("sheet_steps") or workflow.get("sheet_quality_rules")) and input_file["format"] != "xlsx":
        raise HTTPException(status_code=400, detail="This workflow needs an XLSX example")
    try:
        workflow_test_cases.validate_fixtures(
            [input_file, *join_inputs, *expected_outputs.values()] if graph else [input_file, *join_inputs, expected_file],
            [item["sheet_name"] for item in (workflow.get("sheet_steps") or []) + (workflow.get("sheet_quality_rules") or [])],
        )
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    existing = list_reusable_workflow_test_cases(workflow_id, request)["test_cases"]
    if len(existing) >= 50:
        raise HTTPException(status_code=400, detail="A workflow family can have at most 50 test cases")
    case_id = f"workflowcase_{uuid4().hex}"
    case = {"id": case_id, "type": "reusable_workflow_test_case", "family_id": workflow["family_id"],
            "owner": {"user_id": str(user["id"])}, "name": name,
            "created_at": datetime.now(timezone.utc).isoformat(), "input_file": input_file,
            "join_inputs": join_inputs, "expected_file": expected_file, "column_mapping": spec.column_mapping,
            "expected_blocked": spec.expected_blocked}
    if graph:
        case["expected_outputs"] = expected_outputs
    _write_record(RECIPES_DIR / f"{case_id}.json", case)
    return {"test_case": _workflow_test_case_summary(case)}


@app.delete("/desktop/reusable-workflows/{workflow_id}/test-cases/{case_id}")
def delete_reusable_workflow_test_case(workflow_id: str, case_id: str, request: Request):
    user = _reusable_workflow_user(request)
    workflow = _reusable_workflow_record(workflow_id, user)
    path, _ = _workflow_test_case_record(case_id, workflow, user)
    _delete_record(path)
    return {"deleted": True}


@app.post("/desktop/reusable-workflows/{workflow_id}/test-cases/{case_id}/run")
def run_reusable_workflow_test_case(workflow_id: str, case_id: str, request: Request):
    user = _reusable_workflow_user(request)
    workflow = _reusable_workflow_record(workflow_id, user)
    if workflow.get("status") not in {"draft", "approved"}:
        raise HTTPException(status_code=409, detail="Restore the workflow version before testing")
    _, case = _workflow_test_case_record(case_id, workflow, user)
    try:
        templates = _workflow_templates(workflow)
        if len(templates) != len(case["join_inputs"]):
            raise strict_workflow.WorkflowValidationError("This version requires a different number of join inputs.")
        graph = _checked_workflow_graph(workflow) if workflow.get("branch_graph") else None
        expected_outputs = case.get("expected_outputs") or {}
        if graph and set(expected_outputs) != {item["name"] for item in graph["outputs"]}:
            raise strict_workflow.WorkflowValidationError("This version requires different named expected outputs.")
        if not graph and not case.get("expected_file"):
            raise strict_workflow.WorkflowValidationError("This version requires a single expected output.")
        workflow_test_cases.validate_fixtures(
            [case["input_file"], *case["join_inputs"], *expected_outputs.values()] if graph else [case["input_file"], *case["join_inputs"], case["expected_file"]],
            [item["sheet_name"] for item in (workflow.get("sheet_steps") or []) + (workflow.get("sheet_quality_rules") or [])],
        )
        raw, table = workflow_test_cases.read_fixture(case["input_file"])
        expected_raw, expected = workflow_test_cases.read_fixture(case["expected_file"]) if not graph else (None, None)
        is_xlsx = case["input_file"]["format"] == "xlsx"
        if (workflow.get("sheet_steps") or workflow.get("sheet_quality_rules")) and not is_xlsx:
            raise strict_workflow.WorkflowValidationError("This version requires an XLSX example.")
        if not graph and case["expected_file"]["format"] != ("xlsx" if is_xlsx and not templates else "csv"):
            raise strict_workflow.WorkflowValidationError("This version produces a different output format.")
        sheet = case["input_file"].get("sheet_name")
        if is_xlsx:
            strict_workbook.validate_xlsx_steps(workflow["steps"], raw)
        output, _ = _reusable_workflow_preview(workflow, table, case["column_mapping"])
        workbook_content = None
        if is_xlsx:
            workbook_content, _, _ = _apply_workbook_sheets(raw, table, output, sheet, workflow.get("sheet_steps") or [])
            output = strict_workbook.read_xlsx(workbook_content, sheet)
        budget = _WorkflowChainBudget()
        if templates:
            budget.add(table, len(raw), input_stage=True)
            if is_xlsx:
                output = strict_workflow.text_table(output)
        anchors = {"main": strict_workflow.text_table(output)} if graph else {}
        financial_findings = []
        for index, (template, fixture) in enumerate(zip(templates, case["join_inputs"])):
            right_raw, right = workflow_test_cases.read_fixture(fixture)
            budget.add(right, len(right_raw), input_stage=True)
            if fixture["format"] == "xlsx":
                right = strict_workflow.text_table(right)
            if any(column not in right.columns for column in template["expected_columns"]):
                raise strict_workflow.WorkflowValidationError(f"Join input {index + 2} is missing required columns.")
            if template.get("input_workflow"):
                right, _ = _reusable_workflow_preview(template["input_workflow"], right, {})
                budget.add(right, len(strict_workflow.write_csv(right)))
            financial_findings.extend(_financial_match_findings(workflow, index, output, right, template))
            if graph:
                anchors[f"input{index + 2}"] = strict_workflow.text_table(right)
            output, joined = _reusable_workflow_join(output, right, template, index)
            if graph:
                anchors[f"join{index + 1}"] = output
            budget.add(output, joined["output_bytes"])
        if workflow.get("post_steps") and templates:
            output, _ = strict_workflow.apply_steps(output, workflow["post_steps"])
            budget.add(output, len(strict_workflow.write_csv(output)))
        findings = financial_findings + _quality_findings(workflow, output, workbook_content, sheet)
        if graph:
            anchors["result"] = strict_workflow.text_table(output)
            actual_outputs, _ = workflow_graph.execute(graph, anchors, budget)
            checks = []
            for entry in graph["outputs"]:
                branch = actual_outputs[entry["name"]]
                findings.extend({**finding, "output_name": entry["name"]}
                                for finding in workflow_quality.evaluate_rules(entry["rules"], branch))
                _, expected_branch = workflow_test_cases.read_fixture(expected_outputs[entry["name"]])
                checks.append(workflow_test_cases.compare_tables(expected_branch, strict_workflow.read_csv(strict_workflow.write_csv(branch)), entry["name"]))
            blocked = bool(workflow_quality.blocking(findings))
            return {"passed": all(check["passed"] for check in checks) and blocked == case["expected_blocked"],
                    "checks": checks, "sheets_match": True, "quality_findings": findings,
                    "quality_blocked": blocked, "expected_blocked": case["expected_blocked"]}
        blocked = bool(workflow_quality.blocking(findings))
        comparable_output = output if is_xlsx and not templates else strict_workflow.read_csv(strict_workflow.write_csv(output))
        checks = [workflow_test_cases.compare_tables(expected, comparable_output, sheet or "output")]
        sheets_match = True
        if workbook_content is not None and not templates:
            sheets_match = strict_workbook.list_sheets(expected_raw) == strict_workbook.list_sheets(workbook_content)
            for item in workflow.get("sheet_steps") or []:
                name = item["sheet_name"]
                expected_sheet = strict_workbook.read_xlsx(expected_raw, name)
                actual_sheet = strict_workbook.read_xlsx(workbook_content, name)
                checks.append(workflow_test_cases.compare_tables(expected_sheet, actual_sheet, name))
        return {"passed": sheets_match and all(check["passed"] for check in checks) and blocked == case["expected_blocked"],
                "checks": checks, "sheets_match": sheets_match, "quality_findings": findings,
                "quality_blocked": blocked, "expected_blocked": case["expected_blocked"]}
    except strict_workflow.WorkflowValidationError as error:
        return {"passed": False, "error": str(error)}
    except HTTPException as error:
        if error.status_code != 400:
            raise
        return {"passed": False, "error": str(error.detail)}


@app.post("/desktop/reusable-workflows/{workflow_id}/save-join-version")
def save_reusable_join_version(workflow_id: str, spec: ReusableWorkflowJoinChainSpec, request: Request):
    user = _reusable_workflow_user(request)
    base = _reusable_workflow_record(workflow_id, user)
    if base.get("status") != "approved":
        raise HTTPException(status_code=400, detail="Choose an approved workflow version")
    templates = []
    budget = _WorkflowChainBudget()
    try:
        left = strict_workflow.WorkflowTable(strict_workflow.output_columns(base["steps"], base["expected_columns"]), [])
        for index, stage in enumerate([spec, *spec.additional_joins]):
            right_raw, right = _reusable_workflow_input(stage.source_path, user, stage.sheet_name)
            budget.add(right, len(right_raw), input_stage=True)
            if Path(stage.source_path).suffix.lower() == ".xlsx":
                right = strict_workflow.text_table(right)
            template = {"left_key": stage.left_key, "right_key": stage.right_key,
                        "join_type": stage.join_type, "expected_columns": right.columns}
            if stage.input_workflow_id:
                input_workflow = _reusable_workflow_record(stage.input_workflow_id, user)
                if (input_workflow.get("status") != "approved" or input_workflow.get("join_template")
                        or input_workflow.get("post_steps") or input_workflow.get("sheet_steps")
                        or input_workflow.get("quality_rules") or input_workflow.get("sheet_quality_rules")
                        or input_workflow.get("branch_graph")
                        or any(step.get("action") == "pivot" for step in input_workflow["steps"])):
                    raise HTTPException(status_code=400, detail="Choose an approved input workflow without joins, sheet edits, quality rules, or pivots")
                right, _ = _reusable_workflow_preview(input_workflow, right, {})
                budget.add(right, len(strict_workflow.write_csv(right)))
                template["input_workflow"] = {
                    "id": input_workflow["id"], "name": input_workflow["name"], "version": input_workflow["version"],
                    "expected_columns": input_workflow["expected_columns"], "steps": input_workflow["steps"],
                }
                template["output_columns"] = right.columns
            left = _reusable_workflow_join(left, right, template, index)[0]
            templates.append(template)
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    version = _next_workflow_version(base, user)
    new_id = f"workflow_{uuid4().hex}"
    record = {
        "id": new_id, "type": "reusable_workflow", "name": base["name"],
        "family_id": base["family_id"], "version": version, "status": "draft",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "owner": {"user_id": str(user["id"])}, "expected_columns": base["expected_columns"],
        "steps": base["steps"], "sheet_name": base.get("sheet_name"),
        "join_template": templates[0],
    }
    if len(templates) > 1:
        record["additional_join_templates"] = templates[1:]
    if base.get("financial_matches"):
        record["financial_matches"] = base["financial_matches"]
        record["financial_matches"] = _validate_workflow_financial_matches(record)
    if base.get("sheet_steps"):
        record["sheet_steps"] = base["sheet_steps"]
    if base.get("sheet_quality_rules"):
        record["sheet_quality_rules"] = base["sheet_quality_rules"]
    if base.get("branch_graph"):
        record["branch_graph"] = base["branch_graph"]
    post_steps = base.get("post_steps") or None
    if post_steps:
        _workflow_final_columns(base["steps"], base["expected_columns"], templates, post_steps)
        record["post_steps"] = post_steps
    carried = _carry_quality_rules(base, base["steps"], base["expected_columns"], templates, post_steps)
    if carried:
        record["quality_rules"] = carried
    if record.get("branch_graph"):
        _checked_workflow_graph(record)
    _write_record(RECIPES_DIR / f"{new_id}.json", record)
    return {"workflow": record}


@app.post("/desktop/reusable-workflows/{workflow_id}/save-sheet-version")
def save_reusable_sheet_version(workflow_id: str, spec: ReusableWorkflowSheetVersionSpec, request: Request):
    user = _reusable_workflow_user(request)
    base = _reusable_workflow_record(workflow_id, user)
    if base.get("status") != "approved":
        raise HTTPException(status_code=400, detail="Choose an approved workflow version")
    if Path(spec.source_path).suffix.lower() != ".xlsx":
        raise HTTPException(status_code=400, detail="Choose an XLSX workbook")
    if not spec.sheet_name or spec.sheet_name == base.get("sheet_name"):
        raise HTTPException(status_code=400, detail="Choose a different worksheet from the main workflow")
    if spec.step.get("action") not in {"delete_row", "delete_rows_where", "drop_column", "insert_row", "insert_column"}:
        raise HTTPException(status_code=400, detail="Choose a supported structural edit")
    raw, table = _reusable_workflow_input(spec.source_path, user, spec.sheet_name)
    items = [dict(item) for item in base.get("sheet_steps") or []]
    existing = next((item for item in items if item["sheet_name"] == spec.sheet_name), None)
    if existing is None:
        if len(items) >= 10:
            raise HTTPException(status_code=400, detail="At most 10 additional worksheets are supported")
        existing = {"sheet_name": spec.sheet_name, "expected_columns": table.columns, "steps": []}
        items.append(existing)
    existing["steps"] = [*existing["steps"], spec.step]
    try:
        strict_workbook.validate_xlsx_steps(existing["steps"], raw)
        strict_workflow.validate_steps(existing["steps"], existing["expected_columns"])
        edited, _ = _reusable_workflow_preview(existing, table, {})
        sheet_rules = [dict(item) for item in base.get("sheet_quality_rules") or []]
        for item in sheet_rules:
            if item["sheet_name"] == spec.sheet_name:
                workflow_quality.validate_rules(item["rules"], edited.columns)
                item["expected_columns"] = edited.columns
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    new_id = f"workflow_{uuid4().hex}"
    record = {**base, "id": new_id, "version": _next_workflow_version(base, user), "status": "draft",
              "created_at": datetime.now(timezone.utc).isoformat(), "sheet_steps": items}
    if sheet_rules:
        record["sheet_quality_rules"] = sheet_rules
    record.pop("approved_at", None)
    record.pop("previous_status", None)
    _write_record(RECIPES_DIR / f"{new_id}.json", record)
    return {"workflow": record}


@app.post("/desktop/reusable-workflows/{workflow_id}/save-financial-match-version")
def save_reusable_financial_match_version(workflow_id: str, spec: ReusableWorkflowFinancialMatchSpec, request: Request):
    user = _reusable_workflow_user(request)
    base = _reusable_workflow_record(workflow_id, user)
    if base.get("status") != "approved":
        raise HTTPException(status_code=400, detail="Choose an approved workflow version")
    if not 1 <= spec.stage <= len(_workflow_templates(base)):
        raise HTTPException(status_code=400, detail="Choose a saved join stage")
    matches = [item for item in base.get("financial_matches", []) if item["stage"] != spec.stage]
    if spec.rule is not None:
        matches.append({"stage": spec.stage, "rule": spec.rule})
    record = {**base, "id": f"workflow_{uuid4().hex}", "version": _next_workflow_version(base, user),
              "status": "draft", "created_at": datetime.now(timezone.utc).isoformat(),
              "financial_matches": matches}
    record.pop("approved_at", None)
    record.pop("previous_status", None)
    record["financial_matches"] = _validate_workflow_financial_matches(record)
    _write_record(RECIPES_DIR / f"{record['id']}.json", record)
    return {"workflow": record}


@app.post("/desktop/reusable-workflows/{workflow_id}/save-structural-version")
def save_reusable_structural_version(workflow_id: str, spec: ReusableWorkflowStructuralVersionSpec, request: Request):
    user = _reusable_workflow_user(request)
    base = _reusable_workflow_record(workflow_id, user)
    if base.get("status") != "approved":
        raise HTTPException(status_code=400, detail="Choose an approved workflow version")
    action = spec.step.get("action")
    if not isinstance(action, str) or action not in {"delete_row", "delete_rows_where", "drop_column", "insert_row", "insert_column"}:
        raise HTTPException(status_code=400, detail="Choose a supported structural edit")
    steps = [*base["steps"], spec.step]
    try:
        columns = strict_workflow.output_columns(steps, base["expected_columns"])
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    template = base.get("join_template")
    if template:
        left = strict_workflow.WorkflowTable(columns, [])
        for index, stage in enumerate([template, *(base.get("additional_join_templates") or [])]):
            left = _reusable_workflow_join(left, strict_workflow.WorkflowTable(stage.get("output_columns", stage["expected_columns"]), []), stage, index)[0]
    version = _next_workflow_version(base, user)
    new_id = f"workflow_{uuid4().hex}"
    record = {
        **base, "id": new_id, "version": version, "status": "draft", "steps": steps,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    record.pop("approved_at", None)
    carried = _carry_quality_rules(base, steps, base["expected_columns"], _workflow_templates(base), base.get("post_steps"))
    if base.get("post_steps"):
        _workflow_final_columns(steps, base["expected_columns"], _workflow_templates(base), base["post_steps"])
    if carried:
        record["quality_rules"] = carried
    if record.get("branch_graph"):
        _checked_workflow_graph(record)
    _write_record(RECIPES_DIR / f"{new_id}.json", record)
    return {"workflow": record}


@app.post("/desktop/reusable-workflows/{workflow_id}/save-quality-version")
def save_reusable_quality_version(workflow_id: str, spec: ReusableWorkflowQualitySpec, request: Request):
    user = _reusable_workflow_user(request)
    base = _reusable_workflow_record(workflow_id, user)
    if base.get("status") != "approved":
        raise HTTPException(status_code=400, detail="Choose an approved workflow version")
    columns = _workflow_final_columns(base["steps"], base["expected_columns"], _workflow_templates(base), base.get("post_steps"))
    try:
        rules = workflow_quality.validate_rules(spec.rules, columns)
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    sheet_rules = base.get("sheet_quality_rules") or []
    if spec.sheet_rules is not None:
        if len(spec.sheet_rules) > 10:
            raise HTTPException(status_code=400, detail="Choose at most 10 additional worksheets")
        previous = {item["sheet_name"]: item for item in sheet_rules}
        sheet_rules, seen = [], set()
        workbook_content = None
        if spec.source_path:
            if Path(spec.source_path).suffix.lower() != ".xlsx" or not spec.main_sheet_name:
                raise HTTPException(status_code=400, detail="Choose an XLSX input and its main worksheet")
            workbook_content, _ = _reusable_workflow_input(spec.source_path, user, spec.main_sheet_name)
        total_rules = len(rules)
        for item in spec.sheet_rules:
            name, selected_rules = item.get("sheet_name"), item.get("rules")
            if not isinstance(name, str) or not name or name in seen or not isinstance(selected_rules, list) or not selected_rules:
                raise HTTPException(status_code=400, detail="Choose distinct additional worksheets and their rules")
            seen.add(name)
            if name == spec.main_sheet_name or (workbook_content is None and name == base.get("sheet_name")):
                raise HTTPException(status_code=400, detail="An additional-sheet rule cannot target the selected main sheet")
            if workbook_content is not None:
                try:
                    table = strict_workbook.read_xlsx(workbook_content, name)
                    edit = next((entry for entry in base.get("sheet_steps") or [] if entry["sheet_name"] == name), None)
                    if edit:
                        table, _ = _reusable_workflow_preview(edit, table, {})
                    columns = table.columns
                except strict_workflow.WorkflowValidationError as error:
                    raise HTTPException(status_code=400, detail=str(error)) from error
            elif name in previous:
                columns = previous[name]["expected_columns"]
            else:
                raise HTTPException(status_code=400, detail="Choose an XLSX input to add an additional worksheet")
            try:
                selected_rules = workflow_quality.validate_rules(selected_rules, columns)
            except strict_workflow.WorkflowValidationError as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
            total_rules += len(selected_rules)
            if total_rules > workflow_quality.MAX_RULES:
                raise HTTPException(status_code=400, detail=f"Choose at most {workflow_quality.MAX_RULES} quality rules in total")
            sheet_rules.append({"sheet_name": name, "expected_columns": columns, "rules": selected_rules})
    elif len(rules) + sum(len(item["rules"]) for item in sheet_rules) > workflow_quality.MAX_RULES:
        raise HTTPException(status_code=400, detail=f"Choose at most {workflow_quality.MAX_RULES} quality rules in total")
    version = _next_workflow_version(base, user)
    new_id = f"workflow_{uuid4().hex}"
    record = {**base, "id": new_id, "version": version, "status": "draft",
              "created_at": datetime.now(timezone.utc).isoformat()}
    record.pop("approved_at", None)
    record.pop("previous_status", None)
    if rules:
        record["quality_rules"] = rules
    else:
        record.pop("quality_rules", None)
    if sheet_rules:
        record["sheet_quality_rules"] = sheet_rules
    else:
        record.pop("sheet_quality_rules", None)
    if record.get("branch_graph"):
        _checked_workflow_graph(record)
    _write_record(RECIPES_DIR / f"{new_id}.json", record)
    return {"workflow": record}


@app.post("/desktop/reusable-workflows/{workflow_id}/save-transform-version")
def save_reusable_transform_version(workflow_id: str, spec: ReusableWorkflowTransformSpec, request: Request):
    user = _reusable_workflow_user(request)
    base = _reusable_workflow_record(workflow_id, user)
    if base.get("status") != "approved":
        raise HTTPException(status_code=400, detail="Choose an approved workflow version")
    action = spec.step.get("action")
    allowed = {"normalize", "rename", "deduplicate", "drop_column", "delete_rows_where", *strict_transforms.ACTIONS}
    if not isinstance(action, str) or action not in allowed:
        raise HTTPException(status_code=400, detail="Choose a supported transformation")
    if spec.stage not in {"main", "after_joins"}:
        raise HTTPException(status_code=400, detail="Choose where the step runs")
    templates = _workflow_templates(base)
    if action == "pivot" and spec.stage == "main" and templates:
        raise HTTPException(status_code=400, detail="A pivot cannot run before joins; add it after the joins")
    steps, post_steps = list(base["steps"]), list(base.get("post_steps") or [])
    if spec.stage == "after_joins":
        if not templates:
            raise HTTPException(status_code=400, detail="Save a join first; this step runs on the joined result")
        post_steps.append(spec.step)
    else:
        steps.append(spec.step)
    _workflow_final_columns(steps, base["expected_columns"], templates, post_steps or None)
    new_id = f"workflow_{uuid4().hex}"
    record = {**base, "id": new_id, "version": _next_workflow_version(base, user), "status": "draft",
              "steps": steps, "created_at": datetime.now(timezone.utc).isoformat()}
    for key in ("approved_at", "previous_status"):
        record.pop(key, None)
    if post_steps:
        record["post_steps"] = post_steps
    if base.get("quality_rules"):
        carried = _carry_quality_rules(base, steps, base["expected_columns"], templates, post_steps or None)
        record["quality_rules"] = carried
    if record.get("branch_graph"):
        _checked_workflow_graph(record)
    _write_record(RECIPES_DIR / f"{new_id}.json", record)
    return {"workflow": record}


@app.post("/desktop/reusable-workflows/{workflow_id}/save-branch-version")
def save_reusable_branch_version(workflow_id: str, spec: ReusableWorkflowGraphSpec, request: Request):
    user = _reusable_workflow_user(request)
    base = _reusable_workflow_record(workflow_id, user)
    if base.get("status") != "approved":
        raise HTTPException(status_code=400, detail="Choose an approved workflow version")
    graph = _checked_workflow_graph({**base, "branch_graph": spec.graph})
    new_id = f"workflow_{uuid4().hex}"
    record = {**base, "id": new_id, "version": _next_workflow_version(base, user), "status": "draft",
              "created_at": datetime.now(timezone.utc).isoformat(), "branch_graph": graph}
    record.pop("approved_at", None)
    record.pop("previous_status", None)
    _write_record(RECIPES_DIR / f"{new_id}.json", record)
    return {"workflow": record}


@app.post("/desktop/reusable-workflows/{workflow_id}/suggest-transforms")
def suggest_reusable_workflow_transforms(workflow_id: str, spec: ReusableWorkflowReviewSpec, request: Request):
    user = _reusable_workflow_user(request)
    record = _reusable_workflow_record(workflow_id, user)
    if record.get("join_template"):
        return {"suggestions": [], "note": "Suggestions are not offered for workflows with saved joins; add transformations yourself."}
    if Path(spec.source_path).suffix.lower() == ".xlsx":
        return {"suggestions": [], "note": "Transformation suggestions are available for CSV, TSV, JSON and Parquet inputs, not XLSX workbooks."}
    _, table = _reusable_workflow_input(spec.source_path, user, spec.sheet_name)
    output, _ = _reusable_workflow_preview(record, table, spec.column_mapping)
    return {"suggestions": workflow_suggestions.suggest(output)}


@app.post("/desktop/reusable-workflows/{workflow_id}/match-columns")
def match_reusable_workflow_columns(workflow_id: str, spec: ReusableWorkflowReviewSpec, request: Request):
    user = _reusable_workflow_user(request)
    record = _reusable_workflow_record(workflow_id, user)
    _, table = _reusable_workflow_input(spec.source_path, user, spec.sheet_name)
    suggestions = workflow_quality.match_columns(record["expected_columns"], table.columns)
    return {
        "suggestions": suggestions,
        "unmatched": [name for name, item in suggestions.items() if item["suggested"] is None],
        "new_columns": [column for column in table.columns if column not in record["expected_columns"]
                        and column not in {item["suggested"] for item in suggestions.values()}],
    }


@app.post("/desktop/reusable-workflows/{workflow_id}/compare-input-profiles")
def compare_reusable_workflow_input_profiles(workflow_id: str, spec: ReusableWorkflowProfileSpec, request: Request):
    user = _reusable_workflow_user(request)
    record = _reusable_workflow_record(workflow_id, user)
    _, baseline = _reusable_workflow_input(spec.baseline_source_path, user, spec.baseline_sheet_name)
    _, current = _reusable_workflow_input(spec.source_path, user, spec.sheet_name)
    try:
        profile = workflow_quality.compare_input_profiles(baseline, current, spec.column_mapping, record["expected_columns"], spec.key_column)
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {"profile": profile}


@app.post("/desktop/reusable-workflows/history/compare")
def compare_reusable_workflow_runs(spec: ReusableWorkflowCompareSpec, request: Request):
    user = _reusable_workflow_user(request)
    runs = []
    for run_id in (spec.other_run_id, spec.run_id):
        if not re.fullmatch(r"workflowrun_[0-9a-f]{32}", run_id):
            raise HTTPException(status_code=404, detail="Run not found")
        try:
            run = _read_record(HISTORY_DIR / f"{run_id}.json")
        except (OSError, ValueError, desktop_vault.DesktopVaultError) as error:
            raise HTTPException(status_code=404, detail="Run not found") from error
        if run.get("type") != "reusable_workflow_run" or not _record_is_owned(run, user) or run.get("status") != "completed":
            raise HTTPException(status_code=404, detail="Run not found")
        runs.append(run)
    return {"comparison": workflow_quality.compare_runs(runs[0], runs[1])}


@app.post("/desktop/reusable-workflows/history/compare-values")
def compare_reusable_workflow_values(spec: ReusableWorkflowCompareValuesSpec, request: Request):
    user = _reusable_workflow_user(request)
    runs = []
    for run_id in (spec.other_run_id, spec.run_id):
        if not re.fullmatch(r"workflowrun_[0-9a-f]{32}", run_id):
            raise HTTPException(status_code=404, detail="Run not found")
        try:
            run = _read_record(HISTORY_DIR / f"{run_id}.json")
        except (OSError, ValueError, desktop_vault.DesktopVaultError) as error:
            raise HTTPException(status_code=404, detail="Run not found") from error
        if run.get("type") != "reusable_workflow_run" or not _record_is_owned(run, user) or run.get("status") != "completed":
            raise HTTPException(status_code=404, detail="Run not found")
        runs.append(run)
    if not runs[0].get("workflow_family_id") or runs[0]["workflow_family_id"] != runs[1].get("workflow_family_id"):
        raise HTTPException(status_code=400, detail="Choose runs from the same workflow family")
    tables = []
    for run in runs:
        if run.get("output_manifest"):
            if not spec.output_name:
                raise HTTPException(status_code=400, detail="Choose a named output to compare")
            data = _read_reusable_workflow_output(run["id"], spec.output_name, request)
            try:
                tables.append(strict_workflow.read_csv(data))
            except strict_workflow.WorkflowValidationError as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
            continue
        if spec.output_name is not None:
            raise HTTPException(status_code=400, detail="Both runs must contain the selected named output")
        path = run.get("output_path")
        if not isinstance(path, str):
            raise HTTPException(status_code=400, detail="A selected run has no available output")
        sheet = run.get("sheet_name") if Path(path).suffix.lower() == ".xlsx" else None
        _, table = _reusable_workflow_input(path, user, sheet, roots=(OUTPUTS_DIR,))
        tables.append(table)
    try:
        comparison = workflow_quality.compare_output_values(
            tables[0], tables[1], spec.key_column, spec.columns, spec.include_values,
        )
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {"comparison": comparison}


@app.post("/desktop/reusable-workflows/{workflow_id}/archive")
def archive_reusable_workflow(workflow_id: str, spec: ReusableWorkflowArchiveSpec, request: Request):
    user = _reusable_workflow_user(request)
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm the change before continuing")
    record = _reusable_workflow_record(workflow_id, user)
    if spec.archive and record.get("status") in {"draft", "approved"}:
        record["previous_status"] = record["status"]
        record["status"] = "archived"
    elif not spec.archive and record.get("status") == "archived" and record.get("previous_status") in {"draft", "approved"}:
        record["status"] = record.pop("previous_status")
    else:
        raise HTTPException(status_code=409, detail="Workflow version is already in that state")
    _write_record(RECIPES_DIR / f"{workflow_id}.json", record)
    return {"workflow": record}


@app.post("/desktop/reusable-workflows/{workflow_id}/delete")
def delete_reusable_workflow(workflow_id: str, spec: ReusableWorkflowApprovalSpec, request: Request):
    user = _reusable_workflow_user(request)
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm permanent deletion before continuing")
    record = _reusable_workflow_record(workflow_id, user)
    if record.get("status") != "archived":
        raise HTTPException(status_code=409, detail="Archive this workflow version before deleting it")
    remaining = []
    try:
        for pattern in ("workflowschedule_*.json", "workflowauto_*.json"):
            for path in _record_files(RECIPES_DIR, pattern):
                item = _read_record(path)
                if _record_is_owned(item, user) and item.get("workflow_id") == workflow_id:
                    raise HTTPException(status_code=409, detail="Remove this version's reminders and automatic schedules before deleting it")
        for path in _record_files(RECIPES_DIR, "workflow_*.json"):
            item = _read_record(path)
            if (item.get("type") == "reusable_workflow" and _record_is_owned(item, user)
                    and item.get("family_id") == record["family_id"] and item.get("id") != workflow_id):
                remaining.append((path, item))
        if not remaining:
            for path in _record_files(RECIPES_DIR, "workflowcase_*.json"):
                case = _read_record(path)
                if (case.get("type") == "reusable_workflow_test_case" and _record_is_owned(case, user)
                        and case.get("family_id") == record["family_id"]):
                    raise HTTPException(status_code=409, detail="Delete this workflow family's synthetic test cases before deleting its last version")
        else:
            path, survivor = remaining[0]
            survivor["version_high_water"] = max(
                survivor.get("version_high_water", 0), record["version"], record.get("version_high_water", 0),
            )
            _write_record(path, survivor)
        _delete_record(RECIPES_DIR / f"{workflow_id}.json")
    except (OSError, ValueError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not permanently delete workflow version")
        raise HTTPException(status_code=500, detail="Could not permanently delete workflow version") from error
    return {"deleted": True}


@app.post("/desktop/reusable-workflows/{workflow_id}/review")
def review_reusable_workflow(workflow_id: str, spec: ReusableWorkflowReviewSpec, request: Request):
    return _review_reusable_workflow(workflow_id, spec, request)


def _review_reusable_workflow(workflow_id: str, spec: ReusableWorkflowReviewSpec, request: Request, *, allow_large_csv=False):
    user = _reusable_workflow_user(request)
    record = _reusable_workflow_record(workflow_id, user)
    if record.get("status") != "approved":
        raise HTTPException(status_code=403, detail="Approve this workflow version before reviewing a run")
    raw, table = _reusable_workflow_input(spec.source_path, user, spec.sheet_name, allow_large_csv=allow_large_csv)
    if (record.get("sheet_steps") or record.get("sheet_quality_rules")) and Path(spec.source_path).suffix.lower() != ".xlsx":
        raise HTTPException(status_code=400, detail="This workflow needs an XLSX workbook for its additional worksheets")
    if Path(spec.source_path).suffix.lower() == ".xlsx":
        try:
            strict_workbook.validate_xlsx_steps(record["steps"], raw)
        except strict_workflow.WorkflowValidationError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
    output, results = _reusable_workflow_preview(record, table, spec.column_mapping)
    if allow_large_csv and not isinstance(output, workflow_large_inputs.WorkerTable):
        try:
            workflow_large_inputs.validate_output(output)
        except strict_workflow.WorkflowValidationError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
    formula_count = calculated_formula_count = 0
    formula_values = {}
    uncalculated_formulas = []
    sheet_previews = []
    workbook_preview = None
    if Path(spec.source_path).suffix.lower() == ".xlsx":
        try:
            workbook_preview, sheet_results, sheet_previews = _apply_workbook_sheets(
                raw, table, output, spec.sheet_name, record.get("sheet_steps") or [],
            )
            results.extend(sheet_results)
            output = strict_workbook.read_xlsx(workbook_preview, spec.sheet_name)
            formula_count, calculated_formula_count, formula_values, uncalculated_formulas = strict_workbook.formula_cache_details(
                workbook_preview, spec.sheet_name,
            )
        except strict_workflow.WorkflowValidationError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
    if spec.additional_joins and not spec.join:
        raise HTTPException(status_code=400, detail="Provide the first join before additional joins")
    stages = ([spec.join] if spec.join else []) + spec.additional_joins
    if stages and Path(spec.source_path).suffix.lower() == ".xlsx":
        try:
            output = strict_workflow.text_table(output)
        except strict_workflow.WorkflowValidationError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
    template = record.get("join_template")
    templates = [template, *(record.get("additional_join_templates") or [])] if template else []
    graph = _checked_workflow_graph(record) if record.get("branch_graph") else None
    if graph and len(stages) != len(templates):
        raise HTTPException(status_code=400, detail="Branching requires the joins saved in the workflow version")
    anchors = {}
    if graph:
        try:
            anchors["main"] = strict_workflow.text_table(output)
        except strict_workflow.WorkflowValidationError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
    if templates and len(stages) != len(templates):
        raise HTTPException(status_code=400, detail="Provide all inputs required by the approved join chain")
    joins = []
    financial_findings = []
    join_input_previews = []
    budget = _WorkflowChainBudget()
    if stages:
        budget.add(table, len(raw), input_stage=True)
    for index, stage in enumerate(stages):
        stage_template = templates[index] if templates else None
        if stage_template and any(getattr(stage, key) != stage_template[key] for key in ("left_key", "right_key", "join_type")):
            raise HTTPException(status_code=400, detail="Join settings must match the approved workflow version")
        right_raw, right_table = _reusable_workflow_input(stage.source_path, user, stage.sheet_name)
        budget.add(right_table, len(right_raw), input_stage=True)
        if Path(stage.source_path).suffix.lower() == ".xlsx":
            try:
                right_table = strict_workflow.text_table(right_table)
            except strict_workflow.WorkflowValidationError as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
        if stage_template:
            missing = [column for column in stage_template["expected_columns"] if column not in right_table.columns]
            if missing:
                raise HTTPException(status_code=400, detail=f"Join input {index + 2} is missing required columns: {', '.join(missing)}")
            input_workflow = stage_template.get("input_workflow")
            if input_workflow:
                before_input = right_table
                right_table, input_results = _reusable_workflow_preview(input_workflow, right_table, {})
                budget.add(right_table, len(strict_workflow.write_csv(right_table)))
                results.extend({**result, "input_index": index + 2} for result in input_results)
                join_input_previews.append({
                    "input_index": index + 2, "input_columns": before_input.columns, "output_columns": right_table.columns,
                    "before": _reusable_workflow_preview_rows(before_input.rows[:5]),
                    "after": _reusable_workflow_preview_rows(right_table.rows[:5]),
                })
            financial_findings.extend(_financial_match_findings(record, index, output, right_table, stage_template))
        if graph:
            anchors[f"input{index + 2}"] = strict_workflow.text_table(right_table)
        join = {
            "source_path": stage.source_path, "left_key": stage.left_key,
            "right_key": stage.right_key, "join_type": stage.join_type,
            "sha256": hashlib.sha256(right_raw).hexdigest(),
        }
        if stage.sheet_name is not None:
            join["sheet_name"] = stage.sheet_name
        output, join_result = _reusable_workflow_join(output, right_table, join, index)
        if graph:
            anchors[f"join{index + 1}"] = output
        budget.add(output, join_result["output_bytes"])
        results.append(join_result)
        joins.append(join)
    if record.get("post_steps") and stages:
        try:
            output, post_results = strict_workflow.apply_steps(output, record["post_steps"])
        except strict_workflow.WorkflowValidationError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        budget.add(output, len(strict_workflow.write_csv(output)))
        results.extend(post_results)
    join = joins[0] if joins else None
    findings = financial_findings + _quality_findings(record, output, workbook_preview, spec.sheet_name)
    manifest = None
    if graph:
        try:
            anchors["result"] = strict_workflow.text_table(output)
            graph_outputs, graph_results = workflow_graph.execute(graph, anchors, budget)
            results.extend(graph_results)
            manifest = []
            for entry in graph["outputs"]:
                branch = graph_outputs[entry["name"]]
                branch_findings = [{**finding, "output_name": entry["name"]}
                                   for finding in workflow_quality.evaluate_rules(entry["rules"], branch)]
                findings.extend(branch_findings)
                manifest.append({"name": entry["name"], "node": entry["node"], "columns": branch.columns,
                                 "rows": len(branch.rows), "sample": _reusable_workflow_preview_rows(branch.rows[:5]),
                                 "quality_findings": branch_findings})
        except strict_workflow.WorkflowValidationError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
    input_sha256 = hashlib.sha256(raw).hexdigest()
    previous_run = _previous_family_run(record, user)
    comparison = workflow_quality.compare_runs(previous_run, {
        "input_rows": len(table.rows), "output_rows": len(output.rows), "output_columns": output.columns,
        "quality_findings": findings, "input_sha256": input_sha256, "workflow_version": record["version"],
    }) if previous_run and not graph and not previous_run.get("output_manifest") else None
    output_comparison = _compare_named_outputs(previous_run, manifest) if previous_run and graph else None
    if comparison:
        comparison["previous_run_id"] = previous_run["id"]
        comparison["previous_finished_at"] = previous_run.get("finished_at")
    now = datetime.now(timezone.utc)
    for source in [spec.source_path, *(stage["source_path"] for stage in joins)]:
        source_file = Path(source)
        if (re.fullmatch(r"workflowinput_[0-9a-f]{32}\.(csv|tsv|json|parquet|xlsx)", source_file.name)
                and source_file.resolve().parent == UPLOAD_DIR.resolve()):
            metadata_path = source_file.with_name(source_file.name + ".meta.json")
            metadata = _read_record(metadata_path)
            if metadata.get("automatic_schedule_id"):
                metadata["review_protected_until"] = (now + timedelta(minutes=10)).isoformat()
                _write_record(metadata_path, metadata)
    token = jwt.encode({
        "sub": str(user["id"]), "workflow_id": workflow_id, "source_path": spec.source_path,
        "sha256": hashlib.sha256(raw).hexdigest(), "run_id": f"workflowrun_{uuid4().hex}",
        "column_mapping": spec.column_mapping, "sheet_name": spec.sheet_name, "join": join,
        "additional_joins": joins[1:], "iat": now, "exp": now + timedelta(minutes=10),
    }, _reusable_workflow_key(), algorithm="HS256")
    return {
        "review_token": token,
        "input_columns": table.columns,
        "output_columns": output.columns,
        "input_rows": len(table.rows),
        "output_rows": len(output.rows),
        "before": None if isinstance(table, workflow_large_inputs.WorkerTable) else _reusable_workflow_preview_rows(table.rows[:5]),
        "after": None if isinstance(output, workflow_large_inputs.WorkerTable) else _reusable_workflow_preview_rows(output.rows[:5], formula_values if not join else None),
        "steps": results,
        "formula_count": formula_count,
        "calculated_formula_count": calculated_formula_count,
        "uncalculated_formulas": uncalculated_formulas,
        "sheet_previews": sheet_previews,
        "join_input_previews": join_input_previews,
        "input_format": Path(spec.source_path).suffix.lower().lstrip("."),
        "sheet_name": spec.sheet_name,
        "join": join,
        "additional_joins": joins[1:],
        "quality_findings": findings,
        "output_manifest": manifest,
        "quality_blocked": bool(workflow_quality.blocking(findings)),
        "comparison": comparison,
        "output_comparison": output_comparison,
        "extra_columns": [column for column in table.columns if column not in {
            spec.column_mapping.get(expected, expected) for expected in record["expected_columns"]
        }],
    }


@app.post("/desktop/reusable-workflows/{workflow_id}/columns")
def reusable_workflow_columns(workflow_id: str, spec: ReusableWorkflowReviewSpec, request: Request):
    user = _reusable_workflow_user(request)
    _reusable_workflow_record(workflow_id, user)
    _, table = _reusable_workflow_input(spec.source_path, user, spec.sheet_name)
    return {"columns": table.columns}


@app.post("/desktop/reusable-workflows/{workflow_id}/sheets")
def reusable_workflow_sheets(workflow_id: str, spec: ReusableWorkflowReviewSpec, request: Request):
    user = _reusable_workflow_user(request)
    _reusable_workflow_record(workflow_id, user)
    _, sheets = _reusable_workflow_input(spec.source_path, user, sheets_only=True)
    return {"sheets": sheets}


@app.post("/desktop/reusable-workflows/{workflow_id}/run")
def run_reusable_workflow(workflow_id: str, spec: ReusableWorkflowRunSpec, request: Request):
    user = _reusable_workflow_user(request)
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm the reviewed run before continuing")
    try:
        review = jwt.decode(
            spec.review_token, _reusable_workflow_key(), algorithms=["HS256"],
            options={"require": ["sub", "workflow_id", "source_path", "sha256", "run_id", "column_mapping", "iat", "exp"]},
        )
    except jwt.InvalidTokenError as error:
        raise HTTPException(status_code=400, detail="Review expired or is invalid; review the file again") from error
    if review.get("sub") != str(user["id"]) or review.get("workflow_id") != workflow_id:
        raise HTTPException(status_code=404, detail="Review not found")
    run_id = review.get("run_id")
    source_path = review.get("source_path")
    mapping = review.get("column_mapping")
    sheet_name = review.get("sheet_name")
    join = review.get("join")
    additional_joins = review.get("additional_joins", [])
    if not isinstance(run_id, str) or not re.fullmatch(r"workflowrun_[0-9a-f]{32}", run_id) or not isinstance(source_path, str) or not isinstance(mapping, dict) or any(not isinstance(key, str) or not isinstance(value, str) for key, value in mapping.items()):
        raise HTTPException(status_code=400, detail="Invalid review")
    if sheet_name is not None and not isinstance(sheet_name, str):
        raise HTTPException(status_code=400, detail="Invalid reviewed worksheet")
    history_path = HISTORY_DIR / f"{run_id}.json"
    used_path = HISTORY_DIR / f"workflowused_{run_id.removeprefix('workflowrun_')}.json"
    if desktop_vault.exists(history_path) or desktop_vault.exists(used_path):
        raise HTTPException(status_code=409, detail="This review has already been used")
    record = _reusable_workflow_record(workflow_id, user)
    if record.get("status") != "approved":
        raise HTTPException(status_code=403, detail="The workflow version is not approved")
    schedule_id = review.get("automatic_schedule_id")
    allow_large_csv = False
    connection_lineage = None
    if schedule_id is not None:
        if not isinstance(schedule_id, str):
            raise HTTPException(status_code=400, detail="Invalid automatic schedule")
        _, schedule = _automatic_schedule_record(schedule_id, user)
        if schedule.get("state") != "running" or schedule.get("workflow_id") != workflow_id:
            raise HTTPException(status_code=409, detail="The automatic schedule is not running")
        connection_claim = review.get("automatic_connection")
        inflight = schedule.get("connection_inflight")
        if connection_claim is not None:
            queue_item = next((item for item in schedule.get("connection_queue", [])
                               if inflight and item.get("id") == inflight.get("queue_id")), None)
            if (not isinstance(connection_claim, dict) or queue_item is None
                    or connection_claim.get("queue_id") != queue_item["id"]
                    or connection_claim.get("connection_id") != queue_item["connection_id"]
                    or connection_claim.get("upstream_schedule_id") != queue_item["upstream_schedule_id"]
                    or connection_claim.get("upstream_run_id") != queue_item["upstream_run_id"]
                    or connection_claim.get("output_name") != queue_item.get("output_name")
                    or connection_claim.get("sha256") != queue_item.get("sha256")
                    or inflight.get("downstream_run_id") != run_id):
                raise HTTPException(status_code=409, detail="Connected-run lineage no longer matches the queued input")
            connection_lineage = {
                "connection_id": queue_item["connection_id"], "queue_id": queue_item["id"],
                "upstream_schedule_id": queue_item["upstream_schedule_id"],
                "upstream_run_id": queue_item["upstream_run_id"],
                "output_name": queue_item.get("output_name"),
                "output_sha256": queue_item["sha256"],
            }
        elif inflight:
            raise HTTPException(status_code=409, detail="This schedule is waiting for a connected input")
        elif schedule.get("connection_from"):
            raise HTTPException(status_code=409, detail="A connected schedule can only run from its verified queue")
        allow_large_csv = schedule.get("large_csv_inputs") is True
        if allow_large_csv:
            try:
                workflow_large_inputs.validate_workflow(record, schedule["inputs"])
            except strict_workflow.WorkflowValidationError as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
            if join is not None or additional_joins or Path(source_path).suffix.lower() not in {".csv", ".tsv"}:
                raise HTTPException(status_code=400, detail="Invalid large CSV schedule review")
    raw, table = _reusable_workflow_input(source_path, user, sheet_name, allow_large_csv=allow_large_csv)
    if hashlib.sha256(raw).hexdigest() != review.get("sha256"):
        raise HTTPException(status_code=409, detail="The input changed after review; review it again")
    if not isinstance(additional_joins, list) or (additional_joins and join is None):
        raise HTTPException(status_code=400, detail="Invalid reviewed joins")
    joins = ([join] if join is not None else []) + additional_joins
    right_tables = []
    budget = _WorkflowChainBudget()
    if joins:
        budget.add(table, len(raw), input_stage=True)
    for index, stage in enumerate(joins):
        if (not isinstance(stage, dict) or set(stage) not in (
                {"source_path", "left_key", "right_key", "join_type", "sha256"},
                {"source_path", "left_key", "right_key", "join_type", "sha256", "sheet_name"})
                or any(not isinstance(value, str) for value in stage.values())
                or Path(source_path).suffix.lower() not in {".csv", ".tsv", ".xlsx", ".json", ".parquet"}
                or Path(stage["source_path"]).suffix.lower() not in {".csv", ".tsv", ".xlsx", ".json", ".parquet"}):
            raise HTTPException(status_code=400, detail="Invalid reviewed join")
        right_raw, right_table = _reusable_workflow_input(stage["source_path"], user, stage.get("sheet_name"))
        budget.add(right_table, len(right_raw), input_stage=True)
        if Path(stage["source_path"]).suffix.lower() == ".xlsx":
            try:
                right_table = strict_workflow.text_table(right_table)
            except strict_workflow.WorkflowValidationError as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
        if hashlib.sha256(right_raw).hexdigest() != stage["sha256"]:
            raise HTTPException(status_code=409, detail=f"Join input {index + 2} changed after review; review it again")
        right_tables.append(right_table)
    run = {
        "id": run_id, "type": "reusable_workflow_run", "workflow_id": workflow_id,
        "workflow_name": record["name"], "workflow_version": record["version"],
        "workflow_family_id": record["family_id"],
        "input_name": Path(source_path).name, "input_sha256": review["sha256"],
        "column_mapping": mapping, "engine_version": "strict-xlsx-v1" if Path(source_path).suffix.lower() == ".xlsx" else "strict-csv-v1",
        "validation": {
            "coverage": "all_rows",
            "reviewed_at": datetime.fromtimestamp(review["iat"], timezone.utc).isoformat(),
            "extra_columns": [column for column in table.columns if column not in {
                mapping.get(expected, expected) for expected in record["expected_columns"]
            }],
        },
        "status": "running", "started_at": datetime.now(timezone.utc).isoformat(),
        "owner": {"user_id": str(user["id"])},
        "join": join,
        "additional_joins": additional_joins,
        "sheet_name": sheet_name,
        "formula_count": strict_workbook.count_formulas(raw) if Path(source_path).suffix.lower() == ".xlsx" else 0,
    }
    if connection_lineage:
        run["connection"] = connection_lineage
    if schedule_id is not None:
        run["automatic_schedule_id"] = schedule_id
        names = review.get("automatic_input_names")
        if names is not None:
            if not isinstance(names, list) or len(names) != len(joins) + 1 or any(
                    not isinstance(name, str) or not name or Path(name).name != name for name in names):
                raise HTTPException(status_code=400, detail="Invalid automatic input names")
            run["automatic_input_names"] = names
    _write_record(history_path, run)
    is_xlsx = Path(source_path).suffix.lower() == ".xlsx"
    graph = _checked_workflow_graph(record) if record.get("branch_graph") else None
    output_path = OUTPUTS_DIR / f"{run_id}{'.branchpack' if graph else '.xlsx' if is_xlsx and not joins else '.csv'}"
    try:
        if is_xlsx:
            strict_workbook.validate_xlsx_steps(record["steps"], raw)
        output, results = _reusable_workflow_preview(record, table, mapping)
        if allow_large_csv and not isinstance(output, workflow_large_inputs.WorkerTable):
            workflow_large_inputs.validate_output(output)
        workbook_content = None
        if is_xlsx:
            workbook_content, sheet_results, _ = _apply_workbook_sheets(
                raw, table, output, sheet_name, record.get("sheet_steps") or [],
            )
            results.extend(sheet_results)
            output = strict_workbook.read_xlsx(workbook_content, sheet_name)
        if is_xlsx and joins:
            output = strict_workflow.text_table(output)
        anchors = {"main": strict_workflow.text_table(output)} if graph else {}
        financial_findings = []
        for index, (stage, right_table) in enumerate(zip(joins, right_tables)):
            templates = _workflow_templates(record)
            input_workflow = templates[index].get("input_workflow") if templates else None
            if input_workflow:
                right_table, input_results = _reusable_workflow_preview(input_workflow, right_table, {})
                budget.add(right_table, len(strict_workflow.write_csv(right_table)))
                results.extend({**result, "input_index": index + 2} for result in input_results)
            if templates:
                financial_findings.extend(_financial_match_findings(record, index, output, right_table, templates[index]))
            if graph:
                anchors[f"input{index + 2}"] = strict_workflow.text_table(right_table)
            output, join_result = _reusable_workflow_join(output, right_table, stage, index)
            if graph:
                anchors[f"join{index + 1}"] = output
            budget.add(output, join_result["output_bytes"])
            results.append(join_result)
        if record.get("post_steps") and joins:
            output, post_results = strict_workflow.apply_steps(output, record["post_steps"])
            budget.add(output, len(strict_workflow.write_csv(output)))
            results.extend(post_results)
        content = (output.content if isinstance(output, workflow_large_inputs.WorkerTable)
                   else workbook_content if is_xlsx and not joins else strict_workflow.write_csv(output))
        findings = financial_findings + _quality_findings(record, output, workbook_content, sheet_name)
        manifest = None
        if graph:
            anchors["result"] = strict_workflow.text_table(output)
            graph_outputs, graph_results = workflow_graph.execute(graph, anchors, budget)
            results.extend(graph_results)
            manifest = []
            for entry in graph["outputs"]:
                branch = graph_outputs[entry["name"]]
                branch_findings = [{**finding, "output_name": entry["name"]}
                                   for finding in workflow_quality.evaluate_rules(entry["rules"], branch)]
                findings.extend(branch_findings)
                manifest.append({"name": entry["name"], "node": entry["node"], "columns": branch.columns,
                                 "rows": len(branch.rows), "quality_findings": branch_findings})
        blocked = workflow_quality.blocking(findings)
        if blocked and spec.accept_quality_failures:
            run["quality_override"] = {"accepted_at": datetime.now(timezone.utc).isoformat(), "failed_rules": len(blocked)}
        elif blocked:
            run.update({
                "status": "blocked", "finished_at": datetime.now(timezone.utc).isoformat(),
                "input_rows": len(table.rows), "output_rows": len(output.rows),
                "output_columns": output.columns, "quality_findings": findings,
                "error": "Stopped by data-quality rules; no output was created. You can review again and choose to run anyway",
            })
            _write_record(history_path, run)
            return JSONResponse(status_code=422, content={
                "detail": "Stopped by data-quality rules; no output was created. Review again and choose to run anyway if you accept the failures.",
                "quality_findings": findings, "run": run,
            })
        if is_xlsx and not joins and not graph:
            run["formula_count"], run["calculated_formula_count"], _, _ = strict_workbook.formula_cache_details(content, sheet_name)
        if graph:
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for name, branch in graph_outputs.items():
                    archive.writestr(f"{name}.csv", strict_workflow.write_csv(branch))
            content = buffer.getvalue()
        desktop_vault.write_encrypted_bytes(output_path, content)
        if not graph:
            _write_file_owner(output_path, user)
        run.update({
            "status": "completed", "finished_at": datetime.now(timezone.utc).isoformat(),
            "input_rows": len(table.rows), "output_rows": len(output.rows),
            "steps": results,
            "output_columns": output.columns, "quality_findings": findings,
            "output_sha256": hashlib.sha256(content).hexdigest(),
        })
        if graph:
            run["output_manifest"] = manifest
        else:
            run["output_path"] = str(output_path)
        previous_run = _previous_family_run(record, user, run_id)
        if previous_run and graph:
            output_comparison = _compare_named_outputs(previous_run, manifest)
            if output_comparison:
                run["output_comparison"] = output_comparison
        elif previous_run and not previous_run.get("output_manifest"):
            run["comparison"] = {
                **workflow_quality.compare_runs(previous_run, run),
                "previous_run_id": previous_run["id"], "previous_finished_at": previous_run.get("finished_at"),
            }
        _write_record(history_path, run)
    except Exception as error:
        logger.exception("Reusable workflow run failed")
        try:
            desktop_vault.delete(output_path)
            desktop_vault.delete(output_path.with_name(output_path.name + ".meta.json"))
        except (OSError, desktop_vault.DesktopVaultError):
            logger.exception("Could not remove incomplete workflow output")
        run.update({"status": "failed", "finished_at": datetime.now(timezone.utc).isoformat(), "error": "Workflow processing failed"})
        _write_record(history_path, run)
        raise HTTPException(status_code=500, detail="Workflow processing failed; see run history") from error
    return {"run": run}


@app.get("/desktop/reusable-workflows/history/{run_id}/outputs/{name}")
def download_reusable_workflow_output(run_id: str, name: str, request: Request):
    data = _read_reusable_workflow_output(run_id, name, request)
    return Response(content=data, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}.csv"', "Cache-Control": "no-store"})


def _read_reusable_workflow_output(run_id: str, name: str, request: Request):
    user = _reusable_workflow_user(request)
    if not re.fullmatch(r"workflowrun_[0-9a-f]{32}", run_id):
        raise HTTPException(status_code=404, detail="Run not found")
    _, run = _owned_record(HISTORY_DIR, run_id, user)
    if run.get("type") != "reusable_workflow_run" or run.get("status") != "completed":
        raise HTTPException(status_code=404, detail="Output not found")
    if not any(item.get("name") == name for item in run.get("output_manifest") or []):
        raise HTTPException(status_code=404, detail="Output not found")
    try:
        bundle = desktop_vault.read_bytes(OUTPUTS_DIR / f"{run_id}.branchpack")
        with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
            data = archive.read(f"{name}.csv")
    except (OSError, KeyError, zipfile.BadZipFile, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not read protected workflow output")
        raise HTTPException(status_code=500, detail="Could not read protected workflow output") from error
    return data


def _tracked_workflow_delivery(folder, filename, data, identity, user):
    if workflow_schedule_files.folder_identity(folder) != identity:
        raise workflow_schedule_files.ScheduleFileError("The destination folder has changed. Choose and authorize it again.")
    cleanup_id = f"workflowcleanup_{uuid4().hex}"
    temporary_name = f".falconbroom-{uuid4().hex}.tmp"
    marker = HISTORY_DIR / f"{cleanup_id}.json"
    _write_record(marker, {
        "id": cleanup_id, "type": "workflow_delivery_cleanup", "owner": {"user_id": str(user["id"])},
        "folder": folder, "folder_identity": identity, "temporary_name": temporary_name,
        "created_at": datetime.now(timezone.utc).isoformat(),
    })
    result = workflow_schedule_files.deliver(folder, filename, data, identity, temporary_name)
    desktop_vault.delete(marker)
    return result


class _DigestWriter:
    def __init__(self):
        self.digest = hashlib.sha256()

    def write(self, data):
        self.digest.update(data)
        return len(data)


def _queue_local_helper_delivery(record, user, filename, *, source_path=None, data=None, run_id):
    helper = record.get("local_helper")
    destination = helper.get("delivery_folder") if isinstance(helper, dict) else None
    if not isinstance(destination, dict) or not destination.get("id"):
        raise workflow_schedule_files.ScheduleFileError("A paired local delivery folder is not configured.")
    if (not isinstance(filename, str) or not filename or len(filename) > 255
            or any(char in filename for char in "\x00/\\:")):
        raise workflow_schedule_files.ScheduleFileError("The local delivery filename is invalid.")
    queue = record.setdefault("helper_delivery_queue", [])
    if len(queue) >= 1000:
        raise workflow_schedule_files.ScheduleFileError("The local-helper delivery queue is full.")

    delivery_id = uuid4().hex
    generated = data is not None
    if generated:
        artifact_path = OUTPUTS_DIR / f"workflowdelivery_{delivery_id}.bin"
        desktop_vault.write_encrypted_bytes(artifact_path, data)
        digest = hashlib.sha256(data).hexdigest()
    else:
        artifact_path = _require_owned_file(str(source_path), user, (OUTPUTS_DIR,))
        writer = _DigestWriter()
        desktop_vault.copy_plaintext_to(artifact_path, writer)
        digest = writer.digest.hexdigest()
    queue.append({
        "id": delivery_id, "run_id": run_id, "filename": filename,
        "path": str(artifact_path), "generated": generated, "sha256": digest,
        "created_at": datetime.now(timezone.utc).isoformat(),
    })
    return filename


@app.post("/desktop/reusable-workflows/cleanup/inspect")
def inspect_workflow_cleanup(request: Request):
    user = _reusable_workflow_user(request)
    candidates = []
    windows = workflow_schedule_files.workflow_delivery_windows
    for path in _record_files(HISTORY_DIR, "workflowcleanup_*.json"):
        record = _read_record(path)
        if record.get("type") != "workflow_delivery_cleanup" or not _record_is_owned(record, user):
            continue
        item = {"id": record["id"], "kind": "delivery", "folder": record["folder"], "name": record["temporary_name"],
                "created_at": record["created_at"]}
        try:
            item["file_identity"] = windows.temporary_identity(
                record["folder"], record["folder_identity"], record["temporary_name"])
            item["state"] = "available"
        except windows.TemporaryNotFound:
            item["file_identity"] = None
            item["state"] = "missing"
        except windows.DeliveryError as error:
            item["state"] = "unavailable"
            item["error"] = str(error)
        candidates.append(item)
    for path in _record_files(HISTORY_DIR, "workflowrun_*.json"):
        run = _read_record(path)
        run_id = run.get("id", "")
        if (run.get("type") != "reusable_workflow_run" or run.get("status") not in {"running", "failed"}
                or not _record_is_owned(run, user) or not re.fullmatch(r"workflowrun_[0-9a-f]{32}", run_id)):
            continue
        bundle = desktop_vault.encrypted_path(OUTPUTS_DIR / f"{run_id}.branchpack")
        if not bundle.exists():
            continue
        folder = str(bundle.parent.absolute())
        item = {"id": run_id, "kind": "bundle", "folder": folder, "name": bundle.name,
                "created_at": run.get("started_at")}
        try:
            item["folder_identity"] = windows.folder_identity(folder)
            item["file_identity"] = windows.temporary_identity(folder, item["folder_identity"], bundle.name)
            item["state"] = "available"
        except windows.DeliveryError as error:
            item["state"] = "unavailable"
            item["error"] = str(error)
        candidates.append(item)
    return {"candidates": candidates}


@app.post("/desktop/reusable-workflows/cleanup/remove")
def remove_workflow_cleanup(spec: ReusableWorkflowCleanupSpec, request: Request):
    user = _reusable_workflow_user(request)
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm removal after reviewing the temporary file")
    if re.fullmatch(r"workflowrun_[0-9a-f]{32}", spec.cleanup_id):
        _, run = _owned_record(HISTORY_DIR, spec.cleanup_id, user)
        if run.get("type") != "reusable_workflow_run" or run.get("status") not in {"running", "failed"}:
            raise HTTPException(status_code=409, detail="This run is no longer eligible for cleanup")
        if not spec.folder_identity or not spec.file_identity:
            raise HTTPException(status_code=400, detail="Review the bundle before removing it")
        bundle = desktop_vault.encrypted_path(OUTPUTS_DIR / f"{spec.cleanup_id}.branchpack")
        try:
            workflow_schedule_files.workflow_delivery_windows.temporary_identity(
                str(bundle.parent.absolute()), spec.folder_identity, bundle.name, spec.file_identity, remove=True)
        except workflow_schedule_files.workflow_delivery_windows.DeliveryError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {"removed": True}
    if not re.fullmatch(r"workflowcleanup_[0-9a-f]{32}", spec.cleanup_id):
        raise HTTPException(status_code=404, detail="Cleanup record not found")
    path, record = _owned_record(HISTORY_DIR, spec.cleanup_id, user)
    if record.get("type") != "workflow_delivery_cleanup":
        raise HTTPException(status_code=404, detail="Cleanup record not found")
    windows = workflow_schedule_files.workflow_delivery_windows
    try:
        if spec.file_identity is None:
            try:
                windows.temporary_identity(record["folder"], record["folder_identity"], record["temporary_name"])
            except windows.TemporaryNotFound:
                pass
            else:
                raise HTTPException(status_code=409, detail="The temporary file appeared since review; review again")
        else:
            windows.temporary_identity(record["folder"], record["folder_identity"], record["temporary_name"],
                                       spec.file_identity, remove=True)
        desktop_vault.delete(path)
    except windows.DeliveryError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not remove workflow cleanup record")
        raise HTTPException(status_code=500, detail="Cleanup could not be completed") from error
    return {"removed": True}


@app.post("/desktop/reusable-workflows/history/{run_id}/deliver-local")
def deliver_reusable_workflow_output(run_id: str, spec: ReusableWorkflowLocalDeliverySpec, request: Request):
    user = _reusable_workflow_user(request)
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm the unencrypted local copy")
    if not re.fullmatch(r"workflowrun_[0-9a-f]{32}", run_id):
        raise HTTPException(status_code=404, detail="Run not found")
    _, run = _owned_record(HISTORY_DIR, run_id, user)
    source_path = run.get("output_path")
    if (run.get("type") != "reusable_workflow_run" or run.get("status") != "completed"
            or not isinstance(source_path, str) or Path(source_path).suffix.lower() not in {".csv", ".xlsx"}):
        raise HTTPException(status_code=404, detail="Output not found")
    source = _require_owned_file(source_path, user, (OUTPUTS_DIR,))
    try:
        data = desktop_vault.read_bytes(source)
        path = _tracked_workflow_delivery(
            spec.output_folder, f"{run_id}{source.suffix.lower()}", data, spec.output_folder_identity, user,
        )
    except workflow_schedule_files.ScheduleFileError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not complete workflow local delivery")
        raise HTTPException(status_code=500, detail="Could not complete local delivery; inspect the destination and cleanup records") from error
    return {"path": path}


def _automatic_schedule_record(schedule_id: str, user: dict):
    if not re.fullmatch(r"workflowauto_[0-9a-f]{32}", schedule_id):
        raise HTTPException(status_code=404, detail="Automatic schedule not found")
    path, record = _owned_record(RECIPES_DIR, schedule_id, user)
    if record.get("type") != "reusable_workflow_automatic_schedule":
        raise HTTPException(status_code=404, detail="Automatic schedule not found")
    return path, record


def _local_helper_record(device_id: str):
    if not re.fullmatch(r"localhelper_[0-9a-f]{32}", device_id):
        raise HTTPException(status_code=404, detail="Local helper not found")
    path = RECIPES_DIR / f"{device_id}.json"
    try:
        record = _read_record(path)
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail="Local helper not found") from error
    if record.get("type") != "local_folder_helper":
        raise HTTPException(status_code=404, detail="Local helper not found")
    return path, record


def _local_helper_credentials(request: Request):
    authorization = request.headers.get("authorization", "")
    scheme, _, credential = authorization.partition(" ")
    prefix, separator, remainder = credential.partition(".")
    device_id, separator2, secret = remainder.partition(".")
    if (scheme.lower() != "bearer" or prefix != "fbh1" or not separator or not separator2
            or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}", secret)
            or not re.fullmatch(r"localhelper_[0-9a-f]{32}", device_id)):
        raise HTTPException(status_code=401, detail="Local helper authorization required")
    digest = hashlib.sha256(secret.encode("ascii")).hexdigest()
    return device_id, digest


def _local_helper_cleanup_request(device_id: str):
    if not re.fullmatch(r"localhelper_[0-9a-f]{32}", device_id):
        raise HTTPException(status_code=401, detail="Local helper authorization required")
    path = account_deletion_gate.helper_cleanup_directory() / f"{device_id}.json"
    if path.is_symlink():
        raise HTTPException(status_code=503, detail="Local helper cleanup request is unavailable")
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return path, None
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise HTTPException(status_code=503, detail="Local helper cleanup request is unreadable") from error
    if (
        not isinstance(record, dict)
        or record.get("device_id") != device_id
        or not isinstance(record.get("user_id"), str)
        or not _is_uuid(record["user_id"])
        or not isinstance(record.get("request_id"), str)
        or not _is_uuid(record["request_id"])
        or not isinstance(record.get("token_hash"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", record["token_hash"])
        or not isinstance(record.get("expires_at"), (int, float))
    ):
        raise HTTPException(status_code=503, detail="Local helper cleanup request is invalid")
    return path, record


def _local_helper_auth(request: Request):
    if not desktop_vault.is_cloud_enabled() or _is_local_desktop_mode():
        raise HTTPException(status_code=404, detail="Local folder helpers require the cloud account service")
    device_id, digest = _local_helper_credentials(request)
    path, record = _local_helper_record(device_id)
    if not secrets.compare_digest(digest, record.get("token_hash", "")):
        raise HTTPException(status_code=401, detail="Local helper authorization required")
    owner = record.get("owner")
    if not isinstance(owner, dict) or not owner.get("user_id"):
        raise HTTPException(status_code=401, detail="Local helper account is unavailable")
    return path, record, {"id": str(owner["user_id"])}


def _queue_local_helper_cleanup(user_id: str) -> int:
    request_dir = account_deletion_gate.helper_cleanup_directory()
    queued = 0
    for device_path in _record_files(RECIPES_DIR, "localhelper_*.json"):
        device_id = device_path.stem
        if not re.fullmatch(r"localhelper_[0-9a-f]{32}", device_id):
            continue
        record = _read_record(device_path)
        owner = record.get("owner")
        if (
            record.get("type") != "local_folder_helper"
            or not isinstance(owner, dict)
            or str(owner.get("user_id") or "") != str(user_id)
        ):
            continue
        token_hash = record.get("token_hash")
        if not isinstance(token_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", token_hash):
            raise ValueError("Paired helper authorization metadata is invalid")
        request_path = request_dir / f"{device_id}.json"
        if request_path.is_symlink():
            raise ValueError("Paired helper cleanup request is redirected")
        existing = None
        try:
            existing = json.loads(request_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            pass
        if existing is not None:
            if (
                not isinstance(existing, dict)
                or existing.get("device_id") != device_id
                or existing.get("user_id") != str(user_id)
                or not secrets.compare_digest(str(existing.get("token_hash") or ""), token_hash)
            ):
                raise ValueError("A conflicting paired helper cleanup request exists")
            queued += 1
            continue
        payload = {
            "device_id": device_id,
            "user_id": str(user_id),
            "request_id": str(uuid4()),
            "token_hash": token_hash,
            "expires_at": time.time() + 30 * 24 * 60 * 60,
        }
        temporary = request_path.with_name(f".{request_path.name}.{uuid4().hex}.tmp")
        try:
            with temporary.open("x", encoding="utf-8") as stream:
                json.dump(payload, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, request_path)
        finally:
            temporary.unlink(missing_ok=True)
        queued += 1
    return queued


def _purge_expired_local_helper_cleanup_requests(now: Optional[float] = None) -> int:
    current_time = time.time() if now is None else now
    request_dir = account_deletion_gate.helper_cleanup_directory()
    removed = 0
    for path in request_dir.iterdir():
        match = re.fullmatch(r"(localhelper_[0-9a-f]{32})\.json", path.name)
        if not match:
            continue
        if path.is_symlink():
            raise RuntimeError("Local helper cleanup request is redirected")
        try:
            request_path, record = _local_helper_cleanup_request(match.group(1))
        except HTTPException:
            logger.warning("An invalid local helper cleanup request was retained for review")
            continue
        if record is not None and record["expires_at"] <= current_time:
            request_path.unlink(missing_ok=True)
            removed += 1
    return removed


@app.post("/desktop/local-folder-helper/pair")
def pair_local_folder_helper(spec: LocalFolderHelperPairSpec, request: Request):
    if not desktop_vault.is_cloud_enabled() or _is_local_desktop_mode():
        raise HTTPException(status_code=404, detail="Local folder helpers require the cloud account service")
    user = _reusable_workflow_user(request)
    name = spec.device_name.strip()
    if not name or len(name) > 100:
        raise HTTPException(status_code=400, detail="Enter a device name of at most 100 characters")
    account_devices = [
        path for path in _record_files(RECIPES_DIR, "localhelper_*.json")
        if _record_is_owned(_read_record(path), user)
    ]
    if len(account_devices) >= 10:
        raise HTTPException(status_code=429, detail="This account already has the maximum number of paired helpers")
    device_id = f"localhelper_{uuid4().hex}"
    secret = secrets.token_urlsafe(32)
    record = {
        "id": device_id, "type": "local_folder_helper",
        "owner": {"user_id": str(user["id"])}, "device_name": name,
        "token_hash": hashlib.sha256(secret.encode("ascii")).hexdigest(),
        "files": [], "folders": [], "sqlite_databases": [], "delivery_folders": [],
        "created_at": datetime.now(timezone.utc).isoformat(),
        "last_seen_at": None,
    }
    try:
        _write_record(RECIPES_DIR / f"{device_id}.json", record)
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not save the local helper pairing")
        raise HTTPException(status_code=500, detail="Could not securely pair this local helper") from error
    return {"device_id": device_id, "device_token": f"fbh1.{device_id}.{secret}"}


@app.get("/desktop/local-folder-helper/deletion")
def local_helper_deletion_request(request: Request):
    if not desktop_vault.is_cloud_enabled() or _is_local_desktop_mode():
        raise HTTPException(status_code=404, detail="Local folder helpers require the cloud account service")
    device_id, digest = _local_helper_credentials(request)
    request_path, cleanup = _local_helper_cleanup_request(device_id)
    if cleanup is not None:
        if not secrets.compare_digest(digest, cleanup["token_hash"]):
            raise HTTPException(status_code=401, detail="Local helper authorization required")
        if cleanup["expires_at"] <= time.time():
            request_path.unlink(missing_ok=True)
            cleanup = None
        else:
            return {"required": True, "request_id": cleanup["request_id"]}
    _, record = _local_helper_record(device_id)
    if not secrets.compare_digest(digest, record.get("token_hash", "")):
        raise HTTPException(status_code=401, detail="Local helper authorization required")
    return {"required": False}


@app.post("/desktop/local-folder-helper/deletion/ack")
def acknowledge_local_helper_deletion(spec: LocalHelperDeletionAckSpec, request: Request):
    if not desktop_vault.is_cloud_enabled() or _is_local_desktop_mode():
        raise HTTPException(status_code=404, detail="Local folder helpers require the cloud account service")
    device_id, digest = _local_helper_credentials(request)
    request_path, cleanup = _local_helper_cleanup_request(device_id)
    if (
        not _is_uuid(spec.request_id)
        or cleanup is None
        or cleanup["expires_at"] <= time.time()
        or cleanup["request_id"] != spec.request_id
        or not secrets.compare_digest(digest, cleanup["token_hash"])
    ):
        raise HTTPException(status_code=404, detail="Local helper cleanup request not found")
    request_path.unlink()
    return {"acknowledged": True}


@app.get("/desktop/local-folder-helper/devices")
def list_local_folder_helpers(request: Request):
    user = _reusable_workflow_user(request)
    devices = []
    for path in _record_files(RECIPES_DIR, "localhelper_*.json"):
        record = _read_record(path)
        if record.get("type") == "local_folder_helper" and _record_is_owned(record, user):
            devices.append({
                "id": record["id"], "name": record.get("device_name", "Local helper"),
                "created_at": record.get("created_at"), "last_seen_at": record.get("last_seen_at"),
                "folders": record.get("folders", []),
                "delivery_folders": record.get("delivery_folders", []),
            })
    return {"devices": sorted(devices, key=lambda item: item["created_at"] or "")}


@app.post("/desktop/local-folder-helper/devices/{device_id}/revoke")
def revoke_local_folder_helper(device_id: str, request: Request):
    user = _reusable_workflow_user(request)
    device_path, device = _local_helper_record(device_id)
    if not _record_is_owned(device, user):
        raise HTTPException(status_code=404, detail="Local helper not found")
    with _automatic_tick_guard(blocking=True):
        for schedule_path in _record_files(RECIPES_DIR, "workflowauto_*.json"):
            schedule = _read_record(schedule_path)
            helper = schedule.get("local_helper")
            if (schedule.get("type") == "reusable_workflow_automatic_schedule"
                    and _record_is_owned(schedule, user)
                    and isinstance(helper, dict) and helper.get("device_id") == device_id):
                schedule["state"] = "paused"
                schedule["last_result"] = {
                    "status": "local_helper_unpaired", "at": datetime.now(timezone.utc).isoformat(),
                    "message": "The paired local helper was revoked. Create a new schedule after pairing another helper.",
                }
                _write_record(schedule_path, schedule)
        _delete_record(device_path)
    return {"revoked": True}


@app.put("/desktop/local-folder-helper/folders")
def register_local_helper_folders(spec: LocalFolderHelperFoldersSpec, request: Request):
    path, record, _ = _local_helper_auth(request)
    if len(spec.folders) > 1000:
        raise HTTPException(status_code=413, detail="Too many local helper folders")
    folders = []
    seen = set()
    for folder in spec.folders:
        folder_id = folder.get("id", "")
        name = folder.get("name", "").strip()
        if (not re.fullmatch(r"[0-9a-f]{32}", folder_id) or not name or len(name) > 200
                or folder_id in seen):
            raise HTTPException(status_code=400, detail="Invalid local helper folder registration")
        seen.add(folder_id)
        folders.append({"id": folder_id, "name": name})
    record["folders"] = folders
    record["last_seen_at"] = datetime.now(timezone.utc).isoformat()
    _write_record(path, record)
    return {"folders": folders}


@app.put("/desktop/local-folder-helper/files")
def register_local_helper_files(spec: LocalFolderHelperFilesSpec, request: Request):
    path, record, _ = _local_helper_auth(request)
    if len(spec.files) > 1000:
        raise HTTPException(status_code=413, detail="Too many local helper files")
    files = []
    seen = set()
    for item in spec.files:
        file_id = item.get("id", "")
        name = item.get("name", "").strip()
        if (not re.fullmatch(r"[0-9a-f]{32}", file_id) or not name or len(name) > 255
                or any(char in name for char in "\x00/\\") or file_id in seen):
            raise HTTPException(status_code=400, detail="Invalid local helper file registration")
        seen.add(file_id)
        files.append({"id": file_id, "name": name})
    record["files"] = files
    record["last_seen_at"] = datetime.now(timezone.utc).isoformat()
    _write_record(path, record)
    return {"files": files}


@app.put("/desktop/local-folder-helper/sqlite-databases")
def register_local_helper_sqlite_databases(
    spec: LocalFolderHelperSQLiteDatabasesSpec, request: Request,
):
    path, record, _ = _local_helper_auth(request)
    if len(spec.databases) > 100:
        raise HTTPException(status_code=413, detail="Too many local helper SQLite databases")
    databases = []
    seen = set()
    for database in spec.databases:
        database_id = database.get("id", "")
        name = database.get("name", "").strip()
        if (not re.fullmatch(r"[0-9a-f]{32}", database_id) or not name or len(name) > 200
                or database_id in seen):
            raise HTTPException(status_code=400, detail="Invalid local helper SQLite registration")
        seen.add(database_id)
        databases.append({"id": database_id, "name": name})
    record["sqlite_databases"] = databases
    record["last_seen_at"] = datetime.now(timezone.utc).isoformat()
    _write_record(path, record)
    return {"databases": databases}


@app.put("/desktop/local-folder-helper/delivery-folders")
def register_local_helper_delivery_folders(
    spec: LocalFolderHelperDeliveryFoldersSpec, request: Request,
):
    path, record, _ = _local_helper_auth(request)
    if len(spec.folders) > 1000:
        raise HTTPException(status_code=413, detail="Too many local helper delivery folders")
    folders = []
    seen = set()
    for folder in spec.folders:
        folder_id = folder.get("id", "")
        name = folder.get("name", "").strip()
        if (not re.fullmatch(r"[0-9a-f]{32}", folder_id) or not name or len(name) > 200
                or folder_id in seen):
            raise HTTPException(status_code=400, detail="Invalid local helper delivery-folder registration")
        seen.add(folder_id)
        folders.append({"id": folder_id, "name": name})
    record["delivery_folders"] = folders
    record["last_seen_at"] = datetime.now(timezone.utc).isoformat()
    _write_record(path, record)
    return {"folders": folders}


@app.delete("/desktop/local-folder-helper/folders/{folder_id}")
def remove_local_helper_folder(folder_id: str, request: Request):
    if not re.fullmatch(r"[0-9a-f]{32}", folder_id):
        raise HTTPException(status_code=404, detail="Local helper folder not found")
    try:
        with _automatic_tick_guard():
            device_path, device, user = _local_helper_auth(request)
            if not any(folder.get("id") == folder_id for folder in device.get("folders", [])):
                raise HTTPException(status_code=404, detail="Local helper folder not found")
            device["folders"] = [
                folder for folder in device.get("folders", []) if folder.get("id") != folder_id
            ]
            device["last_seen_at"] = datetime.now(timezone.utc).isoformat()
            _write_record(device_path, device)
            paused_schedules = []
            for schedule_path in _record_files(RECIPES_DIR, "workflowauto_*.json"):
                schedule = _read_record(schedule_path)
                helper = schedule.get("local_helper")
                if (schedule.get("type") != "reusable_workflow_automatic_schedule"
                        or not _record_is_owned(schedule, user)
                        or not isinstance(helper, dict)
                        or helper.get("device_id") != device["id"]
                        or not any(source.get("folder_id") == folder_id
                                   for source in helper.get("sources", []))):
                    continue
                schedule["state"] = "paused"
                schedule["last_result"] = {
                    "status": "local_helper_folder_removed",
                    "at": datetime.now(timezone.utc).isoformat(),
                    "message": "A monitored folder was removed. Review the schedule and its queued inputs before resuming.",
                }
                _write_record(schedule_path, schedule)
                paused_schedules.append(schedule["id"])
            return {"removed": True, "paused_schedules": paused_schedules}
    except AutomaticScheduleBusy as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.delete("/desktop/local-folder-helper/files/{file_id}")
def remove_local_helper_file(file_id: str, request: Request):
    if not re.fullmatch(r"[0-9a-f]{32}", file_id):
        raise HTTPException(status_code=404, detail="Local helper file not found")
    try:
        with _automatic_tick_guard():
            device_path, device, user = _local_helper_auth(request)
            if not any(item.get("id") == file_id for item in device.get("files", [])):
                raise HTTPException(status_code=404, detail="Local helper file not found")
            device["files"] = [
                item for item in device["files"] if item.get("id") != file_id
            ]
            device["last_seen_at"] = datetime.now(timezone.utc).isoformat()
            _write_record(device_path, device)
            paused_schedules = []
            for schedule_path in _record_files(RECIPES_DIR, "workflowauto_*.json"):
                schedule = _read_record(schedule_path)
                helper = schedule.get("local_helper")
                if (schedule.get("type") != "reusable_workflow_automatic_schedule"
                        or not _record_is_owned(schedule, user)
                        or not isinstance(helper, dict)
                        or helper.get("device_id") != device["id"]
                        or not any(source.get("file_id") == file_id
                                   for source in helper.get("sources", []))):
                    continue
                schedule["state"] = "paused"
                schedule["last_result"] = {
                    "status": "local_helper_file_removed",
                    "at": datetime.now(timezone.utc).isoformat(),
                    "message": "A monitored local file was removed. Review the schedule and queued inputs before resuming.",
                }
                _write_record(schedule_path, schedule)
                paused_schedules.append(schedule["id"])
            return {"removed": True, "paused_schedules": paused_schedules}
    except AutomaticScheduleBusy as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.delete("/desktop/local-folder-helper/sqlite-databases/{database_id}")
def remove_local_helper_sqlite_database(database_id: str, request: Request):
    if not re.fullmatch(r"[0-9a-f]{32}", database_id):
        raise HTTPException(status_code=404, detail="Local helper SQLite database not found")
    try:
        with _automatic_tick_guard():
            device_path, device, user = _local_helper_auth(request)
            if not any(item.get("id") == database_id
                       for item in device.get("sqlite_databases", [])):
                raise HTTPException(status_code=404, detail="Local helper SQLite database not found")
            device["sqlite_databases"] = [
                item for item in device["sqlite_databases"] if item.get("id") != database_id
            ]
            device["last_seen_at"] = datetime.now(timezone.utc).isoformat()
            _write_record(device_path, device)
            paused_schedules = []
            for schedule_path in _record_files(RECIPES_DIR, "workflowauto_*.json"):
                schedule = _read_record(schedule_path)
                helper = schedule.get("local_helper")
                if (schedule.get("type") != "reusable_workflow_automatic_schedule"
                        or not _record_is_owned(schedule, user)
                        or not isinstance(helper, dict)
                        or helper.get("device_id") != device["id"]
                        or not any(source.get("database_id") == database_id
                                   for source in helper.get("sources", []))):
                    continue
                schedule["state"] = "paused"
                schedule["last_result"] = {
                    "status": "local_helper_database_removed",
                    "at": datetime.now(timezone.utc).isoformat(),
                    "message": "A monitored SQLite database was removed. Review the schedule and queued inputs before resuming.",
                }
                _write_record(schedule_path, schedule)
                paused_schedules.append(schedule["id"])
            return {"removed": True, "paused_schedules": paused_schedules}
    except AutomaticScheduleBusy as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.delete("/desktop/local-folder-helper/delivery-folders/{folder_id}")
def remove_local_helper_delivery_folder(folder_id: str, request: Request):
    if not re.fullmatch(r"[0-9a-f]{32}", folder_id):
        raise HTTPException(status_code=404, detail="Local helper delivery folder not found")
    try:
        with _automatic_tick_guard():
            device_path, device, user = _local_helper_auth(request)
            if not any(item.get("id") == folder_id for item in device.get("delivery_folders", [])):
                raise HTTPException(status_code=404, detail="Local helper delivery folder not found")
            device["delivery_folders"] = [
                item for item in device.get("delivery_folders", [])
                if item.get("id") != folder_id
            ]
            device["last_seen_at"] = datetime.now(timezone.utc).isoformat()
            _write_record(device_path, device)
            paused = []
            for schedule_path in _record_files(RECIPES_DIR, "workflowauto_*.json"):
                schedule = _read_record(schedule_path)
                helper = schedule.get("local_helper")
                destination = helper.get("delivery_folder") if isinstance(helper, dict) else None
                if (schedule.get("type") != "reusable_workflow_automatic_schedule"
                        or not _record_is_owned(schedule, user)
                        or not isinstance(helper, dict)
                        or helper.get("device_id") != device["id"]
                        or not isinstance(destination, dict)
                        or destination.get("id") != folder_id):
                    continue
                schedule["state"] = "paused"
                schedule["last_result"] = {
                    "status": "local_helper_delivery_folder_removed",
                    "at": datetime.now(timezone.utc).isoformat(),
                    "message": "The scheduled output folder was removed. Review queued deliveries and create a schedule with a registered destination.",
                }
                _write_record(schedule_path, schedule)
                paused.append(schedule["id"])
            return {"removed": True, "paused_schedules": paused}
    except AutomaticScheduleBusy as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.get("/desktop/local-folder-helper/schedules")
def list_local_helper_schedules(request: Request):
    device_path, device, user = _local_helper_auth(request)
    device["last_seen_at"] = datetime.now(timezone.utc).isoformat()
    _write_record(device_path, device)
    device_id = device["id"]
    schedules = []
    for record in _automatic_schedules(user):
        helper = record.get("local_helper")
        if isinstance(helper, dict) and helper.get("device_id") == device_id:
            schedules.append({
                "id": record["id"], "state": record["state"],
                "sources": helper.get("sources", []),
                "large_csv_inputs": record.get("large_csv_inputs") is True,
                "queued": len(record.get("helper_queue", [])),
                "last_result": record.get("last_result"),
                "freshness_alert": record.get("freshness_alert"),
                "windows_notifications": record.get("windows_notifications") is True,
                "delivery_folder": helper.get("delivery_folder"),
                "deliveries": [
                    {"id": item["id"], "filename": item["filename"], "sha256": item["sha256"]}
                    for item in record.get("helper_delivery_queue", [])
                ],
            })
    return {"schedules": schedules}


@app.get("/desktop/local-folder-helper/schedules/{schedule_id}/deliveries/{delivery_id}")
def download_local_helper_delivery(schedule_id: str, delivery_id: str, request: Request):
    _, device, user = _local_helper_auth(request)
    _, schedule = _automatic_schedule_record(schedule_id, user)
    helper = schedule.get("local_helper")
    if (not isinstance(helper, dict) or helper.get("device_id") != device["id"]
            or not isinstance(helper.get("delivery_folder"), dict)):
        raise HTTPException(status_code=404, detail="Local-helper delivery not found")
    delivery = next(
        (item for item in schedule.get("helper_delivery_queue", [])
         if item.get("id") == delivery_id),
        None,
    )
    if not delivery:
        raise HTTPException(status_code=404, detail="Local-helper delivery not found")
    artifact_path = Path(delivery.get("path", ""))
    if delivery.get("generated"):
        if (
            artifact_path.parent.resolve() != OUTPUTS_DIR.resolve()
            or not re.fullmatch(r"workflowdelivery_[0-9a-f]{32}\.bin", artifact_path.name)
        ):
            raise HTTPException(status_code=404, detail="Local-helper delivery not found")
    else:
        artifact_path = _require_owned_file(str(artifact_path), user, (OUTPUTS_DIR,))
    if not desktop_vault.exists(artifact_path):
        raise HTTPException(status_code=404, detail="Local-helper delivery output is unavailable")
    try:
        stream, key, length, scratch, lock = desktop_vault.verified_download_snapshot(artifact_path)
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not stream a local-helper delivery")
        raise HTTPException(status_code=500, detail="Could not read the scheduled delivery output") from error
    closed = False

    def cleanup():
        nonlocal closed
        if not closed:
            closed = True
            stream.close()
            desktop_vault.release_scratch(scratch, lock)

    async def body():
        try:
            for chunk in desktop_vault._iter_decrypted(stream, key):
                yield chunk
        finally:
            cleanup()

    class HelperDeliveryResponse(StreamingResponse):
        async def __call__(self, scope, receive, send):
            try:
                await super().__call__(scope, receive, send)
            finally:
                cleanup()

    from urllib.parse import quote

    return HelperDeliveryResponse(
        body(), media_type="application/octet-stream",
        headers={
            "Content-Length": str(length),
            "Content-Disposition": f"attachment; filename*=utf-8''{quote(delivery['filename'], safe='')}",
            "Cache-Control": "no-store",
            "X-FalconBroom-SHA256": delivery["sha256"],
        },
    )


@app.post("/desktop/local-folder-helper/schedules/{schedule_id}/deliveries/{delivery_id}/ack")
def acknowledge_local_helper_delivery(schedule_id: str, delivery_id: str, request: Request):
    try:
        with _automatic_tick_guard():
            _, device, user = _local_helper_auth(request)
            path, schedule = _automatic_schedule_record(schedule_id, user)
            helper = schedule.get("local_helper")
            if (not isinstance(helper, dict) or helper.get("device_id") != device["id"]
                    or not isinstance(helper.get("delivery_folder"), dict)):
                raise HTTPException(status_code=404, detail="Local-helper delivery not found")
            queue = schedule.get("helper_delivery_queue", [])
            delivery = next((item for item in queue if item.get("id") == delivery_id), None)
            if not delivery:
                return {"acknowledged": True}
            if delivery.get("generated"):
                artifact_path = Path(delivery.get("path", ""))
                if (
                    artifact_path.parent.resolve() != OUTPUTS_DIR.resolve()
                    or not re.fullmatch(r"workflowdelivery_[0-9a-f]{32}\.bin", artifact_path.name)
                ):
                    raise HTTPException(status_code=404, detail="Local-helper delivery not found")
                desktop_vault.delete(artifact_path)
            schedule["helper_delivery_queue"] = [
                item for item in queue if item.get("id") != delivery_id
            ]
            _write_record(path, schedule)
            return {"acknowledged": True}
    except AutomaticScheduleBusy as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.post("/desktop/local-folder-helper/upload")
async def upload_local_helper_file(request: Request, file: UploadFile = File(...)):
    _, _, user = _local_helper_auth(request)
    request.state.desktop_verified_user = user
    return await _process_upload(request, file)


async def _store_large_csv_input(request: Request, filename: str, user: dict):
    suffix = Path(filename).suffix.lower()
    if (not filename or len(filename) > 255 or any(char in filename for char in "\x00/\\")
            or suffix not in {".csv", ".tsv"}):
        raise HTTPException(status_code=400, detail="Choose a CSV or TSV filename")
    if not desktop_vault.is_cloud_enabled() or _is_local_desktop_mode():
        raise HTTPException(status_code=404, detail="Large browser inputs require the cloud account service")
    stem = Path(filename).stem.strip() or "upload"
    safe_stem = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in stem)
    logical = UPLOAD_DIR / f"{safe_stem}_{uuid4().hex[:8]}{suffix}"
    temporary = UPLOAD_DIR / f".{logical.name}.{uuid4().hex}.uploadtmp"
    total = 0
    stored = False
    succeeded = False
    try:
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
        max_upload_bytes = workflow_large_inputs.max_upload_size([UPLOAD_DIR, OUTPUTS_DIR])
        with temporary.open("xb") as target:
            async for chunk in request.stream():
                total += len(chunk)
                if total > max_upload_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail="The input exceeds the current server memory and storage budget. Try a smaller file or increase server capacity.",
                    )
                target.write(chunk)
            if not total:
                raise HTTPException(status_code=400, detail="Uploaded file is empty")
            target.flush()
            os.fsync(target.fileno())
        desktop_vault.seal_file(temporary, desktop_vault.encrypted_path(logical))
        stored = True
        _write_file_owner(logical, user)
        succeeded = True
        return {"path": str(logical), "name": filename, "size": total}
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except HTTPException:
        raise
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not store a large CSV/TSV input")
        raise HTTPException(status_code=500, detail="Could not securely store the large input") from error
    finally:
        temporary.unlink(missing_ok=True)
        if stored and not succeeded:
            desktop_vault.delete(logical)
            desktop_vault.delete(logical.with_name(f"{logical.name}.meta.json"))


@app.post("/desktop/reusable-workflows/{workflow_id}/upload-large-input")
async def upload_reusable_workflow_large_input(workflow_id: str, request: Request):
    from urllib.parse import unquote

    user = _reusable_workflow_user(request)
    _reusable_workflow_record(workflow_id, user)
    encoded_name = request.headers.get("X-FalconBroom-Filename", "")
    if not encoded_name or len(encoded_name) > 2048:
        raise HTTPException(status_code=400, detail="Invalid upload filename")
    try:
        filename = unquote(encoded_name, encoding="utf-8", errors="strict")
    except UnicodeError as error:
        raise HTTPException(status_code=400, detail="Invalid upload filename") from error
    return await _store_large_csv_input(request, filename, user)


@app.post("/desktop/local-folder-helper/upload-large-input")
async def upload_local_helper_large_input(request: Request):
    from urllib.parse import unquote

    _, _, user = _local_helper_auth(request)
    encoded_name = request.headers.get("X-FalconBroom-Filename", "")
    if not encoded_name or len(encoded_name) > 2048:
        raise HTTPException(status_code=400, detail="Invalid upload filename")
    try:
        filename = unquote(encoded_name, encoding="utf-8", errors="strict")
    except UnicodeError as error:
        raise HTTPException(status_code=400, detail="Invalid upload filename") from error
    return await _store_large_csv_input(request, filename, user)


@app.post("/desktop/local-folder-helper/schedules/{schedule_id}/snapshots")
def enqueue_local_helper_snapshot(
    schedule_id: str, spec: LocalFolderHelperSnapshotSpec, request: Request,
):
    try:
        with _automatic_tick_guard():
            return _enqueue_local_helper_snapshot(schedule_id, spec, request)
    except AutomaticScheduleBusy as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


def _enqueue_local_helper_snapshot(
    schedule_id: str, spec: LocalFolderHelperSnapshotSpec, request: Request,
):
    _, device, user = _local_helper_auth(request)
    if not re.fullmatch(r"[A-Za-z0-9_. -]{1,180}", spec.key):
        raise HTTPException(status_code=400, detail="Invalid local folder input key")
    if not re.fullmatch(r"[0-9a-f]{64}", spec.fingerprint):
        raise HTTPException(status_code=400, detail="Invalid local folder snapshot fingerprint")
    path, record = _automatic_schedule_record(schedule_id, user)
    helper = record.get("local_helper")
    if not isinstance(helper, dict) or helper.get("device_id") != device["id"]:
        raise HTTPException(status_code=404, detail="Local-helper schedule not found")
    if record.get("state") == "running":
        raise HTTPException(status_code=409, detail="Wait for the current workflow run to finish")
    sources = helper.get("sources", [])
    expected_indexes = {str(item["input_index"]) for item in sources}
    if set(spec.input_paths) != expected_indexes or len(spec.input_names) != len(sources):
        raise HTTPException(status_code=400, detail="Snapshot does not match the configured local folders")
    if any(
        not isinstance(name, str) or not name or len(name) > 255
        or Path(name).name != name or any(char in name for char in "\x00/\\")
        for name in spec.input_names
    ):
        raise HTTPException(status_code=400, detail="Invalid local folder input filename")
    snapshots = {}
    for source in sources:
        index = str(source["input_index"])
        source_path = _require_owned_file(spec.input_paths[index], user, (UPLOAD_DIR,))
        suffix = source_path.suffix.lower()
        if suffix not in workflow_schedule_files.INPUT_SUFFIXES or not desktop_vault.exists(source_path):
            raise HTTPException(status_code=400, detail="A local file snapshot is unavailable or unsupported")
        large_csv = record.get("large_csv_inputs") is True
        if large_csv and suffix not in {".csv", ".tsv"}:
            raise HTTPException(status_code=400, detail="Large local-helper schedules accept CSV or TSV snapshots only")
        encrypted_size = desktop_vault.encrypted_path(source_path).stat().st_size
        if large_csv:
            try:
                workflow_large_inputs.check_resources([UPLOAD_DIR, OUTPUTS_DIR], encrypted_size)
            except strict_workflow.WorkflowValidationError as error:
                raise HTTPException(status_code=413, detail=str(error)) from error
        elif encrypted_size > 20 * 1024 * 1024 + 1024 * 1024:
            raise HTTPException(status_code=413, detail="A local-helper snapshot exceeds the schedule input limit")
        snapshots[index] = str(source_path)
    ledger = record.setdefault("helper_ledger", {})
    if ledger.get(spec.key) == spec.fingerprint:
        return {"queued": False, "duplicate": True, "count": len(record.get("helper_queue", []))}
    queue = record.setdefault("helper_queue", [])
    if len(queue) >= 1000:
        raise HTTPException(status_code=429, detail="The local-folder workflow queue is full")
    item_id = uuid4().hex
    queue.append({
        "id": item_id, "key": spec.key, "fingerprint": spec.fingerprint,
        "snapshots": snapshots, "input_names": spec.input_names,
        "created_at": datetime.now(timezone.utc).isoformat(), "attempts": 0,
    })
    ledger[spec.key] = spec.fingerprint
    if len(ledger) > 2000:
        for key in list(ledger)[:len(ledger) - 2000]:
            ledger.pop(key, None)
    _write_record(path, record)
    return {"queued": True, "count": len(queue), "queue_id": item_id}


@app.post("/desktop/reusable-workflows/automatic-schedules/{schedule_id}/local-folder-queue/{queue_id}/skip")
def skip_local_folder_queue_item(
    schedule_id: str, queue_id: str, spec: AutomaticSchedulePassphraseSpec, request: Request,
):
    try:
        with _automatic_tick_guard():
            return _skip_local_folder_queue_item(schedule_id, queue_id, spec, request)
    except AutomaticScheduleBusy as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


def _skip_local_folder_queue_item(
    schedule_id: str, queue_id: str, spec: AutomaticSchedulePassphraseSpec, request: Request,
):
    user = _reusable_workflow_user(request)
    path, record = _automatic_schedule_record(schedule_id, user)
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm skipping this monitored folder input")
    if record.get("state") == "running":
        raise HTTPException(status_code=409, detail="Wait for the current workflow run to finish")
    queue = record.get("helper_queue", [])
    if not any(item.get("id") == queue_id for item in queue):
        raise HTTPException(status_code=404, detail="Queued local-folder input not found")
    record["helper_queue"] = [item for item in queue if item.get("id") != queue_id]
    record["last_result"] = {
        "status": "local_folder_input_skipped", "at": datetime.now(timezone.utc).isoformat(),
        "message": "A monitored local-folder input set was skipped by the account owner.",
    }
    _write_record(path, record)
    return {"schedule": _public_automatic_schedule(record)}


def _automatic_schedules(user):
    records = []
    for path in _record_files(RECIPES_DIR, "workflowauto_*.json"):
        try:
            record = _read_record(path)
        except (OSError, ValueError, desktop_vault.DesktopVaultError) as error:
            logger.exception("Could not read protected automatic schedule")
            raise HTTPException(status_code=500, detail="Could not read automatic schedules") from error
        if record.get("type") == "reusable_workflow_automatic_schedule" and _record_is_owned(record, user):
            records.append(record)
    return sorted(records, key=lambda item: item["next_due"])


def _public_automatic_schedule(record):
    inflight = record.get("folder_inflight")
    ledger = record.get("reconciliation_ledger")
    return {
        **{key: value for key, value in record.items() if key not in {
            "zip_passphrase", "folder_ledger", "folder_inflight", "reconciliation_ledger",
            "incremental_ledger", "connection_queue", "connection_dead_letters",
            "connection_receipts", "connection_inflight", "connection_outbox_runs",
            "helper_queue", "helper_ledger", "helper_inflight", "helper_delivery_queue",
        }},
        "folder_pending": {"name": inflight["name"], "run_id": inflight.get("run_id")} if inflight else None,
        "local_folder_queue_count": len(record.get("helper_queue", [])),
        "local_delivery_queue_count": len(record.get("helper_delivery_queue", [])),
        "local_folder_queue": [
            {"id": item["id"], "key": item["key"], "input_names": item["input_names"],
             "created_at": item["created_at"], "attempts": item.get("attempts", 0)}
            for item in record.get("helper_queue", [])
        ],
        "connection_pending": [
            {"id": item["id"], "upstream_schedule_id": item["upstream_schedule_id"],
             "upstream_run_id": item["upstream_run_id"], "output_name": item.get("output_name"),
             "created_at": item["created_at"], "attempts": item.get("attempts", 0),
             "last_error": item.get("last_error")}
            for item in record.get("connection_queue", [])
        ],
        "connection_dead_letters": [
            {"id": item["id"], "upstream_schedule_id": item["upstream_schedule_id"],
             "upstream_run_id": item["upstream_run_id"], "output_name": item.get("output_name"),
             "created_at": item["created_at"], "attempts": item.get("attempts", 0),
             "last_error": item.get("last_error"), "moved_at": item["moved_at"]}
            for item in record.get("connection_dead_letters", [])
        ],
        "connection_backlog": _automatic_connection_backlog(record),
        "last_success_at": record.get("last_success_at"),
        "last_duration_seconds": record.get("last_duration_seconds"),
        "connection_inflight": (
            {key: value for key, value in record["connection_inflight"].items() if key != "sha256"}
            if record.get("connection_inflight") else None
        ),
        "passphrase_remembered": "zip_passphrase" in record,
        "reconciliation": ({"scope": ledger["scope"], "key": ledger["key"], "files": sorted(ledger["files"])}
                           if ledger else None),
    }


def _automatic_schedule_inputs(inputs, user, created, contents=None, schedule_id=None, *, allow_large_csv=False):
    paths, columns = [], []
    for item in inputs:
        if allow_large_csv and item["kind"] != "vault" and Path(item["path"]).suffix.lower() not in {".csv", ".tsv"}:
            raise HTTPException(status_code=400, detail="Large schedules accept CSV or TSV files only")
        if item["kind"] == "vault":
            path = item["path"]
        elif item["kind"] in {"local", "folder", "sqlite"}:
            if contents is not None:
                raw = contents[len(paths)]
            elif item["kind"] == "sqlite":
                raw = workflow_sqlite.snapshot(item["path"], item.get("table_name"))
            else:
                raw = workflow_schedule_files.read_input(
                    item["path"], allow_large_csv=allow_large_csv,
                    resource_check=_check_large_schedule_resources if allow_large_csv else None,
                )
            suffix = ".csv" if item["kind"] == "sqlite" else Path(item["path"]).suffix.lower()
            path = str(UPLOAD_DIR / f"workflowinput_{uuid4().hex}{suffix}")
            created.append(Path(path))
            desktop_vault.write_encrypted_bytes(Path(path), raw)
            _write_file_owner(Path(path), user)
            if schedule_id:
                _write_record(Path(path + ".meta.json"), {
                    "owner": {"user_id": str(user["id"])}, "automatic_schedule_id": schedule_id,
                })
        else:
            raise HTTPException(status_code=400, detail="Choose a local file or protected vault input")
        _, table = _reusable_workflow_input(path, user, item.get("sheet_name"), allow_large_csv=allow_large_csv)
        paths.append(path)
        columns.append(table.columns)
    return paths, columns


def _automatic_schedule_review(workflow, inputs, paths, mapping, request, *, allow_large_csv=False):
    templates = _workflow_templates(workflow)
    if len(inputs) != len(templates) + 1:
        raise HTTPException(status_code=400, detail="Choose one input for each saved join stage")
    stages = [
        ReusableWorkflowJoinSpec(
            source_path=paths[index + 1], sheet_name=inputs[index + 1].get("sheet_name"),
            left_key=template["left_key"], right_key=template["right_key"], join_type=template["join_type"],
        )
        for index, template in enumerate(templates)
    ]
    return _review_reusable_workflow(workflow["id"], ReusableWorkflowReviewSpec(
        source_path=paths[0], column_mapping=mapping, sheet_name=inputs[0].get("sheet_name"),
        join=stages[0] if stages else None, additional_joins=stages[1:],
    ), request, allow_large_csv=allow_large_csv)


def _remove_automatic_schedule_inputs(paths):
    try:
        for path in paths:
            desktop_vault.delete(path)
            desktop_vault.delete(path.with_name(path.name + ".meta.json"))
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not remove temporary schedule validation inputs")
        raise HTTPException(status_code=500, detail="Could not remove temporary schedule validation inputs") from error


def _automatic_next_due(record, now):
    if record.get("calendar"):
        return workflow_calendar.upcoming(record["calendar"], now, 1)[0].isoformat()
    due = datetime.fromisoformat(record["next_due"])
    interval = timedelta(days=record["interval_days"])
    return (due + interval * ((now - due) // interval + 1)).isoformat()


def _automatic_connection_backlog(record, now=None):
    now = now or datetime.now(timezone.utc)
    queue = record.get("connection_queue", [])
    oldest = min((item.get("created_at", "") for item in queue), default=None)
    age_seconds = None
    if oldest:
        try:
            age_seconds = max(0, int((now - datetime.fromisoformat(oldest)).total_seconds()))
        except (TypeError, ValueError):
            age_seconds = None
    return {
        "pending": len(queue),
        "dead_letters": len(record.get("connection_dead_letters", [])),
        "outbox_pending": record.get("connection_outbox_pending", 0),
        "oldest_created_at": oldest,
        "oldest_age_seconds": age_seconds,
    }


def _automatic_connection_outbox_waiting(connection_id, user):
    for schedule in _automatic_schedules(user):
        if any(item.get("connection_id") == connection_id and item.get("status") != "queued"
               for targets in schedule.get("connection_outbox_runs", {}).values() for item in targets):
            return True
    return False


@app.get("/desktop/reusable-workflows/automatic-schedules")
def list_automatic_workflow_schedules(request: Request):
    return {"schedules": [_public_automatic_schedule(record) for record in _automatic_schedules(_reusable_workflow_user(request))]}


@app.post("/desktop/reusable-workflows/automatic-schedules/connections")
def connect_automatic_workflow_schedules(spec: AutomaticWorkflowConnectionSpec, request: Request):
    user = _reusable_workflow_user(request)
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm the workflow connection")
    _, upstream = _automatic_schedule_record(spec.upstream_schedule_id, user)
    downstream_path, downstream = _automatic_schedule_record(spec.downstream_schedule_id, user)
    if upstream.get("local_helper") or downstream.get("local_helper"):
        raise HTTPException(status_code=400, detail="Local-folder helper schedules cannot be connected to another workflow")
    if upstream["state"] != "active" or downstream["state"] != "active":
        raise HTTPException(status_code=409, detail="Both schedules must be active before connecting them")
    if downstream.get("connection_from"):
        raise HTTPException(status_code=409, detail="The downstream schedule already has a workflow connection")
    records = _automatic_schedules(user)
    if _automatic_connection_cycle(records, upstream["id"], downstream["id"]):
        raise HTTPException(status_code=409, detail="This connection would create a workflow cycle")
    history = []
    for history_path in _record_files(HISTORY_DIR, "workflowrun_*.json"):
        run = _read_record(history_path)
        if run.get("automatic_schedule_id") == upstream["id"] and run.get("status") == "completed" and _record_is_owned(run, user):
            history.append(run)
    latest = max(history, key=lambda item: item.get("started_at", ""), default=None)
    if latest is None:
        raise HTTPException(status_code=409, detail="Run the upstream schedule successfully before connecting it")
    _, table = _read_automatic_connection_output(latest, user, spec.output_name)
    _validate_automatic_connection(upstream, downstream, table, spec.output_name, user)
    downstream_workflow = _reusable_workflow_record(downstream["workflow_id"], user)
    required = {downstream.get("column_mapping", {}).get(name, name)
                for name in downstream_workflow["expected_columns"]}
    downstream["input_columns"][0] = table.columns
    downstream["input_formats"][0] = "csv"
    downstream["extra_columns"][0] = [name for name in table.columns if name not in required]
    connection = {
        "id": uuid4().hex, "downstream_schedule_id": downstream["id"],
        "output_name": spec.output_name, "created_at": datetime.now(timezone.utc).isoformat(),
    }
    upstream.setdefault("connections", []).append(connection)
    downstream["connection_from"] = {
        "upstream_schedule_id": upstream["id"], "connection_id": connection["id"],
        "output_name": spec.output_name,
    }
    _write_record(RECIPES_DIR / f"{upstream['id']}.json", upstream)
    _write_record(downstream_path, downstream)
    return {"upstream": _public_automatic_schedule(upstream),
            "downstream": _public_automatic_schedule(downstream)}


@app.post("/desktop/reusable-workflows/automatic-schedules/{schedule_id}/connections/{connection_id}/remove")
def disconnect_automatic_workflow_schedules(
    schedule_id: str, connection_id: str, spec: AutomaticSchedulePassphraseSpec, request: Request,
):
    user = _reusable_workflow_user(request)
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm the workflow disconnection")
    path, upstream = _automatic_schedule_record(schedule_id, user)
    connection = next((item for item in upstream.get("connections", []) if item["id"] == connection_id), None)
    if connection is None:
        raise HTTPException(status_code=404, detail="Workflow connection not found")
    downstream_path, downstream = _automatic_schedule_record(connection["downstream_schedule_id"], user)
    if upstream["state"] == "running" or downstream["state"] == "running":
        raise HTTPException(status_code=409, detail="Wait for both schedules to finish before disconnecting")
    if downstream.get("connection_queue") or downstream.get("connection_dead_letters"):
        raise HTTPException(status_code=409, detail="Process or review the downstream backlog before disconnecting")
    if _automatic_connection_outbox_waiting(connection_id, user):
        raise HTTPException(status_code=409, detail="Wait for the upstream connection outbox to finish dispatching")
    upstream["connections"] = [item for item in upstream["connections"] if item["id"] != connection_id]
    downstream.pop("connection_from", None)
    _write_record(path, upstream)
    _write_record(downstream_path, downstream)
    return {"upstream": _public_automatic_schedule(upstream),
            "downstream": _public_automatic_schedule(downstream)}


@app.post("/desktop/reusable-workflows/automatic-schedules/{schedule_id}/connections/queue/{queue_id}/skip")
def skip_automatic_connection_item(
    schedule_id: str, queue_id: str, spec: AutomaticSchedulePassphraseSpec, request: Request,
):
    user = _reusable_workflow_user(request)
    path, record = _automatic_schedule_record(schedule_id, user)
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm that the connected input was reviewed before skipping it")
    if record.get("state") == "running":
        raise HTTPException(status_code=409, detail="Wait for the schedule to finish before changing its queue")
    item = next((entry for entry in record.get("connection_queue", []) if entry["id"] == queue_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail="Connected queue item not found")
    inflight = record.get("connection_inflight")
    uncertain_run = False
    if inflight and inflight.get("queue_id") == queue_id and inflight.get("downstream_run_id"):
        run_id = inflight["downstream_run_id"]
        if re.fullmatch(r"workflowrun_[0-9a-f]{32}", run_id):
            history_path = HISTORY_DIR / f"{run_id}.json"
            if desktop_vault.exists(history_path):
                prior_run = _read_record(history_path)
                if prior_run.get("status") == "running":
                    uncertain_run = True
                if (prior_run.get("status") == "completed"
                        and _automatic_completed_run_is_intact(prior_run, record["id"], user)):
                    _acknowledge_automatic_connection(record, queue_id, run_id, prior_run)
                    record["last_result"] = {
                        "status": "connection_recovered", "at": datetime.now(timezone.utc).isoformat(),
                        "run_id": run_id, "message": "The completed connected run passed its success gate and was acknowledged.",
                    }
                    record["state"] = "active"
                    _write_record(path, record)
                    return {"schedule": _public_automatic_schedule(record)}
    reason = item.get("last_error") or (
        "Prior run may have partial output; explicitly skipped after history review"
        if uncertain_run else "Explicitly skipped after review"
    )
    _move_connection_to_dead_letter(record, item, reason)
    _write_record(path, record)
    return {"schedule": _public_automatic_schedule(record)}


@app.post("/desktop/reusable-workflows/automatic-schedules/{schedule_id}/connections/dead-letters/{dead_id}/retry")
def retry_automatic_connection_dead_letter(
    schedule_id: str, dead_id: str, spec: AutomaticSchedulePassphraseSpec, request: Request,
):
    user = _reusable_workflow_user(request)
    path, record = _automatic_schedule_record(schedule_id, user)
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm that the archived connected input is ready to retry")
    if record.get("state") == "running" or record.get("connection_inflight"):
        raise HTTPException(status_code=409, detail="Resolve the current run before replaying an archived input")
    dead_letters = record.setdefault("connection_dead_letters", [])
    item = next((entry for entry in dead_letters if entry["id"] == dead_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail="Dead-letter item not found")
    queue = record.setdefault("connection_queue", [])
    if len(queue) >= 1000:
        raise HTTPException(status_code=409, detail="The connected queue is full; process or skip queued items first")
    dead_letters.remove(item)
    replay = {key: value for key, value in item.items() if key != "moved_at"}
    replay["last_error"] = None
    replay["replayed_at"] = datetime.now(timezone.utc).isoformat()
    queue.insert(0, replay)
    if record.get("state") == "paused" and (record.get("last_result") or {}).get("status") in {
        "failed", "blocked", "interrupted", "connection_queue_full", "connection_skipped",
    } and not record.get("folder_inflight"):
        record["state"] = "active"
        record["next_due"] = datetime.now(timezone.utc).isoformat()
    _write_record(path, record)
    return {"schedule": _public_automatic_schedule(record)}


@app.post("/desktop/reusable-workflows/automatic-schedules/{schedule_id}/connections/dead-letters/{dead_id}/delete")
def delete_automatic_connection_dead_letter(
    schedule_id: str, dead_id: str, spec: AutomaticSchedulePassphraseSpec, request: Request,
):
    user = _reusable_workflow_user(request)
    path, record = _automatic_schedule_record(schedule_id, user)
    if record.get("state") == "running":
        raise HTTPException(status_code=409, detail="Wait for the schedule to finish before changing its archive")
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm permanent removal from the dead-letter archive")
    dead_letters = record.setdefault("connection_dead_letters", [])
    if not any(item["id"] == dead_id for item in dead_letters):
        raise HTTPException(status_code=404, detail="Dead-letter item not found")
    record["connection_dead_letters"] = [item for item in dead_letters if item["id"] != dead_id]
    _write_record(path, record)
    return {"schedule": _public_automatic_schedule(record)}


@app.post("/desktop/reusable-workflows/delivery/inspect-folder")
@app.post("/desktop/reusable-workflows/automatic-schedules/inspect-folder")
def inspect_automatic_workflow_folder(spec: AutomaticScheduleFolderSpec, request: Request):
    _reusable_workflow_user(request)
    try:
        return {"identity": workflow_schedule_files.folder_identity(spec.output_folder)}
    except workflow_schedule_files.ScheduleFileError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post("/desktop/reusable-workflows/automatic-schedules/inspect-sqlite")
def inspect_automatic_workflow_sqlite(spec: AutomaticScheduleSQLiteSpec, request: Request):
    _reusable_workflow_user(request)
    try:
        return {"tables": workflow_sqlite.list_tables(spec.path)}
    except workflow_schedule_files.ScheduleFileError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _read_automatic_schema_inputs(record, user, allow_large_csv):
    inputs = record["inputs"]
    candidate = None
    connection_item = (record.get("connection_queue") or [None])[0]
    connected_raw = None
    helper_item = (record.get("helper_queue") or [None])[0] if record.get("local_helper") else None
    if connection_item:
        _automatic_schedule_record(connection_item["upstream_schedule_id"], user)
        upstream_run = _read_record(HISTORY_DIR / f"{connection_item['upstream_run_id']}.json")
        connected_raw, _ = _read_automatic_connection_output(
            upstream_run, user, connection_item.get("output_name"),
        )
        if upstream_run.get("output_sha256") != connection_item.get("sha256"):
            raise HTTPException(status_code=409, detail="The connected upstream output changed; inspect the queue again")
        inputs = list(inputs)
        inputs[0] = {**inputs[0], "kind": "local", "path": "connected-output.csv", "sheet_name": None}
    if helper_item:
        inputs = list(inputs)
        for index_value, snapshot_path in helper_item.get("snapshots", {}).items():
            index = int(index_value)
            if index < 0 or index >= len(inputs):
                raise HTTPException(status_code=409, detail="The local-helper queue no longer matches this schedule")
            inputs[index] = {**inputs[index], "kind": "vault", "path": snapshot_path, "sheet_name": None}
    if "folder_ledger" in record:
        key = (record.get("folder_inflight") or {}).get("key")
        if key is None:
            found, _ = workflow_folder_inputs.next_changed(
                inputs, record["folder_ledger"],
                lambda item: (workflow_sqlite.snapshot(item["path"], item.get("table_name"))
                              if item["kind"] == "sqlite"
                              else _reusable_workflow_input(item["path"], user, item.get("sheet_name"))[0]),
                allow_large_csv=allow_large_csv,
                resource_check=_check_large_schedule_resources if allow_large_csv else None,
                after_key=record.get("folder_cursor"), preferred_key=record.get("folder_retry_key"),
            )
            if found is None:
                raise HTTPException(status_code=409, detail="No changed folder input is available to review")
            key = found["key"]
        candidate = workflow_folder_inputs.read_candidate(
            inputs, key,
            lambda item: (workflow_sqlite.snapshot(item["path"], item.get("table_name"))
                          if item["kind"] == "sqlite"
                          else _reusable_workflow_input(item["path"], user, item.get("sheet_name"))[0]),
            allow_large_csv=allow_large_csv,
            resource_check=_check_large_schedule_resources if allow_large_csv else None,
        )
        inputs = [{**item, "path": candidate["names"][index]} if item["kind"] == "folder" else item
                  for index, item in enumerate(inputs)]
    contents = []
    formats = []
    for index, item in enumerate(inputs):
        if index == 0 and connected_raw is not None:
            raw = connected_raw
        elif candidate is not None:
            raw = candidate["contents"][index]
        elif item["kind"] == "sqlite":
            raw = workflow_sqlite.snapshot(item["path"], item.get("table_name"))
        elif item["kind"] in {"local", "folder"}:
            raw = workflow_schedule_files.read_input(
                item["path"], allow_large_csv=allow_large_csv,
                resource_check=_check_large_schedule_resources if allow_large_csv else None,
            )
        else:
            raw = _reusable_workflow_input(item["path"], user, item.get("sheet_name"))[0]
        contents.append(raw)
        helper_sqlite_indexes = {
            source["input_index"] for source in (record.get("local_helper") or {}).get("sources", [])
            if source.get("kind") == "sqlite"
        }
        formats.append("csv" if index == 0 and connection_item else
                       "sqlite" if item["kind"] == "sqlite" or index in helper_sqlite_indexes
                       else Path(item["path"]).suffix.lower().lstrip("."))
    return inputs, candidate, contents, formats, connection_item


def _prepare_automatic_schema_review(record, user):
    workflow = _reusable_workflow_record(record["workflow_id"], user)
    if workflow.get("status") != "approved":
        raise HTTPException(status_code=409, detail="Restore the approved workflow version before reviewing its schema")
    inputs, candidate, contents, formats, connection_item = _read_automatic_schema_inputs(
        record, user, record.get("large_csv_inputs") is True,
    )
    created = []
    try:
        _, columns = _automatic_schedule_inputs(
            inputs, user, created, contents, record["id"],
            allow_large_csv=record.get("large_csv_inputs") is True,
        )
        token = jwt.encode({
            "sub": str(user["id"]), "schedule_id": record["id"], "workflow_id": workflow["id"],
            "fingerprints": [hashlib.sha256(data).hexdigest() for data in contents],
            "formats": formats, "columns": columns, "folder_signature": candidate["signature"] if candidate else None,
            "connection_queue_id": connection_item["id"] if connection_item else None,
            "iat": datetime.now(timezone.utc), "exp": datetime.now(timezone.utc) + timedelta(minutes=10),
        }, _reusable_workflow_key(), algorithm="HS256")
        expected = [workflow["expected_columns"], *[item["expected_columns"] for item in _workflow_templates(workflow)]]
        suggestions = [workflow_quality.match_columns(wanted, actual) for wanted, actual in zip(expected, columns)]
        return {
            "review_token": token,
            "inputs": [{"format": formats[index], "columns": columns[index],
                        "expected_columns": expected[index],
                        "suggestions": suggestions[index]} for index in range(len(columns))],
            "folder_input": Path(candidate["names"][0]).name if candidate else None,
            "connected_run_id": connection_item["upstream_run_id"] if connection_item else None,
        }
    except workflow_schedule_files.ScheduleFileError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    finally:
        _remove_automatic_schedule_inputs(created)


def _read_automatic_connection_output(run, user, output_name):
    if (run.get("type") != "reusable_workflow_run" or run.get("status") != "completed"
            or not _record_is_owned(run, user)):
        raise HTTPException(status_code=409, detail="Choose a completed output owned by this account")
    if run.get("output_manifest"):
        if not output_name or not any(item.get("name") == output_name for item in run["output_manifest"]):
            raise HTTPException(status_code=400, detail="Choose one of the upstream run's named outputs")
        path = OUTPUTS_DIR / f"{run['id']}.branchpack"
        try:
            bundle = desktop_vault.read_bytes(path)
            if hashlib.sha256(bundle).hexdigest() != run.get("output_sha256"):
                raise HTTPException(status_code=409, detail="The upstream output failed its integrity check")
            with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
                info = archive.getinfo(f"{output_name}.csv")
                if info.file_size > 100 * 1024 * 1024:
                    raise HTTPException(status_code=413, detail="Connected outputs are limited to 100 MiB")
                data = archive.read(info)
        except (OSError, KeyError, zipfile.BadZipFile, desktop_vault.DesktopVaultError) as error:
            raise HTTPException(status_code=409, detail="The selected named output is unavailable") from error
    else:
        if output_name is not None:
            raise HTTPException(status_code=400, detail="This upstream run has one output; do not select a named branch")
        try:
            path = Path(run.get("output_path", ""))
            if path not in {OUTPUTS_DIR / f"{run['id']}.csv"}:
                raise HTTPException(status_code=409, detail="Only CSV workflow outputs can be connected")
            data = desktop_vault.read_bytes(path)
            if hashlib.sha256(data).hexdigest() != run.get("output_sha256"):
                raise HTTPException(status_code=409, detail="The upstream output failed its integrity check")
        except (OSError, desktop_vault.DesktopVaultError) as error:
            raise HTTPException(status_code=409, detail="The upstream output is unavailable") from error
    if len(data) > 100 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Connected outputs are limited to 100 MiB")
    try:
        return data, strict_workflow.read_csv(data)
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail="The selected output is not a supported CSV table") from error


def _validate_automatic_connection(upstream, downstream, output_table, output_name, user):
    if upstream["id"] == downstream["id"]:
        raise HTTPException(status_code=400, detail="A schedule cannot connect to itself")
    if downstream.get("large_csv_inputs") or any(item.get("kind") in {"folder", "sqlite"} for item in downstream["inputs"]):
        raise HTTPException(status_code=400, detail="Connected schedules currently require standard vault or exact-file inputs, not large-file, folder or SQLite inputs")
    if output_name is not None and not output_name:
        raise HTTPException(status_code=400, detail="Choose a named output")
    workflow_mapping = downstream.get("column_mapping", {})
    downstream_workflow = _reusable_workflow_record(downstream["workflow_id"], user)
    required = [workflow_mapping.get(name, name) for name in downstream_workflow["expected_columns"]]
    if any(name not in output_table.columns for name in required):
        raise HTTPException(status_code=409, detail="The upstream output is missing columns required by the downstream workflow")
    extras = [name for name in output_table.columns if name not in required]
    if extras and not downstream.get("allow_extra_columns"):
        raise HTTPException(status_code=409, detail="The downstream schedule does not allow the upstream output's additional columns")


def _automatic_connection_cycle(records, upstream_id, downstream_id):
    graph = {item["id"]: [connection["downstream_schedule_id"] for connection in item.get("connections", [])]
             for item in records}
    pending = [downstream_id]
    seen = set()
    while pending:
        current = pending.pop()
        if current == upstream_id:
            return True
        if current not in seen:
            seen.add(current)
            pending.extend(graph.get(current, []))
    return False


def _prepare_automatic_connection_outbox(run_path, run, upstream):
    run["connection_gate"] = {
        "status": "passed", "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "checks": [
            "workflow_completed", "blocking_quality_rules",
            "change_report_passed" if run.get("change_report") else "change_report_not_configured",
        ],
        "delivery_required": False,
    }
    run["connection_outbox"] = [
        {"connection_id": item["id"], "downstream_schedule_id": item["downstream_schedule_id"],
         "output_name": item.get("output_name"), "status": "pending"}
        for item in upstream.get("connections", [])
    ]
    if run["connection_outbox"]:
        outboxes = upstream.setdefault("connection_outbox_runs", {})
        outboxes[run["id"]] = [dict(item) for item in run["connection_outbox"]]
    upstream["connection_outbox_pending"] = sum(
        item.get("status") != "queued"
        for targets in upstream.get("connection_outbox_runs", {}).values() for item in targets
    )
    upstream["connection_outbox_errors"] = []
    _write_record(RECIPES_DIR / f"{upstream['id']}.json", upstream)
    _write_record(run_path, run)


def _dispatch_automatic_connection_outbox(run_path, run, user, source_record=None):
    if run.get("connection_gate", {}).get("status") != "passed":
        return False
    try:
        _, upstream = _automatic_schedule_record(run["automatic_schedule_id"], user)
    except HTTPException as error:
        if error.status_code != 404:
            raise
        return False
    if run.get("id") not in upstream.get("connection_outbox_runs", {}):
        return False
    run["connection_outbox"] = [
        dict(item) for item in upstream["connection_outbox_runs"][run["id"]]
    ]
    changed = False
    for delivery in run.get("connection_outbox", []):
        if delivery.get("status") == "queued":
            continue
        try:
            downstream_path, downstream = _automatic_schedule_record(delivery["downstream_schedule_id"], user)
        except HTTPException as error:
            if error.status_code != 404:
                raise
            delivery["last_error"] = "Downstream schedule is no longer available"
            delivery["last_attempt_at"] = datetime.now(timezone.utc).isoformat()
            _write_record(run_path, run)
            changed = True
            continue
        queue = downstream.setdefault("connection_queue", [])
        duplicate = next((item for item in queue if item["upstream_run_id"] == run["id"]
                         and item["connection_id"] == delivery["connection_id"]), None)
        if duplicate is None:
            if len(queue) >= 1000:
                downstream["state"] = "paused"
                downstream["last_result"] = {
                    "status": "connection_queue_full", "at": datetime.now(timezone.utc).isoformat(),
                    "message": "The connection backlog reached its 1000-item limit. Skip or process queued items to make room.",
                }
                delivery["last_error"] = "Downstream queue is full"
                delivery["last_attempt_at"] = datetime.now(timezone.utc).isoformat()
                _write_record(downstream_path, downstream)
                _write_record(run_path, run)
                changed = True
                continue
            queue.append({
                "id": uuid4().hex, "connection_id": delivery["connection_id"],
                "upstream_schedule_id": run["automatic_schedule_id"], "upstream_run_id": run["id"],
                "output_name": delivery.get("output_name"), "sha256": run.get("output_sha256"),
                "created_at": datetime.now(timezone.utc).isoformat(), "attempts": 0,
                "last_error": None,
            })
            if downstream["state"] == "active":
                downstream["next_due"] = datetime.now(timezone.utc).isoformat()
            _write_record(downstream_path, downstream)
        delivery["status"] = "queued"
        delivery["queued_at"] = datetime.now(timezone.utc).isoformat()
        delivery.pop("last_error", None)
        delivery.pop("last_attempt_at", None)
        _write_record(run_path, run)
        changed = True
    remaining = [dict(item) for item in run.get("connection_outbox", [])
                 if item.get("status") != "queued"]
    outboxes = upstream.setdefault("connection_outbox_runs", {})
    if remaining:
        outboxes[run["id"]] = remaining
    else:
        outboxes.pop(run["id"], None)
    upstream["connection_outbox_pending"] = sum(
        item.get("status") != "queued"
        for targets in outboxes.values() for item in targets
    )
    upstream["connection_outbox_errors"] = [
        {"connection_id": item["connection_id"],
         "downstream_schedule_id": item["downstream_schedule_id"],
         "message": item["last_error"]}
        for targets in outboxes.values() for item in targets
        if item.get("status") != "queued" and item.get("last_error")
    ]
    _write_record(RECIPES_DIR / f"{upstream['id']}.json", upstream)
    if source_record is not None:
        source_record["connection_outbox_runs"] = outboxes
        source_record["connection_outbox_pending"] = upstream["connection_outbox_pending"]
        source_record["connection_outbox_errors"] = upstream["connection_outbox_errors"]
    return changed


def _recover_automatic_connection_outboxes(user):
    for schedule in _automatic_schedules(user):
        for run_id in list(schedule.get("connection_outbox_runs", {})):
            if not re.fullmatch(r"workflowrun_[0-9a-f]{32}", run_id):
                continue
            path = HISTORY_DIR / f"{run_id}.json"
            if not desktop_vault.exists(path):
                schedule["connection_outbox_errors"] = [{
                    "connection_id": item["connection_id"],
                    "downstream_schedule_id": item["downstream_schedule_id"],
                    "message": "Source run history is unavailable",
                } for item in schedule["connection_outbox_runs"][run_id]]
                _write_record(RECIPES_DIR / f"{schedule['id']}.json", schedule)
                continue
            run = _read_record(path)
            if (run.get("type") != "reusable_workflow_run" or run.get("status") != "completed"
                    or run.get("automatic_schedule_id") != schedule["id"] or not _record_is_owned(run, user)):
                schedule["connection_outbox_errors"] = [{
                    "connection_id": item["connection_id"],
                    "downstream_schedule_id": item["downstream_schedule_id"],
                    "message": "Source run cannot be verified for dispatch",
                } for item in schedule["connection_outbox_runs"][run_id]]
                _write_record(RECIPES_DIR / f"{schedule['id']}.json", schedule)
                continue
            if run.get("connection_gate", {}).get("status") != "passed":
                run["connection_gate"] = {
                    "status": "passed", "evaluated_at": datetime.now(timezone.utc).isoformat(),
                    "checks": [
                        "workflow_completed", "blocking_quality_rules",
                        "change_report_passed" if run.get("change_report") else "change_report_not_configured",
                    ],
                    "delivery_required": False,
                }
            _dispatch_automatic_connection_outbox(path, run, user)


def _acknowledge_automatic_connection(record, queue_id, downstream_run_id, run=None):
    queue = record.setdefault("connection_queue", [])
    item = next((entry for entry in queue if entry["id"] == queue_id), None)
    if item is None:
        return
    queue.remove(item)
    receipts = record.setdefault("connection_receipts", {})
    receipt_key = f"{item['connection_id']}:{item['upstream_run_id']}"
    receipts[receipt_key] = {
        "connection_id": item["connection_id"], "downstream_run_id": downstream_run_id,
        "upstream_schedule_id": item["upstream_schedule_id"],
        "upstream_run_id": item["upstream_run_id"], "output_name": item.get("output_name"),
        "completed_at": datetime.now(timezone.utc).isoformat(),
    }
    while len(receipts) > 1000:
        receipts.pop(next(iter(receipts)))
    record.pop("connection_inflight", None)
    if run and run.get("connection"):
        record["last_connection"] = run["connection"]
    if run and run.get("finished_at"):
        record["last_success_at"] = run["finished_at"]
        try:
            started = datetime.fromisoformat(run["started_at"])
            finished = datetime.fromisoformat(run["finished_at"])
            record["last_duration_seconds"] = max(0, round((finished - started).total_seconds(), 2))
        except (KeyError, TypeError, ValueError):
            record["last_duration_seconds"] = None


def _move_connection_to_dead_letter(record, queue_item, reason):
    dead_letters = record.setdefault("connection_dead_letters", [])
    if len(dead_letters) >= 1000:
        raise HTTPException(status_code=409, detail="The dead-letter archive is full; delete archived items before skipping another run")
    queue = record.setdefault("connection_queue", [])
    queue[:] = [item for item in queue if item["id"] != queue_item["id"]]
    dead_letters.append({
        **queue_item, "last_error": reason,
        "moved_at": datetime.now(timezone.utc).isoformat(),
    })
    if record.get("connection_inflight", {}).get("queue_id") == queue_item["id"]:
        record.pop("connection_inflight", None)
    if record.get("state") == "paused" and (record.get("last_result") or {}).get("status") in {
        "failed", "blocked", "interrupted", "connection_queue_full", "schema_review_required",
    }:
        record["state"] = "active"
        record["next_due"] = datetime.now(timezone.utc).isoformat()
    record["last_result"] = {
        "status": "connection_skipped", "at": datetime.now(timezone.utc).isoformat(),
        "message": "A connected input was explicitly moved to the dead-letter archive.",
        "upstream_run_id": queue_item["upstream_run_id"],
    }


def _automatic_completed_run_is_intact(run, schedule_id, user):
    if (run.get("type") != "reusable_workflow_run" or run.get("status") != "completed"
            or run.get("automatic_schedule_id") != schedule_id or not _record_is_owned(run, user)
            or run.get("connection_gate", {}).get("status") != "passed"):
        return False
    expected_hash = run.get("output_sha256")
    if not isinstance(expected_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
        return False
    path = (OUTPUTS_DIR / f"{run['id']}.branchpack" if run.get("output_manifest")
            else Path(run.get("output_path", "")))
    allowed = {OUTPUTS_DIR / f"{run['id']}{suffix}" for suffix in (".csv", ".xlsx", ".branchpack")}
    if path not in allowed or not desktop_vault.exists(path):
        return False
    try:
        return secrets.compare_digest(hashlib.sha256(desktop_vault.read_bytes(path)).hexdigest(), expected_hash)
    except (OSError, desktop_vault.DesktopVaultError):
        logger.exception("Could not verify a connected workflow run during recovery")
        return False


@app.post("/desktop/reusable-workflows/automatic-schedules/calendar-preview")
def preview_automatic_workflow_calendar(spec: AutomaticScheduleCalendarSpec, request: Request):
    _reusable_workflow_user(request)
    try:
        times = workflow_calendar.upcoming(spec.calendar, datetime.now(timezone.utc))
        zone = ZoneInfo(spec.calendar["timezone"])
        return {"upcoming": [item.astimezone(zone).isoformat() for item in times]}
    except workflow_calendar.CalendarError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post("/desktop/reusable-workflows/automatic-schedules/{schedule_id}/schema-review")
def review_automatic_workflow_schema(schedule_id: str, request: Request):
    user = _reusable_workflow_user(request)
    _, record = _automatic_schedule_record(schedule_id, user)
    if record.get("state") != "paused" or (record.get("last_result") or {}).get("status") != "schema_review_required":
        raise HTTPException(status_code=409, detail="This schedule is not waiting for schema approval")
    return _prepare_automatic_schema_review(record, user)


@app.post("/desktop/reusable-workflows/automatic-schedules/{schedule_id}/schema-approve")
def approve_automatic_workflow_schema(schedule_id: str, spec: AutomaticScheduleSchemaReviewSpec, request: Request):
    user = _reusable_workflow_user(request)
    path, record = _automatic_schedule_record(schedule_id, user)
    if not spec.confirm or not spec.review_token:
        raise HTTPException(status_code=400, detail="Review the schema and confirm its approval")
    if record.get("state") != "paused" or (record.get("last_result") or {}).get("status") != "schema_review_required":
        raise HTTPException(status_code=409, detail="This schedule is not waiting for schema approval")
    try:
        reviewed = jwt.decode(spec.review_token, _reusable_workflow_key(), algorithms=["HS256"],
                              options={"require": ["sub", "schedule_id", "workflow_id", "fingerprints", "formats", "columns", "iat", "exp"]})
    except jwt.PyJWTError as error:
        raise HTTPException(status_code=409, detail="Schema review expired; review the inputs again") from error
    if (reviewed["sub"] != str(user["id"]) or reviewed["schedule_id"] != record["id"]
            or reviewed["workflow_id"] != record["workflow_id"]):
        raise HTTPException(status_code=409, detail="Schema review does not match this schedule")
    inputs, candidate, contents, formats, connection_item = _read_automatic_schema_inputs(
        record, user, record.get("large_csv_inputs") is True,
    )
    columns = []
    created = []
    try:
        paths, columns = _automatic_schedule_inputs(
            inputs, user, created, contents, record["id"],
            allow_large_csv=record.get("large_csv_inputs") is True,
        )
        current_fingerprints = [hashlib.sha256(data).hexdigest() for data in contents]
        if (current_fingerprints != reviewed["fingerprints"] or formats != reviewed["formats"]
                or columns != reviewed["columns"]
                or (candidate["signature"] if candidate else None) != reviewed.get("folder_signature")
                or (connection_item["id"] if connection_item else None) != reviewed.get("connection_queue_id")):
            raise HTTPException(status_code=409, detail="Inputs changed since schema review; inspect them again")
        workflow = _reusable_workflow_record(record["workflow_id"], user)
        expected = workflow["expected_columns"]
        mapping = spec.column_mapping
        if set(mapping) != set(expected) or any(not isinstance(value, str) or not value for value in mapping.values()):
            raise HTTPException(status_code=400, detail="Choose a current input column for each required workflow column")
        if len(set(mapping.values())) != len(mapping):
            raise HTTPException(status_code=400, detail="Each workflow column must map to a different input column")
        preview = _automatic_schedule_review(
            workflow, inputs, paths, mapping, request, allow_large_csv=record.get("large_csv_inputs") is True,
        )
        extras = [preview["extra_columns"]] + [
            [column for column in columns[index + 1] if column not in template["expected_columns"]]
            for index, template in enumerate(_workflow_templates(workflow))
        ]
        if any(extras) and not spec.allow_extra_columns:
            raise HTTPException(status_code=400, detail="Explicitly allow the reviewed additional columns or map/review the inputs again")
        record["input_columns"] = columns
        record["input_formats"] = formats
        record["column_mapping"] = mapping
        record["allow_extra_columns"] = spec.allow_extra_columns
        record["extra_columns"] = extras
        record["schema_approved_at"] = datetime.now(timezone.utc).isoformat()
        if candidate:
            record["folder_retry_key"] = candidate["key"]
            record.pop("folder_inflight", None)
        if connection_item:
            record.pop("connection_inflight", None)
        record["last_result"] = {
            "status": "schema_approved", "at": datetime.now(timezone.utc).isoformat(),
            "message": "Reviewed format, columns and mapping were approved. Resume to retry the input.",
        }
        _write_record(path, record)
        return {"schedule": _public_automatic_schedule(record), "quality_findings": preview["quality_findings"]}
    except workflow_schedule_files.ScheduleFileError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    finally:
        _remove_automatic_schedule_inputs(created)


@app.post("/desktop/reusable-workflows/automatic-schedules")
def create_automatic_workflow_schedule(spec: ReusableWorkflowAutomaticScheduleSpec, request: Request):
    user = _reusable_workflow_user(request)
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm automatic execution before saving")
    workflow = _reusable_workflow_record(spec.workflow_id, user)
    if workflow.get("status") != "approved":
        raise HTTPException(status_code=400, detail="Choose an approved workflow version")
    if spec.calendar is None and spec.interval_days not in {1, 7, 30}:
        raise HTTPException(status_code=400, detail="Choose a supported interval")
    helper_delivery_requested = bool(spec.helper_delivery_device_id or spec.helper_delivery_folder_id)
    if (
        spec.delivery_format not in {"plaintext", "encrypted_zip"}
        or (spec.delivery_format == "encrypted_zip"
            and not (spec.output_folder or spec.helper_delivery_folder_id))
        or (helper_delivery_requested
            and (not spec.helper_delivery_device_id or not spec.helper_delivery_folder_id
                 or spec.output_folder or spec.output_folder_identity))
    ):
        raise HTTPException(status_code=400, detail="Choose a local folder for encrypted ZIP delivery")
    if workflow.get("branch_graph"):
        graph = _checked_workflow_graph(workflow)
        names = {item["name"] for item in graph["outputs"]}
        if (len(set(spec.delivery_outputs)) != len(spec.delivery_outputs)
                or not set(spec.delivery_outputs).issubset(names)
                or (bool(spec.output_folder or spec.helper_delivery_folder_id) != bool(spec.delivery_outputs))):
            raise HTTPException(status_code=400, detail="Explicitly choose named outputs for local delivery")
    elif spec.delivery_outputs:
        raise HTTPException(status_code=400, detail="Named outputs require a branched workflow")
    if spec.remember_passphrase:
        if spec.delivery_format != "encrypted_zip" or spec.passphrase is None or not _valid_encrypted_zip_password(spec.passphrase.get_secret_value()):
            raise HTTPException(status_code=400, detail="Choose encrypted ZIP delivery and a passphrase of at least 20 characters")
    elif spec.passphrase is not None:
        raise HTTPException(status_code=400, detail="Explicitly choose to remember the passphrase")
    if spec.first_due.tzinfo is None or spec.first_due.utcoffset() is None:
        raise HTTPException(status_code=400, detail="Schedule time must include a time zone")
    if spec.calendar is None:
        due = spec.first_due.astimezone(timezone.utc)
        if due <= datetime.now(timezone.utc):
            raise HTTPException(status_code=400, detail="Choose a future schedule time")
    else:
        try:
            due = workflow_calendar.upcoming(spec.calendar, datetime.now(timezone.utc), 1)[0]
        except workflow_calendar.CalendarError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
    inputs = [item.model_dump() if hasattr(item, "model_dump") else item.dict() for item in spec.inputs]
    if spec.large_csv_inputs:
        try:
            workflow_large_inputs.validate_workflow(workflow, inputs)
            workflow_large_inputs.check_resources([UPLOAD_DIR, OUTPUTS_DIR])
        except strict_workflow.WorkflowValidationError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except OSError as error:
            logger.exception("Could not check resources for a large automatic schedule")
            raise HTTPException(status_code=500, detail="Could not check resources for a large automatic schedule") from error
    if len(inputs) != len(_workflow_templates(workflow)) + 1:
        raise HTTPException(status_code=400, detail="Choose one input for each saved join stage")
    if spec.warn_unmatched_joins and not _workflow_templates(workflow):
        raise HTTPException(status_code=400, detail="Relationship warnings require a saved join")
    if spec.freshness_hours is not None and not any(item["kind"] in {"local", "folder"} for item in inputs):
        raise HTTPException(status_code=400, detail="Freshness alerts require a local file or folder input")
    if spec.freshness_hours is not None and not 1 <= spec.freshness_hours <= 8760:
        raise HTTPException(status_code=400, detail="Freshness must be between 1 and 8760 hours")
    if spec.incremental_key is not None and (not spec.incremental_key.strip() or len(spec.incremental_key) > 200 or workflow.get("branch_graph")):
        raise HTTPException(status_code=400, detail="Choose a valid output key for a non-branched workflow")
    created = []
    folder_identity = None
    helper_sources = []
    helper_device_id = None
    helper_delivery_folder = None
    try:
        if any(item["kind"] == "folder" for item in inputs) and inputs[0]["kind"] != "folder":
            raise HTTPException(status_code=400, detail="Choose a main input folder when a join input uses a folder")
        validation_inputs = []
        helper_source_kinds = set()
        for index, item in enumerate(inputs):
            if item["kind"] == "sqlite" and (not item.get("table_name") or item.get("sheet_name")):
                raise HTTPException(status_code=400, detail="Choose a SQLite table without a worksheet name")
            if item["kind"] == "folder":
                identity = workflow_schedule_files.folder_identity(item["path"])
                if not item.get("folder_identity") or item["folder_identity"] != identity:
                    raise workflow_schedule_files.ScheduleFileError("Choose and verify each input folder.")
                if not item.get("sample_path"):
                    raise HTTPException(status_code=400, detail="Upload a sample for each folder input")
                validation_inputs.append({**item, "kind": "vault", "path": item["sample_path"]})
            elif item["kind"] == "helper_folder":
                if not item.get("sample_path") or not item.get("helper_device_id") or not item.get("helper_folder_id"):
                    raise HTTPException(status_code=400, detail="Choose a paired local folder and upload a sample input")
                device_path, device = _local_helper_record(item["helper_device_id"])
                if not _record_is_owned(device, user):
                    raise HTTPException(status_code=404, detail="Local helper not found")
                folder = next((folder for folder in device.get("folders", [])
                               if folder.get("id") == item["helper_folder_id"]), None)
                if not folder:
                    raise HTTPException(status_code=400, detail="Choose a folder registered by the paired local helper")
                if helper_device_id is not None and helper_device_id != device["id"]:
                    raise HTTPException(status_code=400, detail="All monitored folders in one schedule must use the same helper")
                helper_device_id = device["id"]
                helper_sources.append({
                    "input_index": index, "kind": "folder",
                    "folder_id": folder["id"], "name": folder["name"],
                })
                helper_source_kinds.add("folder")
                inputs[index] = {**item, "kind": "vault", "path": item["sample_path"]}
                validation_inputs.append(inputs[index])
            elif item["kind"] == "helper_file":
                if (not item.get("sample_path") or not item.get("helper_device_id")
                        or not item.get("helper_file_id")):
                    raise HTTPException(status_code=400, detail="Choose a paired local file and upload a sample input")
                device_path, device = _local_helper_record(item["helper_device_id"])
                if not _record_is_owned(device, user):
                    raise HTTPException(status_code=404, detail="Local helper not found")
                monitored_file = next((entry for entry in device.get("files", [])
                                       if entry.get("id") == item["helper_file_id"]), None)
                if not monitored_file:
                    raise HTTPException(status_code=400, detail="Choose a file registered by the paired local helper")
                if helper_device_id is not None and helper_device_id != device["id"]:
                    raise HTTPException(status_code=400, detail="All local inputs in one schedule must use the same helper")
                helper_device_id = device["id"]
                helper_sources.append({
                    "input_index": index, "kind": "file",
                    "file_id": monitored_file["id"], "name": monitored_file["name"],
                })
                helper_source_kinds.add("file")
                inputs[index] = {**item, "kind": "vault", "path": item["sample_path"]}
                validation_inputs.append(inputs[index])
            elif item["kind"] == "helper_sqlite":
                if (not item.get("sample_path") or not item.get("helper_device_id")
                        or not item.get("helper_database_id") or not item.get("table_name")
                        or item.get("sheet_name")):
                    raise HTTPException(status_code=400, detail="Choose a paired SQLite database, table, and uploaded sample snapshot")
                device_path, device = _local_helper_record(item["helper_device_id"])
                if not _record_is_owned(device, user):
                    raise HTTPException(status_code=404, detail="Local helper not found")
                database = next((entry for entry in device.get("sqlite_databases", [])
                                 if entry.get("id") == item["helper_database_id"]), None)
                if not database:
                    raise HTTPException(status_code=400, detail="Choose a SQLite database registered by the paired helper")
                if helper_device_id is not None and helper_device_id != device["id"]:
                    raise HTTPException(status_code=400, detail="All local inputs in one schedule must use the same helper")
                helper_device_id = device["id"]
                helper_sources.append({
                    "input_index": index, "kind": "sqlite",
                    "database_id": database["id"], "database_name": database["name"],
                    "table_name": item["table_name"],
                })
                helper_source_kinds.add("sqlite")
                inputs[index] = {
                    **item, "kind": "vault", "path": item["sample_path"], "sheet_name": None,
                }
                validation_inputs.append(inputs[index])
            else:
                validation_inputs.append(item)
        if helper_sources and len(helper_sources) != len(inputs):
            raise HTTPException(status_code=400, detail="All monitored inputs in one schedule must use the paired helper")
        if len(helper_source_kinds) > 1:
            raise HTTPException(status_code=400, detail="Use either monitored folders or SQLite tables in a helper schedule, not both")
        if helper_delivery_requested:
            device_path, device = _local_helper_record(spec.helper_delivery_device_id)
            if not _record_is_owned(device, user):
                raise HTTPException(status_code=404, detail="Local helper not found")
            helper_delivery_folder = next(
                (item for item in device.get("delivery_folders", [])
                 if item.get("id") == spec.helper_delivery_folder_id),
                None,
            )
            if not helper_delivery_folder:
                raise HTTPException(status_code=400, detail="Choose a delivery folder registered by the paired helper")
            if helper_device_id is not None and helper_device_id != device["id"]:
                raise HTTPException(status_code=400, detail="Inputs and output delivery must use the same paired helper")
            helper_device_id = device["id"]
        if spec.output_folder:
            folder_identity = workflow_schedule_files.folder_identity(spec.output_folder)
            if not spec.output_folder_identity or folder_identity != spec.output_folder_identity:
                raise workflow_schedule_files.ScheduleFileError("The chosen folder needs confirmation or has changed; choose it again.")
        paths, columns = _automatic_schedule_inputs(validation_inputs, user, created, allow_large_csv=spec.large_csv_inputs)
        preview = _automatic_schedule_review(workflow, validation_inputs, paths, spec.column_mapping, request, allow_large_csv=spec.large_csv_inputs)
        if spec.incremental_key is not None and spec.incremental_key not in preview["output_columns"]:
            raise HTTPException(status_code=400, detail="The change-report key must be an output column")
        extras = [preview["extra_columns"]] + [
            [column for column in columns[index + 1] if column not in template["expected_columns"]]
            for index, template in enumerate(_workflow_templates(workflow))
        ]
        if any(extras) and not spec.allow_extra_columns:
            details = "; ".join(f"input {index + 1}: {', '.join(names)}"
                                for index, names in enumerate(extras) if names)
            raise HTTPException(status_code=400, detail=(
                "The selected inputs have extra columns: " + details
                + ". Explicitly allow them to include them in automatic output."
            ))
    except workflow_schedule_files.ScheduleFileError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not validate automatic schedule inputs")
        raise HTTPException(status_code=500, detail="Could not protect or validate automatic schedule inputs") from error
    finally:
        _remove_automatic_schedule_inputs(created)
    schedule_id = f"workflowauto_{uuid4().hex}"
    record = {
        "id": schedule_id, "type": "reusable_workflow_automatic_schedule",
        "owner": {"user_id": str(user["id"])}, "workflow_id": workflow["id"],
        "workflow_name": workflow["name"], "workflow_version": workflow["version"],
        "inputs": inputs, "input_columns": columns, "column_mapping": spec.column_mapping,
        "extra_columns": extras,
        "connection_outputs": ([item["name"] for item in workflow.get("branch_graph", {}).get("outputs", [])]
                               if workflow.get("branch_graph") else []),
        "input_formats": [
            "sqlite" if item["kind"] == "sqlite" or item.get("helper_database_id") else
            Path(item["sample_path"] if item["kind"] == "folder" else item["path"]).suffix.lower().lstrip(".")
            for item in inputs
        ],
        "output_folder": spec.output_folder or None, "delivery_format": spec.delivery_format, "interval_days": spec.interval_days,
        "next_due": due.isoformat(), "state": "active", "last_result": None,
    }
    if spec.warn_unmatched_joins:
        record["warn_unmatched_joins"] = True
    if spec.large_csv_inputs:
        record["large_csv_inputs"] = True
    if spec.incremental_key is not None:
        record["incremental_key"] = spec.incremental_key
    if spec.freshness_hours is not None:
        record["freshness_hours"] = spec.freshness_hours
    if spec.calendar is not None:
        record["calendar"] = spec.calendar
    if any(item["kind"] == "folder" for item in inputs):
        record["folder_ledger"] = {}
    if helper_sources or helper_delivery_folder:
        record["local_helper"] = {
            "device_id": helper_device_id, "sources": helper_sources,
            **({"delivery_folder": {
                "id": helper_delivery_folder["id"], "name": helper_delivery_folder["name"],
            }} if helper_delivery_folder else {}),
        }
        record["helper_queue"] = []
        record["helper_ledger"] = {}
        record["helper_delivery_queue"] = []
    record["connection_queue"] = []
    record["connection_receipts"] = {}
    if workflow.get("branch_graph"):
        record["delivery_outputs"] = spec.delivery_outputs
    if folder_identity is not None:
        record["output_folder_identity"] = folder_identity
    if spec.remember_passphrase:
        record["zip_passphrase"] = spec.passphrase.get_secret_value()
    try:
        _write_record(RECIPES_DIR / f"{schedule_id}.json", record)
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not save the automatic schedule")
        raise HTTPException(status_code=500, detail="Could not save the automatic schedule securely") from error
    return {"schedule": _public_automatic_schedule(record), "quality_findings": preview["quality_findings"],
            "quality_blocked": preview["quality_blocked"]}


@app.post("/desktop/reusable-workflows/automatic-schedules/{schedule_id}/reauthorize-folder")
def reauthorize_automatic_workflow_folder(schedule_id: str, spec: AutomaticScheduleFolderSpec, request: Request):
    user = _reusable_workflow_user(request)
    path, record = _automatic_schedule_record(schedule_id, user)
    if record["state"] != "paused" or not record.get("output_folder"):
        raise HTTPException(status_code=409, detail="Pause a schedule with local delivery before changing its folder")
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm the delivery folder")
    try:
        identity = workflow_schedule_files.folder_identity(spec.output_folder)
        if not spec.output_folder_identity or identity != spec.output_folder_identity:
            raise workflow_schedule_files.ScheduleFileError("The chosen folder needs confirmation or has changed; choose it again.")
        record["output_folder"] = spec.output_folder
        record["output_folder_identity"] = identity
        _write_record(path, record)
    except workflow_schedule_files.ScheduleFileError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not save authorized schedule destination")
        raise HTTPException(status_code=500, detail="Could not save the authorized delivery folder") from error
    return {"schedule": _public_automatic_schedule(record)}


def _automatic_ledger_proposal(schedule, spec, user):
    ledger = schedule.get("reconciliation_ledger")
    if bool(spec.run_id) == bool(spec.remove_file):
        raise HTTPException(status_code=400, detail="Choose a completed run or a ledger input to remove")
    output_hash = None
    table = None
    if spec.run_id:
        if not re.fullmatch(r"workflowrun_[0-9a-f]{32}", spec.run_id):
            raise HTTPException(status_code=404, detail="Run not found")
        _, run = _owned_record(HISTORY_DIR, spec.run_id, user)
        if (run.get("type") != "reusable_workflow_run" or run.get("status") != "completed"
                or run.get("automatic_schedule_id") != schedule["id"] or run.get("output_manifest")):
            raise HTTPException(status_code=400, detail="Choose a completed, non-branched run from this schedule")
        output = run.get("output_path")
        if not isinstance(output, str) or Path(output) not in [OUTPUTS_DIR / f"{spec.run_id}{suffix}" for suffix in (".csv", ".xlsx")]:
            raise HTTPException(status_code=409, detail="The run output is unavailable")
        raw, table = _reusable_workflow_input(output, user, run.get("sheet_name") if output.endswith(".xlsx") else None, roots=(OUTPUTS_DIR,))
        output_hash = hashlib.sha256(raw).hexdigest()
        if not isinstance(run.get("output_sha256"), str) or not secrets.compare_digest(run["output_sha256"], output_hash):
            raise HTTPException(status_code=409, detail="The run output cannot be verified")
        names = run.get("automatic_input_names")
        if schedule["inputs"][0]["kind"] == "folder":
            if not isinstance(names, list) or not names or not isinstance(names[0], str) or Path(names[0]).name != names[0]:
                raise HTTPException(status_code=409, detail="The run has no verified folder input name")
            file_id = Path(names[0]).stem
        else:
            file_id = "single input"
    else:
        file_id = spec.remove_file
    try:
        updated, counts = workflow_reconciliation.preview(ledger, spec.scope, spec.key, file_id, table)
    except strict_workflow.WorkflowValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return updated, counts, file_id.casefold(), output_hash


@app.post("/desktop/reusable-workflows/automatic-schedules/{schedule_id}/ledger/preview")
def preview_automatic_ledger(schedule_id: str, spec: AutomaticLedgerPreviewSpec, request: Request):
    user = _reusable_workflow_user(request)
    _, schedule = _automatic_schedule_record(schedule_id, user)
    _, counts, file_id, output_hash = _automatic_ledger_proposal(schedule, spec, user)
    now = datetime.now(timezone.utc)
    token = jwt.encode({
        "sub": str(user["id"]), "purpose": "automatic_ledger", "schedule_id": schedule_id,
        "scope": spec.scope, "key": spec.key, "run_id": spec.run_id, "remove_file": spec.remove_file,
        "revision": (schedule.get("reconciliation_ledger") or {}).get("revision"), "output_hash": output_hash,
        "iat": now, "exp": now + timedelta(minutes=10),
    }, _reusable_workflow_key(), algorithm="HS256")
    return {"counts": counts, "file": file_id, "token": token}


@app.post("/desktop/reusable-workflows/automatic-schedules/{schedule_id}/ledger/commit")
def commit_automatic_ledger(schedule_id: str, spec: AutomaticLedgerCommitSpec, request: Request):
    user = _reusable_workflow_user(request)
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm the reconciliation changes")
    try:
        review = jwt.decode(spec.token, _reusable_workflow_key(), algorithms=["HS256"],
                            options={"require": ["sub", "purpose", "schedule_id", "iat", "exp"]})
    except jwt.InvalidTokenError as error:
        raise HTTPException(status_code=400, detail="Reconciliation preview expired or is invalid") from error
    if review.get("sub") != str(user["id"]) or review.get("purpose") != "automatic_ledger" or review.get("schedule_id") != schedule_id:
        raise HTTPException(status_code=404, detail="Reconciliation preview not found")
    path, schedule = _automatic_schedule_record(schedule_id, user)
    if review.get("revision") != (schedule.get("reconciliation_ledger") or {}).get("revision"):
        raise HTTPException(status_code=409, detail="The ledger changed; preview again")
    try:
        proposal = AutomaticLedgerPreviewSpec(scope=review["scope"], key=review["key"],
                                             run_id=review.get("run_id"), remove_file=review.get("remove_file"))
    except (KeyError, ValueError) as error:
        raise HTTPException(status_code=400, detail="Invalid reconciliation preview") from error
    updated, _, _, output_hash = _automatic_ledger_proposal(schedule, proposal, user)
    if output_hash != review.get("output_hash"):
        raise HTTPException(status_code=409, detail="The run output changed; preview again")
    updated["revision"] = uuid4().hex
    schedule["reconciliation_ledger"] = updated
    _write_record(path, schedule)
    return {"schedule": _public_automatic_schedule(schedule)}


@app.post("/desktop/reusable-workflows/automatic-schedules/{schedule_id}/{action}")
def change_automatic_workflow_schedule(schedule_id: str, action: str, request: Request, spec: Optional[AutomaticSchedulePassphraseSpec] = None):
    user = _reusable_workflow_user(request)
    path, record = _automatic_schedule_record(schedule_id, user)
    if action == "remove":
        if record["state"] == "running":
            raise HTTPException(status_code=409, detail="A running schedule cannot be removed")
        if (record.get("connections") or record.get("connection_from") or record.get("connection_queue")
                or record.get("connection_dead_letters") or record.get("connection_outbox_runs")):
            raise HTTPException(status_code=409, detail="Disconnect workflow connections and clear the downstream backlog before removing this schedule")
        for delivery in record.get("helper_delivery_queue", []):
            if not delivery.get("generated"):
                continue
            artifact_path = Path(delivery.get("path", ""))
            if (
                artifact_path.parent.resolve() != OUTPUTS_DIR.resolve()
                or not re.fullmatch(r"workflowdelivery_[0-9a-f]{32}\.bin", artifact_path.name)
            ):
                raise HTTPException(status_code=409, detail="A queued helper delivery needs review before removing this schedule")
            desktop_vault.delete(artifact_path)
        _delete_record(path)
        return {"removed": True}
    if action in {"remember-passphrase", "forget-passphrase"}:
        if record.get("delivery_format") != "encrypted_zip" or record["state"] == "running":
            raise HTTPException(status_code=409, detail="Passphrases can only be changed for an idle encrypted ZIP schedule")
        if action == "remember-passphrase":
            if not spec or not spec.confirm or spec.passphrase is None or not _valid_encrypted_zip_password(spec.passphrase.get_secret_value()):
                raise HTTPException(status_code=400, detail="Confirm a passphrase of at least 20 characters")
            record["zip_passphrase"] = spec.passphrase.get_secret_value()
        else:
            record.pop("zip_passphrase", None)
    elif action in {"enable-notifications", "disable-notifications"}:
        if action == "enable-notifications":
            if not spec or not spec.confirm:
                raise HTTPException(status_code=400, detail="Confirm Windows notifications for this schedule")
            record["windows_notifications"] = True
        else:
            record.pop("windows_notifications", None)
    elif action == "pause" and record["state"] == "active":
        record["state"] = "paused"
    elif action == "resume" and record["state"] == "paused":
        if record.get("folder_inflight"):
            raise HTTPException(status_code=409, detail="Resolve the interrupted folder input before resuming")
        if record.get("connection_inflight"):
            raise HTTPException(status_code=409, detail="Review the connected run before retrying its queued input")
        if (record.get("last_result") or {}).get("status") == "schema_review_required":
            raise HTTPException(status_code=409, detail="Review and approve the changed input schema before resuming")
        workflow = _reusable_workflow_record(record["workflow_id"], user)
        if workflow.get("status") != "approved":
            raise HTTPException(status_code=409, detail="Restore the approved workflow version before resuming")
        if record.get("output_folder"):
            try:
                identity = workflow_schedule_files.folder_identity(record["output_folder"])
                if not record.get("output_folder_identity") or identity != record["output_folder_identity"]:
                    raise workflow_schedule_files.ScheduleFileError("Reauthorize the delivery folder before resuming.")
            except workflow_schedule_files.ScheduleFileError as error:
                raise HTTPException(status_code=409, detail=str(error)) from error
        record["state"] = "active"
    elif action == "retry-connection" and record["state"] == "paused" and record.get("connection_inflight"):
        if not spec or not spec.confirm:
            raise HTTPException(status_code=400, detail="Confirm that you reviewed connected-run history before retrying")
        inflight = record["connection_inflight"]
        downstream_run_id = inflight.get("downstream_run_id")
        if downstream_run_id and re.fullmatch(r"workflowrun_[0-9a-f]{32}", downstream_run_id):
            history_path = HISTORY_DIR / f"{downstream_run_id}.json"
            if desktop_vault.exists(history_path):
                prior_run = _read_record(history_path)
                if prior_run.get("status") == "completed":
                    if prior_run.get("connection_gate", {}).get("status") != "passed":
                        raise HTTPException(status_code=409, detail="The completed run failed its success gate; skip it after review instead of retrying automatically")
                    if not _automatic_completed_run_is_intact(prior_run, record["id"], user):
                        raise HTTPException(status_code=409, detail="The prior connected run cannot be verified; do not retry it automatically")
                    _acknowledge_automatic_connection(record, inflight["queue_id"], downstream_run_id, prior_run)
                    record["last_result"] = {
                        "status": "connection_recovered", "at": datetime.now(timezone.utc).isoformat(),
                        "run_id": downstream_run_id, "message": "The completed connected run was verified.",
                    }
                    record["state"] = "active"
                    _write_record(path, record)
                    return {"schedule": _public_automatic_schedule(record)}
                if prior_run.get("status") == "running":
                    raise HTTPException(status_code=409, detail="The connected run is still marked running; inspect history before retrying")
                if prior_run.get("status") == "blocked":
                    raise HTTPException(status_code=409, detail="The connected run was blocked by quality rules; skip it or revise the approved workflow before retrying")
        record.pop("connection_inflight", None)
        record["state"] = "active"
        record["next_due"] = datetime.now(timezone.utc).isoformat()
    elif action in {"mark-processed", "retry-input"} and record["state"] == "paused" and record.get("folder_inflight"):
        if not spec or not spec.confirm:
            raise HTTPException(status_code=400, detail="Confirm the reconciliation choice")
        if action == "mark-processed" and record.get("incremental_key"):
            raise HTTPException(status_code=409, detail="Change-report inputs must be retried after review to keep their baseline consistent")
        inflight = record.pop("folder_inflight")
        if action == "mark-processed":
            record["folder_ledger"][inflight["key"]] = inflight["signature"]
        else:
            record["folder_ledger"].pop(inflight["key"], None)
    elif action == "skip" and record["state"] == "paused":
        if record.get("folder_inflight"):
            raise HTTPException(status_code=409, detail="Resolve the interrupted folder input before skipping")
        now = datetime.now(timezone.utc)
        if datetime.fromisoformat(record["next_due"]) > now:
            raise HTTPException(status_code=400, detail="There is no due occurrence to skip")
        record["next_due"] = _automatic_next_due(record, now)
        record["last_skipped"] = now.isoformat()
    else:
        raise HTTPException(status_code=409, detail="This schedule cannot perform that action")
    try:
        _write_record(path, record)
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not update the automatic schedule")
        raise HTTPException(status_code=500, detail="Could not update the automatic schedule securely") from error
    return {"schedule": _public_automatic_schedule(record)}


_automatic_tick_lock = threading.Lock()
_automatic_freshness_cursor = 0


class AutomaticScheduleBusy(RuntimeError):
    pass


@contextmanager
def _automatic_tick_guard(*, blocking=False):
    if not _automatic_tick_lock.acquire(blocking=blocking):
        raise AutomaticScheduleBusy("An automatic schedule check is already running")
    lock_fd = None
    lock_module = None
    try:
        if desktop_vault.is_cloud_enabled() and os.name == "posix":
            data_dir = Path("data")
            vault_dir = data_dir / ".vault"
            lock_path = vault_dir / ".automatic-schedules.lock"
            if data_dir.is_symlink() or vault_dir.is_symlink() or lock_path.is_symlink():
                raise desktop_vault.DesktopVaultError("Automatic schedule lock path is redirected")
            if data_dir.resolve() != data_dir.absolute() or vault_dir.resolve() != vault_dir.absolute():
                raise desktop_vault.DesktopVaultError("Automatic schedule lock path is redirected")
            import fcntl

            lock_module = fcntl
            flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
            lock_fd = os.open(lock_path, flags, 0o600)
            if not stat.S_ISREG(os.fstat(lock_fd).st_mode):
                raise desktop_vault.DesktopVaultError("Automatic schedule lock is not a regular file")
            try:
                flock_flags = lock_module.LOCK_EX
                if not blocking:
                    flock_flags |= lock_module.LOCK_NB
                lock_module.flock(lock_fd, flock_flags)
            except BlockingIOError as error:
                raise AutomaticScheduleBusy("An automatic schedule check is already running") from error
        yield
    finally:
        try:
            if lock_fd is not None:
                try:
                    if lock_module is not None:
                        lock_module.flock(lock_fd, lock_module.LOCK_UN)
                finally:
                    os.close(lock_fd)
        finally:
            _automatic_tick_lock.release()


@app.post("/desktop/reusable-workflows/automatic-schedules/tick")
def run_due_automatic_workflow(request: Request, spec: Optional[AutomaticScheduleTickSpec] = None):
    try:
        with _automatic_tick_guard():
            return _run_due_automatic_workflow(request, spec)
    except AutomaticScheduleBusy as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


def _run_due_automatic_workflow(request: Request, spec: Optional[AutomaticScheduleTickSpec] = None):
    global _automatic_freshness_cursor
    user = _reusable_workflow_user(request)
    now = datetime.now(timezone.utc)
    records = _automatic_schedules(user)
    interrupted = next((item for item in records if item["state"] == "running"), None)
    if interrupted:
        connection_inflight = interrupted.get("connection_inflight")
        if connection_inflight and connection_inflight.get("downstream_run_id"):
            downstream_run_id = connection_inflight["downstream_run_id"]
            if re.fullmatch(r"workflowrun_[0-9a-f]{32}", downstream_run_id):
                history_path = HISTORY_DIR / f"{downstream_run_id}.json"
                if desktop_vault.exists(history_path):
                    downstream_run = _read_record(history_path)
                    if _automatic_completed_run_is_intact(downstream_run, interrupted["id"], user):
                        _acknowledge_automatic_connection(
                            interrupted, connection_inflight["queue_id"], downstream_run_id, downstream_run,
                        )
                        interrupted["state"] = "active"
                        interrupted["last_result"] = {
                            "status": "connection_recovered", "at": now.isoformat(),
                            "run_id": downstream_run_id,
                            "message": "A completed connected run was verified and removed from the backlog.",
                        }
                        _write_record(RECIPES_DIR / f"{interrupted['id']}.json", interrupted)
                        return {"schedule": _public_automatic_schedule(interrupted)}
        inflight = interrupted.get("folder_inflight")
        if inflight and inflight.get("recovery_protocol") == 1:
            run_id = inflight.get("run_id")
            if run_id is None:
                interrupted.pop("folder_inflight")
                interrupted["state"] = "active"
                interrupted["last_result"] = {
                    "status": "recovered", "at": now.isoformat(),
                    "message": "The input was interrupted before execution began; it will be checked again.",
                }
                _write_record(RECIPES_DIR / f"{interrupted['id']}.json", interrupted)
                return {"schedule": _public_automatic_schedule(interrupted)}
            if (re.fullmatch(r"workflowrun_[0-9a-f]{32}", run_id)
                    and not interrupted.get("output_folder") and not interrupted.get("incremental_key")):
                history_path = HISTORY_DIR / f"{run_id}.json"
                if desktop_vault.exists(history_path):
                    run = _read_record(history_path)
                    if (run.get("type") == "reusable_workflow_run" and _record_is_owned(run, user)
                            and run.get("automatic_schedule_id") == interrupted["id"]
                            and run.get("workflow_id") == interrupted["workflow_id"]
                            and run.get("status") == "completed"):
                        output = Path(run["output_path"]) if run.get("output_path") else OUTPUTS_DIR / f"{run_id}.branchpack"
                        expected = [OUTPUTS_DIR / f"{run_id}{suffix}" for suffix in (".csv", ".xlsx", ".branchpack")]
                        if (output in expected and desktop_vault.exists(output)
                                and isinstance(run.get("output_sha256"), str)
                                and re.fullmatch(r"[0-9a-f]{64}", run["output_sha256"])):
                            try:
                                output_hash = hashlib.sha256(desktop_vault.read_bytes(output)).hexdigest()
                            except (OSError, desktop_vault.DesktopVaultError):
                                logger.exception("Could not verify an interrupted workflow output")
                            else:
                                if not secrets.compare_digest(output_hash, run["output_sha256"]):
                                    interrupted["state"] = "paused"
                                    interrupted["last_result"] = {
                                        "status": "interrupted", "at": now.isoformat(),
                                        "message": "The stored output does not match the recorded run; inspect history before resuming.",
                                    }
                                    _write_record(RECIPES_DIR / f"{interrupted['id']}.json", interrupted)
                                    return {"schedule": _public_automatic_schedule(interrupted)}
                                interrupted["folder_ledger"][inflight["key"]] = inflight["signature"]
                                interrupted.pop("folder_inflight")
                                interrupted["state"] = "active"
                                interrupted["last_result"] = {
                                    "status": "recovered", "at": now.isoformat(), "run_id": run_id,
                                    "input_name": inflight["name"],
                                    "message": "A completed vault output was verified; the input will not be rerun.",
                                }
                                _write_record(RECIPES_DIR / f"{interrupted['id']}.json", interrupted)
                                return {"schedule": _public_automatic_schedule(interrupted)}
        helper_inflight = interrupted.get("helper_inflight")
        if helper_inflight:
            helper_run_id = helper_inflight.get("run_id")
            if helper_run_id is None:
                interrupted.pop("helper_inflight", None)
                interrupted["state"] = "active"
                interrupted["last_result"] = {
                    "status": "recovered", "at": now.isoformat(),
                    "message": "A local-folder input was interrupted before execution; it remains queued for retry.",
                }
                _write_record(RECIPES_DIR / f"{interrupted['id']}.json", interrupted)
                return {"schedule": _public_automatic_schedule(interrupted)}
            if re.fullmatch(r"workflowrun_[0-9a-f]{32}", str(helper_run_id)):
                helper_run_path = HISTORY_DIR / f"{helper_run_id}.json"
                if desktop_vault.exists(helper_run_path):
                    helper_run = _read_record(helper_run_path)
                    output_path = (
                        OUTPUTS_DIR / f"{helper_run_id}.branchpack"
                        if helper_run.get("output_manifest") else Path(helper_run.get("output_path", ""))
                    )
                    allowed_outputs = {
                        OUTPUTS_DIR / f"{helper_run_id}{suffix}"
                        for suffix in (".csv", ".xlsx", ".branchpack")
                    }
                    output_hash = helper_run.get("output_sha256")
                    if (
                        helper_run.get("type") == "reusable_workflow_run"
                        and helper_run.get("status") == "completed"
                        and helper_run.get("automatic_schedule_id") == interrupted["id"]
                        and _record_is_owned(helper_run, user)
                        and output_path in allowed_outputs
                        and desktop_vault.exists(output_path)
                        and isinstance(output_hash, str)
                        and re.fullmatch(r"[0-9a-f]{64}", output_hash)
                        and secrets.compare_digest(
                            hashlib.sha256(desktop_vault.read_bytes(output_path)).hexdigest(),
                            output_hash,
                        )
                    ):
                        interrupted["helper_queue"] = [
                            item for item in interrupted.get("helper_queue", [])
                            if item.get("id") != helper_inflight.get("queue_id")
                        ]
                        interrupted.pop("helper_inflight", None)
                        interrupted["state"] = "active"
                        interrupted["next_due"] = _automatic_next_due(interrupted, now)
                        interrupted["last_result"] = {
                            "status": "recovered", "at": now.isoformat(), "run_id": helper_run_id,
                            "message": "The completed local-folder workflow output was verified; the input was not repeated.",
                        }
                        _write_record(RECIPES_DIR / f"{interrupted['id']}.json", interrupted)
                        return {"schedule": _public_automatic_schedule(interrupted)}
        interrupted["state"] = "paused"
        interrupted["last_result"] = {
            "status": "interrupted", "at": now.isoformat(),
            "message": "A scheduled run was interrupted; inspect run history before resuming.",
        }
        _write_record(RECIPES_DIR / f"{interrupted['id']}.json", interrupted)
        return {"schedule": _public_automatic_schedule(interrupted)}
    _recover_automatic_connection_outboxes(user)
    records = _automatic_schedules(user)
    due = [item for item in records if item["state"] == "active" and not item.get("connection_outbox_runs")
           and (item.get("connection_queue")
                or (not item.get("connection_from") and datetime.fromisoformat(item["next_due"]) <= now))]
    record = min(due, key=lambda item: (item.get("last_checked", ""), item["next_due"], item["id"])) if due else None
    if record is None:
        monitored = [item for item in records if item["state"] == "active" and item.get("freshness_hours") is not None]
        if monitored:
            item = monitored[_automatic_freshness_cursor % len(monitored)]
            _automatic_freshness_cursor += 1
            issues = workflow_folder_inputs.freshness_issues(item["inputs"], now.timestamp(), item["freshness_hours"])
            previous = item.get("freshness_alert", {}).get("issues", [])
            if issues != previous:
                if issues:
                    item["freshness_alert"] = {"at": now.isoformat(), "issues": issues}
                else:
                    item.pop("freshness_alert", None)
                _write_record(RECIPES_DIR / f"{item['id']}.json", item)
                return {"schedule": _public_automatic_schedule(item),
                        "freshness_event": "warning" if issues else "resolved"}
        return {"schedule": None}
    path = RECIPES_DIR / f"{record['id']}.json"
    record["last_checked"] = now.isoformat()
    helper = record.get("local_helper")
    helper_sources = helper.get("sources", []) if isinstance(helper, dict) else []
    helper_item = (record.get("helper_queue") or [None])[0] if helper_sources else None
    if helper_sources and helper_item is None:
        record["next_due"] = _automatic_next_due(record, now)
        record["last_result"] = {"status": "no_changes", "at": now.isoformat()}
        _write_record(path, record)
        return {"schedule": _public_automatic_schedule(record)}
    if record.get("output_folder"):
        try:
            identity = workflow_schedule_files.folder_identity(record["output_folder"])
            if not record.get("output_folder_identity") or identity != record["output_folder_identity"]:
                raise workflow_schedule_files.ScheduleFileError("Reauthorize the delivery folder before resuming.")
        except workflow_schedule_files.ScheduleFileError as error:
            record["state"] = "paused"
            record["last_result"] = {"status": "folder_reauthorization_required", "at": now.isoformat(),
                                     "message": str(error)}
            _write_record(path, record)
            return {"schedule": _public_automatic_schedule(record)}
    password = (spec.passphrases.get(record["id"]) if spec else None) if record.get("delivery_format") == "encrypted_zip" else None
    if password is None and record.get("delivery_format") == "encrypted_zip":
        password = record.get("zip_passphrase")
    if record.get("delivery_format") == "encrypted_zip" and not _valid_encrypted_zip_password(password):
        record["state"] = "paused"
        record["last_result"] = {
            "status": "passphrase_required", "at": now.isoformat(),
            "message": "Enter the ZIP passphrase for this app session and resume the schedule.",
        }
        _write_record(path, record)
        return {"schedule": _public_automatic_schedule(record)}
    record["state"] = "running"
    record["last_started"] = now.isoformat()
    if helper_item:
        helper_item["attempts"] = helper_item.get("attempts", 0) + 1
        record["helper_inflight"] = {
            "queue_id": helper_item["id"], "fingerprint": helper_item["fingerprint"], "run_id": None,
        }
    connection_item = (record.get("connection_queue") or [None])[0]
    if connection_item:
        connection_item["attempts"] = connection_item.get("attempts", 0) + 1
        connection_item["last_attempt_at"] = now.isoformat()
        connection_item["last_error"] = None
        record["connection_inflight"] = {
            "queue_id": connection_item["id"], "upstream_run_id": connection_item["upstream_run_id"],
            "downstream_run_id": None,
        }
    _write_record(path, record)
    created = []
    candidate = None
    run = None
    try:
        workflow = _reusable_workflow_record(record["workflow_id"], user)
        if workflow.get("status") != "approved":
            raise HTTPException(status_code=409, detail="The scheduled workflow version is no longer approved")
        inputs = list(record["inputs"])
        if connection_item:
            _automatic_schedule_record(connection_item["upstream_schedule_id"], user)
            upstream_run = _read_record(HISTORY_DIR / f"{connection_item['upstream_run_id']}.json")
            data, _ = _read_automatic_connection_output(upstream_run, user, connection_item.get("output_name"))
            if upstream_run.get("output_sha256") != connection_item.get("sha256"):
                raise HTTPException(status_code=409, detail="The connected upstream output digest no longer matches its queue record")
            snapshot = UPLOAD_DIR / f"workflowconnection_{connection_item['id']}.csv"
            desktop_vault.write_encrypted_bytes(snapshot, data)
            _write_file_owner(snapshot, user)
            _write_record(Path(str(snapshot) + ".meta.json"), {
                "owner": {"user_id": str(user["id"])}, "automatic_schedule_id": record["id"],
                "connection_id": connection_item["connection_id"], "upstream_run_id": connection_item["upstream_run_id"],
            })
            inputs[0] = {**inputs[0], "kind": "vault", "path": str(snapshot), "sheet_name": None}
        if helper_item:
            for index, snapshot_path in helper_item["snapshots"].items():
                input_index = int(index)
                if input_index < 0 or input_index >= len(inputs):
                    raise HTTPException(status_code=409, detail="The local-folder queue no longer matches this schedule")
                inputs[input_index] = {
                    **inputs[input_index], "kind": "vault", "path": snapshot_path,
                    "sheet_name": None,
                }
        large_csv = record.get("large_csv_inputs") is True
        if large_csv:
            try:
                workflow_large_inputs.validate_workflow(workflow, inputs)
                workflow_large_inputs.check_resources([UPLOAD_DIR, OUTPUTS_DIR])
            except strict_workflow.WorkflowValidationError as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
        if "folder_ledger" in record:
            try:
                candidate, present = workflow_folder_inputs.next_changed(
                    inputs, record["folder_ledger"],
                    lambda item: (workflow_sqlite.snapshot(item["path"], item.get("table_name"))
                                  if item["kind"] == "sqlite"
                                  else _reusable_workflow_input(item["path"], user, item.get("sheet_name"))[0]),
                    allow_large_csv=large_csv,
                    resource_check=_check_large_schedule_resources if large_csv else None,
                    after_key=record.get("folder_cursor"),
                    preferred_key=record.get("folder_retry_key"),
                )
            except workflow_folder_inputs.FolderWaiting as error:
                record["state"] = "active"
                record["last_result"] = {"status": "waiting", "at": datetime.now(timezone.utc).isoformat(), "message": str(error)}
                _write_record(path, record)
                return {"schedule": _public_automatic_schedule(record)}
            if candidate is None:
                record["folder_ledger"] = {key: value for key, value in record["folder_ledger"].items() if key in present}
                record["next_due"] = _automatic_next_due(record, datetime.now(timezone.utc))
                record["state"] = "active"
                record["last_result"] = {"status": "no_changes", "at": datetime.now(timezone.utc).isoformat()}
                _write_record(path, record)
                return {"schedule": _public_automatic_schedule(record)}
            inputs = [{**item, "path": candidate["names"][index]} if item["kind"] == "folder" else item
                      for index, item in enumerate(inputs)]
            record["folder_inflight"] = {"key": candidate["key"], "signature": candidate["signature"], "recovery_protocol": 1,
                                         "name": Path(candidate["names"][0]).name}
            record["folder_cursor"] = candidate["key"]
            _write_record(path, record)
        paths, columns = _automatic_schedule_inputs(
            inputs, user, created, candidate["contents"] if candidate else None, record["id"],
            allow_large_csv=large_csv,
        )
        helper_sqlite_indexes = {
            source["input_index"] for source in (record.get("local_helper") or {}).get("sources", [])
            if source.get("kind") == "sqlite"
        }
        formats = [
            "sqlite" if item["kind"] == "sqlite" or index in helper_sqlite_indexes
            else Path(item["path"]).suffix.lower().lstrip(".")
            for index, item in enumerate(inputs)
        ]
        if columns != record.get("input_columns") or formats != record.get("input_formats"):
            record["state"] = "paused"
            record["last_result"] = {
                "status": "schema_review_required", "at": datetime.now(timezone.utc).isoformat(),
                "message": "Input columns changed or file format changed. Review and approve the new schema before retrying.",
            }
            if candidate:
                record["folder_retry_key"] = candidate["key"]
                record.pop("folder_inflight", None)
            _write_record(path, record)
            return {"schedule": _public_automatic_schedule(record)}
        preview = _automatic_schedule_review(workflow, inputs, paths, record["column_mapping"], request, allow_large_csv=large_csv)
        if large_csv:
            try:
                workflow_large_inputs.check_resources([UPLOAD_DIR, OUTPUTS_DIR])
            except strict_workflow.WorkflowValidationError as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
        scheduled_review = jwt.decode(preview["review_token"], _reusable_workflow_key(), algorithms=["HS256"])
        scheduled_review["automatic_schedule_id"] = record["id"]
        if connection_item:
            scheduled_review["automatic_connection"] = {
                "connection_id": connection_item["connection_id"], "queue_id": connection_item["id"],
                "upstream_schedule_id": connection_item["upstream_schedule_id"],
                "upstream_run_id": connection_item["upstream_run_id"],
                "output_name": connection_item.get("output_name"), "sha256": connection_item["sha256"],
            }
            record["connection_inflight"]["downstream_run_id"] = scheduled_review["run_id"]
            _write_record(path, record)
        if candidate:
            scheduled_review["automatic_input_names"] = [Path(name).name for name in candidate["names"]]
            record["folder_inflight"]["run_id"] = scheduled_review["run_id"]
            _write_record(path, record)
        if helper_item:
            record["helper_inflight"]["run_id"] = scheduled_review["run_id"]
            _write_record(path, record)
        response = run_reusable_workflow(workflow["id"], ReusableWorkflowRunSpec(
            review_token=jwt.encode(scheduled_review, _reusable_workflow_key(), algorithm="HS256"),
            confirm=True, accept_quality_failures=False,
        ), request)
        payload = json.loads(response.body) if isinstance(response, JSONResponse) else response
        run = payload["run"]
        record["last_result"] = {"status": run["status"], "at": datetime.now(timezone.utc).isoformat(),
                                 "run_id": run["id"]}
        warning_count = sum(finding.get("severity") == "warn" for finding in run.get("quality_findings", []))
        if warning_count:
            record["last_result"]["quality_warnings"] = warning_count
        if candidate:
            record["last_result"]["input_name"] = Path(candidate["names"][0]).name
        if run["status"] == "completed" and record.get("incremental_key"):
            try:
                _, output_table = _reusable_workflow_input(
                    run["output_path"], user, run.get("sheet_name"), roots=(OUTPUTS_DIR,),
                )
                ledger, counts = workflow_reconciliation.preview(
                    record.get("incremental_ledger"), "file", record["incremental_key"],
                    candidate["key"] if candidate else "single input", output_table,
                )
                report = {"key": record["incremental_key"], "counts": counts,
                          "input": candidate["key"] if candidate else "single input"}
                run["change_report"] = report
                _write_record(HISTORY_DIR / f"{run['id']}.json", run)
                record["incremental_ledger"] = ledger
                record["last_result"]["change_report"] = report
            except (HTTPException, strict_workflow.WorkflowValidationError, OSError, desktop_vault.DesktopVaultError) as error:
                logger.warning("Could not create automatic workflow change report: %s", error)
                record["state"] = "paused"
                record["last_result"]["status"] = "change_report_failed"
                reason = f": {error}" if isinstance(error, strict_workflow.WorkflowValidationError) else "."
                record["last_result"]["message"] = f"The output was created, but its change report failed{reason} Inspect history before retrying."
                run["connection_gate"] = {
                    "status": "failed", "evaluated_at": datetime.now(timezone.utc).isoformat(),
                    "failed_check": "configured_change_report",
                }
                _write_record(HISTORY_DIR / f"{run['id']}.json", run)
                if connection_item:
                    connection_item["last_error"] = record["last_result"]["message"]
                _write_record(path, record)
                return {"schedule": _public_automatic_schedule(record)}
        if run["status"] == "completed":
            run_path = HISTORY_DIR / f"{run['id']}.json"
            _prepare_automatic_connection_outbox(run_path, run, record)
            if connection_item:
                _acknowledge_automatic_connection(record, connection_item["id"], run["id"], run)
                record["last_result"]["connection"] = run["connection"]
            record["last_success_at"] = run.get("finished_at") or datetime.now(timezone.utc).isoformat()
            try:
                started = datetime.fromisoformat(run["started_at"])
                finished = datetime.fromisoformat(record["last_success_at"])
                record["last_duration_seconds"] = max(0, round((finished - started).total_seconds(), 2))
            except (KeyError, TypeError, ValueError):
                record["last_duration_seconds"] = None
        if run["status"] == "completed" and record.get("warn_unmatched_joins"):
            unmatched = sum(step.get("unmatched_rows", 0) for step in run.get("steps", [])
                            if step.get("action") == "join")
            if unmatched:
                record["last_result"]["status"] = "relationship_warning"
                record["last_result"]["message"] = (
                    f"{unmatched} join-stage row(s) had no match; inspect the run history."
                )
                record["last_relationship_warning"] = {
                    "run_id": run["id"], "at": record["last_result"]["at"], "unmatched_rows": unmatched,
                }
            else:
                record.pop("last_relationship_warning", None)
        if run["status"] != "completed":
            record["state"] = "paused"
            record["last_result"]["message"] = "The run was stopped by data-quality rules; review the run before resuming."
            run["connection_gate"] = {
                "status": "failed", "evaluated_at": datetime.now(timezone.utc).isoformat(),
                "failed_check": "blocking_quality_rules" if run["status"] == "blocked" else "workflow_completed",
            }
            _write_record(HISTORY_DIR / f"{run['id']}.json", run)
            if connection_item:
                connection_item["last_error"] = record["last_result"]["message"]
        else:
            if helper_item:
                record["helper_queue"] = [
                    item for item in record.get("helper_queue", [])
                    if item.get("id") != helper_item["id"]
                ]
                record.pop("helper_inflight", None)
            if candidate:
                record["folder_ledger"][candidate["key"]] = candidate["signature"]
                _write_record(path, record)
            else:
                record["next_due"] = _automatic_next_due(record, datetime.now(timezone.utc))
            record["state"] = "active"
            helper_delivery = (
                record.get("local_helper", {}).get("delivery_folder")
                if isinstance(record.get("local_helper"), dict) else None
            )
            if record.get("output_folder") or helper_delivery:
                try:
                    if run.get("output_manifest"):
                        selected = record["delivery_outputs"]
                        available = {item["name"] for item in run["output_manifest"]}
                        if not selected or not set(selected).issubset(available):
                            raise workflow_schedule_files.ScheduleFileError("The selected outputs are unavailable.")
                        source = desktop_vault.read_bytes(OUTPUTS_DIR / f"{run['id']}.branchpack")
                        buffer = io.BytesIO()
                        with zipfile.ZipFile(io.BytesIO(source)) as input_archive:
                            if record.get("delivery_format") == "encrypted_zip":
                                with pyzipper.AESZipFile(buffer, "w", compression=pyzipper.ZIP_DEFLATED) as archive:
                                    archive.setpassword(password.encode("utf-8"))
                                    archive.setencryption(pyzipper.WZ_AES, nbits=256)
                                    for name in selected:
                                        archive.writestr(f"{name}.csv", input_archive.read(f"{name}.csv"))
                            else:
                                with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                                    for name in selected:
                                        archive.writestr(f"{name}.csv", input_archive.read(f"{name}.csv"))
                        data = buffer.getvalue()
                        filename = f"{run['id']}.zip"
                        if helper_delivery:
                            delivered = _queue_local_helper_delivery(
                                record, user, filename, data=data, run_id=run["id"],
                            )
                        else:
                            delivered = _tracked_workflow_delivery(
                                record["output_folder"], filename, data,
                                record["output_folder_identity"], user,
                            )
                    else:
                        output_path = Path(run["output_path"])
                        filename = output_path.name
                        if record.get("delivery_format") == "encrypted_zip":
                            data = desktop_vault.read_bytes(output_path)
                            buffer = io.BytesIO()
                            with pyzipper.AESZipFile(buffer, "w", compression=pyzipper.ZIP_DEFLATED) as archive:
                                archive.setpassword(password.encode("utf-8"))
                                archive.setencryption(pyzipper.WZ_AES, nbits=256)
                                archive.writestr("export" + output_path.suffix.lower(), data)
                            data = buffer.getvalue()
                            filename += ".zip"
                            if helper_delivery:
                                delivered = _queue_local_helper_delivery(
                                    record, user, filename, data=data, run_id=run["id"],
                                )
                            else:
                                delivered = _tracked_workflow_delivery(
                                    record["output_folder"], filename, data,
                                    record["output_folder_identity"], user,
                                )
                        elif helper_delivery:
                            delivered = _queue_local_helper_delivery(
                                record, user, filename, source_path=output_path,
                                run_id=run["id"],
                            )
                        else:
                            data = desktop_vault.read_bytes(output_path)
                            delivered = _tracked_workflow_delivery(
                                record["output_folder"], filename, data,
                                record["output_folder_identity"], user,
                            )
                    record["last_result"]["delivery_path"] = (
                        f"queued for local helper: {delivered}" if helper_delivery else delivered
                    )
                except (workflow_schedule_files.ScheduleFileError, OSError, RuntimeError, ValueError, KeyError, zipfile.BadZipFile) as error:
                    record["state"] = "paused"
                    record["last_result"]["status"] = "delivery_failed"
                    record["last_result"]["message"] = str(error) if isinstance(error, workflow_schedule_files.ScheduleFileError) else "Could not create or save the encrypted ZIP."
    except (HTTPException, workflow_schedule_files.ScheduleFileError, OSError, desktop_vault.DesktopVaultError) as error:
        logger.warning("Automatic workflow schedule stopped: %s", error)
        message = error.detail if isinstance(error, HTTPException) and isinstance(error.detail, str) else str(error)
        record["state"] = "paused"
        record["last_result"] = {"status": "failed", "at": datetime.now(timezone.utc).isoformat(), "message": message}
        if connection_item:
            connection_item["last_error"] = message
    if helper_item and record.get("state") != "running":
        record.pop("helper_inflight", None)
    if candidate and record["state"] == "active":
        record.pop("folder_inflight", None)
        record.pop("folder_retry_key", None)
    _write_record(path, record)
    if run and run.get("status") == "completed" and run.get("connection_gate", {}).get("status") == "passed":
        _dispatch_automatic_connection_outbox(
            HISTORY_DIR / f"{run['id']}.json", run, user, source_record=record,
        )
        _write_record(path, record)
    return {"schedule": _public_automatic_schedule(record)}


@app.get("/desktop/reusable-workflows/history")
def list_reusable_workflow_history(request: Request):
    user = _reusable_workflow_user(request)
    records = []
    for path in _record_files(HISTORY_DIR, "workflowrun_*.json"):
        try:
            record = _read_record(path)
        except (OSError, ValueError, desktop_vault.DesktopVaultError) as error:
            logger.exception("Could not read protected workflow history")
            raise HTTPException(status_code=500, detail="Could not read workflow history") from error
        if record.get("type") == "reusable_workflow_run" and _record_is_owned(record, user):
            records.append(record)
    return {"history": sorted(records, key=lambda item: item["started_at"], reverse=True)}


@app.post("/desktop/reusable-workflows/history/{run_id}/delete")
def delete_reusable_workflow_run(run_id: str, spec: ReusableWorkflowApprovalSpec, request: Request):
    user = _reusable_workflow_user(request)
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm deletion of the run and its vault output")
    if not re.fullmatch(r"workflowrun_[0-9a-f]{32}", run_id):
        raise HTTPException(status_code=404, detail="Run not found")
    history_path, run = _owned_record(HISTORY_DIR, run_id, user)
    if run.get("type") != "reusable_workflow_run" or run.get("id") != run_id:
        raise HTTPException(status_code=404, detail="Run not found")
    if any(item.get("status") != "queued" for item in run.get("connection_outbox", [])):
        raise HTTPException(status_code=409, detail="This run still has connection outbox deliveries awaiting dispatch")
    for schedule in _automatic_schedules(user):
        if run_id in schedule.get("connection_outbox_runs", {}):
            raise HTTPException(status_code=409, detail="This run is still tracked by the durable connection outbox")
        queued_runs = [
            item.get("upstream_run_id")
            for item in [*schedule.get("connection_queue", []), *schedule.get("connection_dead_letters", [])]
        ]
        if (run_id in queued_runs
                or (schedule.get("last_connection") or {}).get("upstream_run_id") == run_id):
            raise HTTPException(status_code=409, detail="This run is referenced by a connected queue, archive or latest lineage record")
    for other_path in _record_files(HISTORY_DIR, "workflowrun_*.json"):
        other = _read_record(other_path)
        if (_record_is_owned(other, user)
                and other.get("connection", {}).get("upstream_run_id") == run_id):
            raise HTTPException(status_code=409, detail="This run is referenced by downstream run lineage")
    if run.get("status") not in {"completed", "failed", "blocked"}:
        raise HTTPException(status_code=409, detail="Started or interrupted runs cannot be deleted")
    bundle = OUTPUTS_DIR / f"{run_id}.branchpack"
    if run["status"] == "failed" and desktop_vault.exists(bundle):
        raise HTTPException(status_code=409, detail="Review and remove the incomplete run bundle before deleting this history")
    paths = [OUTPUTS_DIR / f"{run_id}{suffix}" for suffix in (".csv", ".xlsx", ".branchpack")]
    output_path = run.get("output_path")
    if output_path is not None and (not isinstance(output_path, str) or Path(output_path) not in paths[:2]):
        raise HTTPException(status_code=409, detail="The run has an unexpected output path; deletion was not started")
    targets = paths + [path.with_name(path.name + ".meta.json") for path in paths]
    used_path = HISTORY_DIR / f"workflowused_{run_id.removeprefix('workflowrun_')}.json"
    if any(path.is_symlink() or desktop_vault.encrypted_path(path).is_symlink()
           for path in [history_path, used_path, *targets]):
        raise HTTPException(status_code=409, detail="Run files are redirected; deletion was not started")
    try:
        if not desktop_vault.exists(used_path):
            _write_record(used_path, {"type": "used_workflow_review"})
        for path in targets:
            desktop_vault.delete(path)
        desktop_vault.delete(history_path)
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not delete workflow run and output")
        raise HTTPException(status_code=500, detail="Deletion was incomplete; some output files may have been removed. Retry deletion.") from error
    return {"deleted": True}


def _automatic_retention_candidates(spec, user):
    _, schedule = _automatic_schedule_record(spec.schedule_id, user)
    if spec.mode not in {"age", "count"} or not 1 <= spec.value <= 10000:
        raise HTTPException(status_code=400, detail="Choose a positive retention age or count")
    try:
        records = []
        for root, pattern in ((RECIPES_DIR, "*.json"), (HISTORY_DIR, "*.json"), (INSPECTIONS_DIR, "*.json"),
                              (UPLOAD_DIR, "*.meta.json"), (OUTPUTS_DIR, "*.meta.json")):
            for path in _record_files(root, pattern):
                records.append((path, read_inspection(path) if root == INSPECTIONS_DIR else _read_record(path)))
        for path in _record_files(UPLOAD_DIR, "*.json"):
            if not path.name.endswith(".meta.json") and desktop_vault.exists(path.with_suffix(".csv")):
                records.append((path, _read_record(path)))
        runs = [(path, value) for path, value in records
                if path.parent == Path(HISTORY_DIR) and isinstance(value, dict) and value.get("type") == "reusable_workflow_run"
                and value.get("status") == "completed" and value.get("automatic_schedule_id") == spec.schedule_id
                and _record_is_owned(value, user)]
        snapshots = []
        for path, value in records:
            match = re.fullmatch(r"(workflowinput_[0-9a-f]{32}\.(?:csv|tsv|json|parquet|xlsx))\.meta\.json", path.name)
            if (path.parent == Path(UPLOAD_DIR) and match and isinstance(value, dict) and value.get("automatic_schedule_id") == spec.schedule_id
                    and _record_is_owned(value, user)):
                source = path.with_name(match.group(1))
                if desktop_vault.exists(source):
                    snapshots.append((source, path, value))
        runs.sort(key=lambda item: item[1]["started_at"], reverse=True)
        snapshots.sort(key=lambda item: _record_mtime(item[0]), reverse=True)
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(days=spec.value) if spec.mode == "age" else None
        texts = [(path, json.dumps(value, ensure_ascii=False).casefold()) for path, value in records]
        candidates = []
        for index, (path, run) in enumerate(runs):
            started = datetime.fromisoformat(run["started_at"])
            if not (started <= cutoff if cutoff else index >= spec.value):
                continue
            reason = None
            if any(run["id"].casefold() in text for other, text in texts if other != path):
                reason = "Referenced by another saved record."
            candidates.append({"kind": "run", "identifier": run["id"], "at": run["started_at"], "blocked": reason})
        for index, (source, metadata_path, metadata) in enumerate(snapshots):
            created = datetime.fromtimestamp(_record_mtime(source), timezone.utc)
            if not (created <= cutoff if cutoff else index >= spec.value):
                continue
            reason = None
            if schedule["state"] == "running" or schedule.get("folder_inflight"):
                reason = "The schedule has an active or unresolved input."
            elif metadata.get("review_protected_until") and datetime.fromisoformat(metadata["review_protected_until"]) > now:
                reason = "A recent workflow review may still use this snapshot."
            elif any(source.name.casefold() in text for other, text in texts if other != metadata_path):
                reason = "Referenced by another saved record."
            candidates.append({"kind": "snapshot", "identifier": source.name, "at": created.isoformat(), "blocked": reason})
        return candidates
    except (OSError, ValueError, TypeError, KeyError, desktop_vault.DesktopVaultError, InspectionProtectionError) as error:
        logger.exception("Could not check automatic schedule retention")
        raise HTTPException(status_code=500, detail="Could not safely check retention references") from error


@app.post("/desktop/reusable-workflows/retention/preview")
def preview_automatic_retention(spec: AutomaticScheduleRetentionSpec, request: Request):
    return {"candidates": _automatic_retention_candidates(spec, _reusable_workflow_user(request))}


@app.post("/desktop/reusable-workflows/retention/remove")
def remove_automatic_retention_candidate(spec: AutomaticScheduleRetentionRemoveSpec, request: Request):
    user = _reusable_workflow_user(request)
    if not spec.confirm:
        raise HTTPException(status_code=400, detail="Confirm deletion of this item")
    candidates = _automatic_retention_candidates(spec, user)
    candidate = next((item for item in candidates if item["kind"] == spec.kind and item["identifier"] == spec.identifier), None)
    if not candidate or candidate["blocked"]:
        raise HTTPException(status_code=409, detail="This item is no longer eligible for retention cleanup")
    if spec.kind == "run":
        return delete_reusable_workflow_run(spec.identifier, ReusableWorkflowApprovalSpec(confirm=True), request)
    source = UPLOAD_DIR / spec.identifier
    metadata = source.with_name(source.name + ".meta.json")
    if any(path.is_symlink() or desktop_vault.encrypted_path(path).is_symlink() for path in (source, metadata)):
        raise HTTPException(status_code=409, detail="Snapshot files are redirected; deletion was not started")
    try:
        desktop_vault.delete(source)
        desktop_vault.delete(metadata)
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not remove the protected input snapshot")
        raise HTTPException(status_code=500, detail="Snapshot deletion was incomplete; inspect storage before retrying") from error
    return {"deleted": True}


@app.post("/recipes")
def save_recipe(spec: SaveRecipeSpec, request: Request):
    try:
        user = _recipe_auth_user(request)
        _require_recipe_sources_owned(
            spec.recipe.model_dump() if hasattr(spec.recipe, "model_dump") else spec.recipe.dict(),
            user,
        )
        # capture a snapshot of source columns for schema-drift detection
        src = spec.recipe.sources[0]["path"] if spec.recipe.sources else None
        expected_columns = []
        if src:
            profile = cleaner.profile(src)
            expected_columns = list(profile.keys())

        safe_name = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in spec.name).strip("_") or "recipe"
        rid = f"{safe_name}_{uuid4().hex[:8]}"
        dest = _recipe_path(rid)
        payload = {
            "id": rid,
            "name": spec.name,
            "created_at": datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),
            "status": "draft",
            "expected_columns": expected_columns,
            "recipe": spec.recipe.model_dump() if hasattr(spec.recipe, "model_dump") else spec.recipe.dict(),
        }
        if user:
            payload["owner"] = {
                "user_id": str(user["id"]),
                "username": user.get("username"),
                "email": user.get("email"),
            }
        _write_record(dest, payload)
        return {"id": rid, "path": str(dest)}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/recipes")
def list_recipes(request: Request):
    user = _recipe_auth_user(request)
    out = []
    for p in _record_files(RECIPES_DIR):
        try:
            data = _read_record(p)
            if data.get("type") in {"reusable_workflow", "reusable_workflow_schedule", "reusable_workflow_test_case", "reusable_workflow_automatic_schedule"}:
                continue
            if user:
                owner = data.get("owner") or {}
                if str(owner.get("user_id") or "") != str(user.get("id") or ""):
                    continue
            out.append(data)
        except desktop_vault.DesktopVaultError:
            logger.exception("Could not decrypt recipe record %s", p.name)
            raise HTTPException(status_code=500, detail="Could not decrypt a recipe record")
        except Exception:
            continue
    return {"recipes": out}


@app.get("/recipes/{rid}")
def get_recipe(rid: str, request: Request):
    p, data, _ = _load_recipe_for_request(rid, request)
    # sanitize loaded recipe: remove any cleaning steps that target metadata columns
    try:
        recipe = data.get("recipe") or {}
        steps = recipe.get("cleaning_steps") or []
        def _is_meta_column(col):
            try:
                if not col or not isinstance(col, str):
                    return False
                if col in cleaner.META_KEYS:
                    return True
                if col.startswith("_"):
                    return True
                return False
            except Exception:
                return False

        filtered = [s for s in steps if not (s and _is_meta_column(s.get("column")))]
        recipe["cleaning_steps"] = filtered
        data["recipe"] = recipe
    except Exception:
        pass
    return data


def _apply_step_preview(df, step, n=5):
    """Apply a best-effort preview of a single CleaningStep to up to `n` rows.
    Returns dict with `column`, `before`, `after` lists when applicable.
    """
    try:
        col = getattr(step, "column", None) or (step.get("column") if isinstance(step, dict) else None)
    except Exception:
        col = None
    if not col:
        return {"column": None}

    # take a small sample
    try:
        sample = df.head(n)
    except Exception:
        try:
            sample = df[:n]
        except Exception:
            return {"column": col, "before": [], "after": []}

    before_vals = []
    try:
        before_vals = [r.get(col) for r in (sample.to_dicts() if hasattr(sample, 'to_dicts') else list(sample.to_dict('records')))]
    except Exception:
        try:
            before_vals = [r.get(col) for r in sample]
        except Exception:
            before_vals = []

    action = getattr(step, "action", None) or (step.get("action") if isinstance(step, dict) else None)
    params = getattr(step, "params", None) or (step.get("params") if isinstance(step, dict) else {}) or {}

    after_vals = list(before_vals)
    try:
        if action in ("normalize",):
            # prefer unicode normalize when requested
            if params.get("unicode") or params.get("remove_diacritics"):
                df2 = _unicode_normalize_column(sample, col, form=params.get("form", "NFKC"), remove_diacritics=bool(params.get("remove_diacritics", False)))
            else:
                case = params.get("case", "lower")
                df2 = _string_transform_column(sample, col, case=case)
            after_vals = [r.get(col) for r in (df2.to_dicts() if hasattr(df2, 'to_dicts') else list(df2.to_dict('records')))]
        elif action in ("impute", "fill"):
            val = params.get("value") if params.get("value") is not None else ""
            df2 = _fill_null_column(sample, col, val, strategy=params.get("strategy"))
            after_vals = [r.get(col) for r in (df2.to_dicts() if hasattr(df2, 'to_dicts') else list(df2.to_dict('records')))]
        elif action in ("map",):
            mapping = params.get("mapping") or params.get("map") or {}
            if mapping:
                df2 = _map_values(sample, col, mapping)
                after_vals = [r.get(col) for r in (df2.to_dicts() if hasattr(df2, 'to_dicts') else list(df2.to_dict('records')))]
        elif action in ("regex_replace", "replace"):
            pattern = params.get("pattern") or params.get("old")
            repl = params.get("replace") or params.get("new")
            flags = params.get("flags")
            if pattern is not None and repl is not None:
                df2 = _regex_replace(sample, col, pattern, repl, flags=flags)
                after_vals = [r.get(col) for r in (df2.to_dicts() if hasattr(df2, 'to_dicts') else list(df2.to_dict('records')))]
        elif action in ("cast",):
            to_type = params.get("to") or params.get("type")
            if to_type:
                df2, info = _cast_column(sample, col, to_type, fmt=params.get("fmt"), errors=params.get("errors", "coerce"))
                try:
                    after_vals = [r.get(col) for r in (df2.to_dicts() if hasattr(df2, 'to_dicts') else list(df2.to_dict('records')))]
                except Exception:
                    pass
        elif action in ("drop_column",):
            # show removal by returning after as list of None
            after_vals = [None for _ in before_vals]
        else:
            # unknown action: leave after as before
            after_vals = list(before_vals)
    except Exception:
        after_vals = list(before_vals)

    # determine types for the preview column before/after when possible
    before_type = None
    after_type = None
    try:
        if hasattr(sample, 'columns') and col in (sample.columns if hasattr(sample, 'columns') else []):
            if _is_polars_df(sample):
                try:
                    before_type = str(sample.select(pl.col(col)).to_series().dtype)
                except Exception:
                    before_type = None
        elif isinstance(sample, list) and len(sample) > 0 and isinstance(sample[0], dict):
            try:
                v = sample[0].get(col)
                before_type = type(v).__name__ if v is not None else None
            except Exception:
                before_type = None
    except Exception:
        before_type = None

    try:
        if 'df2' in locals() and hasattr(df2, 'columns') and col in (df2.columns if hasattr(df2, 'columns') else []):
            if _is_polars_df(df2):
                try:
                    after_type = str(df2.select(pl.col(col)).to_series().dtype)
                except Exception:
                    after_type = None
        elif isinstance(df2, list) and len(df2) > 0 and isinstance(df2[0], dict):
            try:
                v = df2[0].get(col)
                after_type = type(v).__name__ if v is not None else None
            except Exception:
                after_type = None
    except Exception:
        after_type = None

    return {"column": col, "before": before_vals, "after": after_vals, "before_type": before_type, "after_type": after_type}




@app.get("/recipes/{rid}/explain", response_model=ExplainResponse)
def explain_recipe_endpoint(rid: str, request: Request, sample_rows: int = 5):
    """Return step-level explanations and small before/after samples for a saved recipe."""
    p, data, user = _load_recipe_for_request(rid, request)
    try:
        recipe_dict = data.get("recipe") or {}
        _require_recipe_sources_owned(recipe_dict, user)
        # coerce into Recipe model via recipe_schema if available
        from .recipe_schema import Recipe as RecipeModel
        recipe = RecipeModel(**recipe_dict) if isinstance(recipe_dict, dict) else RecipeModel(**recipe_dict)

        # build profile from first source
        src = recipe.sources[0]["path"] if recipe.sources else None
        profile = cleaner.profile(src) if src else {}
        explanations = explain_recipe(recipe, profile)

        # load dataframe sample for previews
        df = _read_table(src) if src else None
        previews = []
        for exp in explanations:
            step = exp.step
            preview = _apply_step_preview(df, step, n=int(sample_rows)) if df is not None else {"column": getattr(step, 'column', None)}
            previews.append({
                "step": step.model_dump() if hasattr(step, 'model_dump') else (step.dict() if hasattr(step, 'dict') else step),
                "reason": exp.reason,
                "confidence": exp.confidence,
                "preview": preview,
            })

        return {"id": rid, "explanations": previews}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/recipes/{rid}/approve")
def approve_recipe(rid: str, request: Request):
    p, data, _ = _load_recipe_for_request(rid, request)
    data["status"] = "approved"
    data["approved_at"] = datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
    _write_record(p, data)
    return {"id": rid, "status": "approved"}


@app.post("/recipes/{rid}/run")
def run_recipe(rid: str, request: Request, export_format: str = "csv"):
    p, data, user = _load_recipe_for_request(rid, request)
    recipe = data.get("recipe")
    _require_recipe_sources_owned(recipe, user)
    # ensure recipe is approved before allowing a run
    status = data.get("status")
    if status != "approved":
        raise HTTPException(status_code=403, detail="Recipe must be approved before running")

    # schema validation / drift check: compare stored expected_columns (snapshot at save time)
    expected_columns = data.get("expected_columns") or []
    if expected_columns:
        try:
            # find source path from recipe
            src_path = None
            try:
                src_path = recipe.get("sources", [])[0].get("path")
            except Exception:
                src_path = None
            if src_path:
                drift = cleaner.validate_schema(src_path, expected_columns)
                # If critical columns are missing, prevent run
                if not drift.get("ok"):
                    # provide details to caller
                    raise HTTPException(status_code=409, detail={"message": "Schema drift detected", "drift": drift})
                else:
                    # attach drift info (extra columns) as run warning
                    extra = drift.get("extra") or []
                    if extra:
                        # attach a warning to history record later
                        pass
        except HTTPException:
            raise
        except Exception:
            # if validation fails unexpectedly, treat as non-fatal but record warning
            pass

    # record run (only after approval)
    run_id = f"run_{uuid4().hex[:8]}"
    # metrics: per-recipe run started
    try:
        if RECIPE_RUNS is not None:
            RECIPE_RUNS.labels(recipe_id=rid, status='started').inc()
    except Exception:
        pass
    run_record = {
        "id": run_id,
        "recipe_id": rid,
        "started_at": datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),
        "status": "running",
        "export_format": export_format,
    }
    if user:
        run_record["owner"] = {"user_id": user.get("id"), "username": user.get("username"), "email": user.get("email")}
    history_path = HISTORY_DIR / f"{run_id}.json"
    _write_record(history_path, run_record)

    # run (apply)
    try:
        # normalize recipe dict back into Recipe model if needed
        recipe_obj = recipe
        if isinstance(recipe, dict):
            try:
                recipe_obj = Recipe.model_validate(recipe)  # pydantic v2
            except Exception:
                try:
                    recipe_obj = Recipe(**recipe)
                except Exception:
                    recipe_obj = recipe
        if user:
            recipe_obj.outputs = [{"path": str(OUTPUTS_DIR / f"run_{uuid4().hex}.csv")}]
        elif desktop_vault.is_initialized() and recipe_obj.outputs:
            recipe_obj.outputs[0]["path"] = _desktop_default_output(recipe_obj.outputs[0]["path"])
        result = cleaner.apply_recipe_from_spec(recipe_obj)
        _write_snapshot_owner(result, user)
        out_path = result.get("written") if isinstance(result, dict) else None
        diagnostics = result.get("diagnostics") if isinstance(result, dict) else None
        # Ensure output is copied into the canonical outputs directory so the
        # download endpoint (which restricts to outputs) can retrieve it.
        if out_path:
            try:
                out_p = Path(out_path)
                if not desktop_vault.exists(out_p):
                    # if runner returned a relative path that wasn't created,
                    # fallback to a canonical filename in outputs
                    out_path = str(OUTPUTS_DIR / f"{rid}_{run_id}.csv")
                else:
                    resolved_out = out_p.resolve()
                    outputs_root = OUTPUTS_DIR.resolve()
                    if not str(resolved_out).startswith(str(outputs_root)):
                        # copy into outputs dir to ensure restricted download can access
                        dest = OUTPUTS_DIR / f"{rid}_{run_id}_{out_p.name}"
                        try:
                            desktop_vault.copy_to_managed_output(resolved_out, dest)
                            out_path = str(dest)
                        except Exception:
                            if desktop_vault.is_initialized():
                                raise
                            # if copy fails, fall back to writing into outputs via _write_csv
                            try:
                                # attempt to read and rewrite using engine helpers
                                df_for_copy = _read_table(src)
                                _write_csv(df_for_copy, str(OUTPUTS_DIR / f"{rid}_{run_id}.csv"))
                                out_path = str(OUTPUTS_DIR / f"{rid}_{run_id}.csv")
                            except Exception:
                                out_path = str(OUTPUTS_DIR / f"{rid}_{run_id}.csv")
            except Exception:
                if desktop_vault.is_initialized():
                    raise
                out_path = str(OUTPUTS_DIR / f"{rid}_{run_id}.csv")
        else:
            out_path = str(OUTPUTS_DIR / f"{rid}_{run_id}.csv")
        # if export requested as xlsx, attempt conversion
        exported = out_path
        if export_format.lower() == "xlsx":
            try:
                from openpyxl import Workbook
                import csv as _csv

                wb = Workbook()
                ws = wb.active
                readable = desktop_vault.materialize(Path(out_path)) if desktop_vault.is_initialized() else Path(out_path)
                with readable.open(newline='', encoding='utf-8') as fh:
                    reader = _csv.reader(fh)
                    for r in reader:
                        ws.append(r)
                xlsx_path = str(Path(out_path).with_suffix('.xlsx'))
                staged = desktop_vault.stage_managed_output(Path(xlsx_path))
                _save_export_workbook(wb, staged)
                desktop_vault.publish_staged_output(staged, Path(xlsx_path))
                exported = xlsx_path
            except (desktop_vault.DesktopVaultError, OSError):
                raise
            except Exception as exc:
                # conversion failed; keep CSV but note warning
                run_record.setdefault("warnings", []).append(f"xlsx conversion failed: {exc}")
        elif export_format.lower() in ("pkl", "pandas", "sqlite", "sql"):
            try:
                tabular = _read_table(out_path)
                if export_format.lower() in ("pkl", "pandas"):
                    pkl_path = str(Path(out_path).with_suffix('.pkl'))
                    staged = desktop_vault.stage_managed_output(Path(pkl_path))
                    tabular.to_pandas().to_pickle(staged)
                    desktop_vault.publish_staged_output(staged, Path(pkl_path))
                    exported = pkl_path
                else:
                    import sqlite3
                    db_path = str(Path(out_path).with_suffix('.sqlite'))
                    staged = desktop_vault.stage_managed_output(Path(db_path))
                    if staged.exists():
                        staged.unlink()
                    names = list(tabular.columns)
                    con = sqlite3.connect(staged)
                    try:
                        quoted = ", ".join('"' + n.replace('"', '""') + '"' for n in names)
                        con.execute(f"CREATE TABLE data ({quoted})")
                        con.executemany(
                            f"INSERT INTO data VALUES ({','.join('?' for _ in names)})",
                            tabular.iter_rows(),
                        )
                        con.commit()
                    finally:
                        con.close()
                    desktop_vault.publish_staged_output(staged, Path(db_path))
                    exported = db_path
            except Exception as exc:
                run_record.setdefault("warnings", []).append(f"{export_format} export failed: {exc}")
                raise

        # finalize run record
        if user:
            _write_file_owner(Path(out_path), user)
            if exported != out_path:
                _write_file_owner(Path(exported), user)
        _seal_desktop_artifact(Path(out_path))
        if exported != out_path:
            _seal_desktop_artifact(Path(exported))
        run_record["status"] = "completed"
        run_record["finished_at"] = datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
        run_record["output_path"] = exported
        if diagnostics:
            run_record["diagnostics"] = diagnostics
        _write_record(history_path, run_record)
        # metrics: per-recipe run completed
        try:
            if RECIPE_RUNS is not None:
                RECIPE_RUNS.labels(recipe_id=rid, status='completed').inc()
        except Exception:
            pass
        return {"run": run_record}
    except Exception as e:
        run_record["status"] = "failed"
        run_record["error"] = str(e)
        run_record["finished_at"] = datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
        _write_record(history_path, run_record)
        # metrics: per-recipe run failed
        try:
            if RECIPE_RUNS is not None:
                RECIPE_RUNS.labels(recipe_id=rid, status='failed').inc()
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/history/snapshots/cleanup")
def cleanup_snapshots(spec: SnapshotCleanupSpec, request: Request):
    try:
        if _file_access_user(request) and current_account() is None:
            raise HTTPException(status_code=403, detail="Remote snapshot cleanup is not supported")
        res = cleaner.cleanup_snapshots(spec.days)
        return {"cleanup": res}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/history/snapshots/rollback")
def rollback_snapshot(spec: SnapshotRollbackSpec, request: Request):
    try:
        user = _file_access_user(request)
        if user and current_account() is None:
            raise HTTPException(status_code=403, detail="Remote snapshot rollback is not supported")
        snap = Path(spec.snapshot_path)
        # allow both absolute and snapshots dir-relative paths
        snaps_dir = snapshot_directory(HISTORY_DIR)
        if not desktop_vault.exists(snap):
            candidate = snaps_dir / spec.snapshot_path
            if desktop_vault.exists(candidate):
                snap = candidate
        if not desktop_vault.exists(snap):
            raise HTTPException(status_code=404, detail=f"Snapshot not found: {spec.snapshot_path}")
        if user:
            snap = _require_owned_file(str(snap), user, (snaps_dir,))

        # copy into outputs as a rollback artifact
        dest_name = spec.dest_name or f"rollback_snapshot_{uuid4().hex[:8]}_{snap.name}"
        if user and (Path(dest_name).name != dest_name or dest_name in {"", ".", ".."}):
            raise HTTPException(status_code=400, detail="Invalid rollback filename")
        dest_path = OUTPUTS_DIR / dest_name
        if user and (desktop_vault.exists(dest_path) or dest_path.is_symlink() or desktop_vault.encrypted_path(dest_path).is_symlink()):
            raise HTTPException(status_code=409, detail="Rollback output already exists")
        readable = desktop_vault.materialize(snap) if desktop_vault.is_initialized() else snap
        desktop_vault.copy_to_managed_output(readable, dest_path)
        _write_file_owner(dest_path, user)
        _seal_desktop_artifact(dest_path)

        record = {"rollback_snapshot": str(snap), "performed_at": datetime.now(timezone.utc).isoformat().replace('+00:00','Z'), "rollback_path": str(dest_path)}
        if user:
            record["owner"] = {"user_id": str(user["id"])}
        out = HISTORY_DIR / f"rollback_snapshot_{uuid4().hex[:8]}.json"
        _write_record(out, record)
        return {"rollback": record}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/recipes/{rid}/validate")
def validate_recipe_schema(rid: str, request: Request):
    p, data, user = _load_recipe_for_request(rid, request)
    try:
        expected = data.get("expected_columns") or []
        recipe = data.get("recipe") or {}
        _require_recipe_sources_owned(recipe, user)
        src = None
        try:
            src = recipe.get("sources", [])[0].get("path")
        except Exception:
            src = None
        if not src:
            raise HTTPException(status_code=400, detail="Recipe has no source path to validate against")
        res = cleaner.validate_schema(src, expected)
        return {"recipe_id": rid, "validation": res}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


class EncryptedDownloadSpec(BaseModel):
    password: str
    path: Optional[str] = None
    preview_csv: Optional[str] = None
    run_id: Optional[str] = None
    output_name: Optional[str] = None


def _valid_encrypted_zip_password(password):
    if not isinstance(password, str) or len(password) < 20:
        return False
    try:
        return len(password.encode("utf-8")) <= 1024
    except UnicodeEncodeError:
        return False


@app.post("/desktop/encrypted-download")
def encrypted_download(spec: EncryptedDownloadSpec, request: Request):
    cloud_account_mode = desktop_vault.is_cloud_enabled() and not _is_local_desktop_mode()
    if not desktop_vault.is_initialized() or not (remote_services.desktop_mode() or cloud_account_mode):
        raise HTTPException(status_code=404, detail="Encrypted downloads are unavailable for this backend")
    user = _file_access_user(request)
    if cloud_account_mode and not user:
        raise HTTPException(status_code=401, detail="Authenticated account required")
    if not _valid_encrypted_zip_password(spec.password):
        raise HTTPException(status_code=400, detail="Use a passphrase of at least 20 characters")
    if (spec.run_id is None) != (spec.output_name is None) or sum(
        value is not None for value in (spec.path, spec.preview_csv, spec.run_id)
    ) != 1:
        raise HTTPException(status_code=400, detail="Choose one output or preview")

    source = None
    preview = None
    if spec.path is not None:
        source = Path(_desktop_legacy_output(spec.path)).resolve()
        if user:
            _require_owned_file(str(source), user, (OUTPUTS_DIR, UPLOAD_DIR))
        if not any(source.is_relative_to(root.resolve()) for root in (OUTPUTS_DIR, UPLOAD_DIR)):
            raise HTTPException(status_code=403, detail="Download restricted to outputs or uploads directory")
        if not desktop_vault.exists(source):
            raise HTTPException(status_code=404, detail="File not found")
        extension = source.suffix.lower()
        if extension not in {".csv", ".xlsx", ".pkl", ".sqlite", ".parquet", ".json", ".txt"}:
            extension = ".bin"
    elif spec.run_id is not None and spec.output_name is not None:
        preview = _read_reusable_workflow_output(spec.run_id, spec.output_name, request)
        extension = ".csv"
    else:
        preview = spec.preview_csv.encode("utf-8")
        if len(preview) > 16 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Preview is too large for encrypted download")
        extension = ".csv"

    scratch, lock = desktop_vault.create_scratch()
    archive_path = scratch / "encrypted.zip"
    try:
        with pyzipper.AESZipFile(archive_path, "w", compression=pyzipper.ZIP_DEFLATED) as archive:
            archive.setpassword(spec.password.encode("utf-8"))
            archive.setencryption(pyzipper.WZ_AES, nbits=256)
            with archive.open("export" + extension, "w", force_zip64=True) as output:
                if source is not None:
                    desktop_vault.copy_plaintext_to(source, output)
                else:
                    shutil.copyfileobj(io.BytesIO(preview), output)
        return FileResponse(
            archive_path,
            filename="falconbroom-encrypted.zip",
            media_type="application/zip",
            headers={"Cache-Control": "no-store"},
            background=BackgroundTask(desktop_vault.release_scratch, scratch, lock),
        )
    except Exception:
        desktop_vault.release_scratch(scratch, lock)
        raise


@app.get("/download")
def download(path: str, request: Request):
    try:
        user = _file_access_user(request)
        if not path:
            raise HTTPException(status_code=400, detail="Missing path")
        path = _desktop_legacy_output(path)
        if desktop_vault.is_initialized():
            resolved = Path(path).resolve()
            if user:
                _require_owned_file(str(resolved), user, (OUTPUTS_DIR, UPLOAD_DIR))
            if not any(
                resolved.is_relative_to(root.resolve())
                for root in (OUTPUTS_DIR, UPLOAD_DIR)
            ):
                raise HTTPException(status_code=403, detail="Download restricted to outputs or uploads directory")
            if not desktop_vault.exists(resolved):
                raise HTTPException(status_code=404, detail="File not found")
            encrypted = desktop_vault.encrypted_path(resolved)
            if encrypted.is_file():
                if "range" not in request.headers:
                    import mimetypes
                    from urllib.parse import quote

                    stream, key, length, scratch, lock = desktop_vault.verified_download_snapshot(resolved)
                    closed = False

                    def cleanup():
                        nonlocal closed
                        if not closed:
                            closed = True
                            stream.close()
                            desktop_vault.release_scratch(scratch, lock)

                    async def body():
                        try:
                            for chunk in desktop_vault._iter_decrypted(stream, key):
                                yield chunk
                        finally:
                            cleanup()

                    class DownloadResponse(StreamingResponse):
                        async def __call__(self, scope, receive, send):
                            try:
                                await super().__call__(scope, receive, send)
                            finally:
                                cleanup()

                    return DownloadResponse(
                        body(),
                        media_type=mimetypes.guess_type(resolved.name)[0] or "application/octet-stream",
                        headers={
                            "Content-Disposition": f"attachment; filename*=utf-8''{quote(resolved.name, safe='')}",
                            "Content-Length": str(length),
                            "Cache-Control": "no-store",
                        },
                    )
                temp_dir, temp_lock = desktop_vault.create_scratch()
                plaintext = temp_dir / resolved.name
                try:
                    desktop_vault.materialize_to(resolved, plaintext)
                except Exception:
                    desktop_vault.release_scratch(temp_dir, temp_lock)
                    raise
                return FileResponse(
                    plaintext,
                    filename=resolved.name,
                    background=BackgroundTask(desktop_vault.release_scratch, temp_dir, temp_lock),
                )
            return FileResponse(resolved, filename=resolved.name)
        if user:
            resolved = _require_owned_file(path, user, (OUTPUTS_DIR, UPLOAD_DIR))
            return FileResponse(resolved, filename=resolved.name)
        p = Path(path)
        resolved = p.resolve() if p.exists() else (Path(path).resolve())
        outputs_root = OUTPUTS_DIR.resolve()
        uploads_root = UPLOAD_DIR.resolve()
        # allow downloads from outputs or uploads directories only
        ok = False
        try:
            r = str(resolved)
            if resolved.is_relative_to(outputs_root) or resolved.is_relative_to(uploads_root):
                ok = True
        except Exception:
            ok = False
        if not ok:
            raise HTTPException(status_code=403, detail="Download restricted to outputs or uploads directory")
        if not resolved.exists():
            raise HTTPException(status_code=404, detail="File not found")
        return FileResponse(resolved, filename=resolved.name)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/history")
def list_history(request: Request):
    user = _file_access_user(request)
    out = []
    for p in _record_files(HISTORY_DIR):
        try:
            data = _read_record(p)
            if not _record_is_owned(data, user):
                continue
            out.append(data)
        except desktop_vault.DesktopVaultError:
            logger.exception("Could not decrypt history record %s", p.name)
            raise HTTPException(status_code=500, detail="Could not decrypt a history record")
        except Exception:
            continue
    return {"history": sorted(out, key=lambda r: r.get("started_at", ""), reverse=True)}


@app.get("/history/download_all")
@app.get("/history/download_all_zip")
@app.get("/history/download-all")
def download_all_history(request: Request):
    zip_path = None
    scratch = None
    try:
        user = _require_auth(request)
        # create temporary zip of history, inspections, and outputs metadata
        if desktop_vault.is_initialized():
            scratch = desktop_vault.create_scratch()
            tmp_dir = scratch[0]
        else:
            tmp_dir = Path("data") / "tmp"
            tmp_dir.mkdir(parents=True, exist_ok=True)
        zip_name = f"history_lineage_{uuid4().hex}.zip"
        zip_path = tmp_dir / zip_name
        import zipfile
        with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            # add history files
            try:
                for p in _record_files(HISTORY_DIR):
                    try:
                        record = _read_record(p)
                        if not _record_is_owned(record, user):
                            continue
                        zf.writestr(str(Path('history')/p.name), json.dumps(record, ensure_ascii=False))
                    except desktop_vault.DesktopVaultError:
                        raise
                    except Exception:
                        continue
            except desktop_vault.DesktopVaultError:
                raise
            except Exception:
                pass
            # add inspections
            for p in INSPECTIONS_DIR.glob("*.json"):
                inspection = read_inspection(p)
                if not _record_is_owned(inspection, user):
                    continue
                zf.writestr(str(Path('inspections')/p.name), json.dumps(inspection, ensure_ascii=False))
            # add outputs (file names only, include file if small — we'll include the file entry path)
            if desktop_vault.is_initialized():
                seen = set()
                for stored_path in OUTPUTS_DIR.rglob("*"):
                    if not stored_path.is_file():
                        continue
                    p = desktop_vault.logical_path(stored_path)
                    if p in seen or p.name.endswith(".meta.json"):
                        continue
                    seen.add(p)
                    try:
                        _require_owned_file(str(p), user, (OUTPUTS_DIR,))
                    except HTTPException as error:
                        if error.status_code == 404:
                            continue
                        raise
                    zf.write(desktop_vault.materialize(p), arcname=str(Path("outputs") / p.relative_to(OUTPUTS_DIR)))
            else:
                try:
                    for p in OUTPUTS_DIR.rglob("*"):
                        if p.is_file():
                            try:
                                if p.name.endswith(".meta.json"):
                                    continue
                                _require_owned_file(str(p), user, (OUTPUTS_DIR,))
                                zf.write(p, arcname=str(Path('outputs')/p.relative_to(OUTPUTS_DIR)))
                            except Exception:
                                continue
                except Exception:
                    pass

        # issue a temporary delete token tied to this user
        token = uuid4().hex
        expires = time.time() + _DELETE_TOKEN_TTL
        with _delete_tokens_lock:
            _delete_tokens[token] = {"user_id": user.get('id'), "expires": expires}
        try:
            logger.info(f"Issued delete token for user={user.get('id')} expires={int(expires)}")
        except Exception:
            pass
        try:
            _append_audit_event(Path('data') / 'delete_audit', 'delete_token_issued', {"user_id": user.get('id'), "expires": int(expires)})
        except Exception:
            pass

        headers = {"X-Delete-Token": token}
        cleanup = (
            BackgroundTask(desktop_vault.release_scratch, *scratch)
            if scratch else BackgroundTask(_remove_history_export, zip_path)
        )
        return FileResponse(str(zip_path), filename=zip_name, media_type='application/zip', headers=headers,
                            background=cleanup)
    except HTTPException:
        if scratch:
            desktop_vault.release_scratch(*scratch)
        elif zip_path is not None:
            _remove_history_export(zip_path)
        raise
    except Exception as e:
        if scratch:
            desktop_vault.release_scratch(*scratch)
        elif zip_path is not None:
            _remove_history_export(zip_path)
        raise HTTPException(status_code=500, detail=str(e))


def _remove_history_export(path: Path):
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.exception("Could not remove temporary history export %s", path)


# Admin-scoped alias to avoid conflicts with parameterized /history/{run_id} routes
@app.get("/admin/history/download_all_zip")
def admin_download_all_history(request: Request):
    return download_all_history(request)


@app.post("/history/delete_all")
def delete_all_history(request: Request):
    try:
        user = _require_auth(request)
        token = request.headers.get('X-Delete-Token')
        if not token:
            try:
                logger.info(f"Delete all attempted with no X-Delete-Token by user={user.get('id')}")
            except Exception:
                pass
            try:
                _append_audit_event(Path('data') / 'delete_audit', 'delete_attempt_no_token', {"user_id": user.get('id')})
            except Exception:
                pass
            raise HTTPException(status_code=400, detail="Missing X-Delete-Token header")
        with _delete_tokens_lock:
            info = _delete_tokens.get(token)
            if not info:
                try:
                    logger.warning(f"Invalid or unknown delete token attempted by user={user.get('id')}")
                except Exception:
                    pass
                try:
                    _append_audit_event(Path('data') / 'delete_audit', 'delete_attempt_invalid_token', {"attempted_by": user.get('id')})
                except Exception:
                    pass
                raise HTTPException(status_code=403, detail="Invalid or expired delete token")
            if info.get('user_id') != user.get('id'):
                try:
                    logger.warning(f"Delete token user mismatch: issued_to={info.get('user_id')} attempted_by={user.get('id')}")
                except Exception:
                    pass
                try:
                    _append_audit_event(Path('data') / 'delete_audit', 'delete_attempt_user_mismatch', {"issued_to": info.get('user_id'), "attempted_by": user.get('id')})
                except Exception:
                    pass
                raise HTTPException(status_code=403, detail="Delete token not issued to this user")
            if time.time() > info.get('expires', 0):
                try:
                    logger.info(f"Delete token expired for user={info.get('user_id')}")
                except Exception:
                    pass
                try:
                    _append_audit_event(Path('data') / 'delete_audit', 'delete_attempt_expired', {"issued_to": info.get('user_id'), "expires": int(info.get('expires', 0))})
                except Exception:
                    pass
                del _delete_tokens[token]
                raise HTTPException(status_code=403, detail="Delete token expired")
            # consume token
            try:
                logger.info(f"Consuming delete token for user={user.get('id')}")
            except Exception:
                pass
            try:
                _append_audit_event(Path('data') / 'delete_audit', 'delete_token_consumed', {"user_id": user.get('id'), "expires": int(info.get('expires', 0))})
            except Exception:
                pass
            del _delete_tokens[token]

        # perform deletion: remove history and inspections JSON files
        deleted = {"history": 0, "inspections": 0}
        try:
            for p in _record_files(HISTORY_DIR):
                try:
                    if not _record_is_owned(_read_record(p), user):
                        continue
                    _delete_record(p)
                    deleted['history'] += 1
                except desktop_vault.DesktopVaultError:
                    raise
                except Exception:
                    continue
        except desktop_vault.DesktopVaultError:
            raise
        except Exception:
            pass
        for p in INSPECTIONS_DIR.glob("*.json"):
            if not _record_is_owned(read_inspection(p), user):
                continue
            p.unlink()
            deleted['inspections'] += 1
        _consent_audit('delete_all_history', {'user_id': user.get('id'), 'deleted': deleted})
        return {'ok': True, 'deleted': deleted}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# Admin can request a short-lived delete token without performing a download
@app.post("/admin/history/request_delete_token")
def request_delete_token(request: Request):
    try:
        # In production require admin. In non-production allow any authenticated
        # user to request a delete token to simplify local dev and testing.
        if os.environ.get('ENV') == 'production':
            user = _require_admin(request)
        else:
            user = _require_auth(request)
        # issue a temporary delete token tied to this user
        token = uuid4().hex
        expires = time.time() + _DELETE_TOKEN_TTL
        with _delete_tokens_lock:
            _delete_tokens[token] = {"user_id": user.get('id'), "expires": expires}
        try:
            logger.info(f"Issued delete token user={user.get('id')} expires={int(expires)} (env={os.environ.get('ENV')})")
        except Exception:
            pass
        try:
            # record whether this was admin-issued or dev-issued
            evt = 'admin_delete_token_issued' if os.environ.get('ENV') == 'production' else 'dev_delete_token_issued'
            _append_audit_event(Path('data') / 'delete_audit', evt, {"user_id": user.get('id'), "expires": int(expires)})
        except Exception:
            pass
        return {"delete_token": token, "expires": int(expires)}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/inspections")
def list_inspections(request: Request):
    user = _file_access_user(request)
    out = []
    for p in INSPECTIONS_DIR.glob("*.json"):
        try:
            data = read_inspection(p)
            if not _record_is_owned(data, user):
                continue
            out.append({"id": data.get("id"), "path": data.get("path"), "created_at": data.get("created_at"), "file": str(p)})
        except (OSError, ValueError, RuntimeError) as error:
            logger.exception("Could not read inspection record %s", p.name)
            raise HTTPException(status_code=500, detail="Could not read an inspection record") from error
    return {"inspections": sorted(out, key=lambda r: r.get("created_at", ""), reverse=True)}


@app.get("/inspections/{insp_id}")
def get_inspection(insp_id: str, request: Request):
    user = _file_access_user(request)
    _, record = _owned_record(INSPECTIONS_DIR, insp_id, user)
    return record


@app.get("/uploads")
def list_uploads(request: Request):
    user = _file_access_user(request)
    files = (
        desktop_vault.logical_files(UPLOAD_DIR)
        if desktop_vault.is_initialized()
        else [p for p in UPLOAD_DIR.iterdir() if p.is_file()]
    )
    if user:
        owned = []
        for path in files:
            if path.name.endswith(".meta.json") or path.suffix == ".json":
                continue
            try:
                _require_owned_file(str(path), user)
            except HTTPException as error:
                if error.status_code == 404:
                    continue
                raise
            disk_path = desktop_vault.encrypted_path(path) if desktop_vault.is_initialized() else path
            stat = disk_path.stat()
            owned.append({
                "name": path.name,
                "path": str(path.resolve()),
                "size": stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
            })
        return {"uploads": sorted(owned, key=lambda item: item["modified_at"], reverse=True)}
    out = []

    # parse conversion metadata files into entries keyed by source base name
    entries = {}
    for p in files:
        try:
            if p.name.endswith('.meta.json'):
                continue
            if p.suffix != '.json':
                continue
            try:
                meta = json.loads(desktop_vault.read_text(p))
            except Exception:
                continue
            source_name = meta.get('source_name') or (Path(meta.get('source_path') or '').name) or p.stem
            base = Path(source_name).stem
            # prefer unique key including base
            key = base
            norm = meta.get('normalized_path') or meta.get('path')
            norm_path = None
            if norm:
                try:
                    cand = Path(norm)
                    if desktop_vault.exists(cand):
                        norm_path = cand
                    else:
                        matches = [f for f in files if f.name.startswith(Path(norm).name)]
                        if matches:
                            norm_path = matches[0]
                except Exception:
                    norm_path = None

            entry = entries.setdefault(key, {'key': key, 'name': source_name, 'related_files': [], 'metadata': [], 'row_count': None, 'warnings': []})
            entry['metadata'].append(str(p.resolve()))
            if meta.get('row_count') is not None:
                entry['row_count'] = meta.get('row_count')
            if meta.get('warnings'):
                entry['warnings'].extend(meta.get('warnings'))
            if norm_path:
                entry['normalized'] = str(norm_path.resolve())
            else:
                entry.setdefault('candidates', []).append(str(p.resolve()))
        except Exception:
            continue

    # associate files (csv, patched, meta.json) to entries by matching base name
    unmatched = []
    for p in files:
        try:
            if p.name.endswith('.meta.json'):
                # attach to an entry if base matches
                base_candidate = p.name[:-len('.meta.json')]
                matched = False
                for key, ent in entries.items():
                    if base_candidate.startswith(ent['key']) or ent['key'] in base_candidate:
                        ent['related_files'].append(str(p.resolve()))
                        matched = True
                        break
                if not matched:
                    unmatched.append(p)
                continue
            if p.suffix == '.json':
                # already processed conversion metadata
                continue
            fname = p.name
            matched = False
            for key, ent in entries.items():
                if fname.startswith(ent['key']) or ent['key'] in fname or fname.startswith('patched_' + ent['key']):
                    ent['related_files'].append(str(p.resolve()))
                    matched = True
                    break
            if not matched:
                unmatched.append(p)
        except Exception:
            continue

    # build output entries from grouped entries
    for key, ent in entries.items():
        try:
            item = {
                'id': ent.get('key'),
                'name': ent.get('name'),
                'path': ent.get('normalized') or (ent['related_files'][0] if ent['related_files'] else (ent.get('candidates', [None])[0] if ent.get('candidates') else None)),
                'metadata_paths': ent.get('metadata', []),
                'related_files': ent.get('related_files', []),
                'row_count': ent.get('row_count'),
                'warnings': ent.get('warnings', []),
            }
            # attach owner/uploadedAt from any .meta.json that matches normalized file
            try:
                for rf in ent.get('related_files', []) + (ent.get('metadata', []) or []):
                    try:
                        rp = Path(rf)
                        extra = rp.parent / (rp.name + '.meta.json')
                        if desktop_vault.exists(extra):
                            em = json.loads(desktop_vault.read_text(extra))
                            if em.get('owner'):
                                item['owner'] = em.get('owner')
                            if em.get('uploaded_at'):
                                item['uploadedAt'] = em.get('uploaded_at')
                            if em.get('explanations_history'):
                                item['explanations_history'] = em.get('explanations_history')
                    except Exception:
                        continue
            except Exception:
                pass
            # size/modified based on primary path if present
            try:
                if item.get('path'):
                    pth = Path(item['path'])
                    if desktop_vault.exists(pth):
                        disk_path = desktop_vault.encrypted_path(pth) if desktop_vault.is_initialized() else pth
                        st = disk_path.stat()
                        item['size'] = st.st_size
                        item['modified_at'] = datetime.utcfromtimestamp(st.st_mtime).isoformat() + 'Z'
                else:
                    # fallback to first related file
                    if item.get('related_files') and len(item['related_files'])>0:
                        pth = Path(item['related_files'][0])
                        if desktop_vault.exists(pth):
                            disk_path = desktop_vault.encrypted_path(pth) if desktop_vault.is_initialized() else pth
                            st = disk_path.stat()
                            item['size'] = st.st_size
                            item['modified_at'] = datetime.utcfromtimestamp(st.st_mtime).isoformat() + 'Z'
            except Exception:
                pass
            out.append(item)
        except Exception:
            continue

    # include unmatched raw files as separate entries
    for p in unmatched:
        try:
            disk_path = desktop_vault.encrypted_path(p) if desktop_vault.is_initialized() else p
            st = disk_path.stat()
            item = {'name': p.name, 'path': str(p.resolve()), 'size': st.st_size, 'modified_at': datetime.utcfromtimestamp(st.st_mtime).isoformat() + 'Z'}
            # attach .meta.json if present
            try:
                meta = p.parent / (p.name + '.meta.json')
                if desktop_vault.exists(meta):
                    mj = json.loads(desktop_vault.read_text(meta))
                    if mj.get('explanations_history'):
                        item['explanations_history'] = mj.get('explanations_history')
                    if mj.get('owner'):
                        item['owner'] = mj.get('owner')
                    if mj.get('uploaded_at'):
                        item['uploadedAt'] = mj.get('uploaded_at')
            except Exception:
                pass
            out.append(item)
        except Exception:
            continue

    return {'uploads': sorted(out, key=lambda r: r.get('modified_at', ''), reverse=True)}


@app.post("/history/{run_id}/rollback")
def rollback_run(run_id: str, request: Request):
    user = _file_access_user(request)
    p, record = _owned_record(HISTORY_DIR, run_id, user)
    output = record.get("output_path")
    if output:
        output = _desktop_legacy_output(output)
    if not output or not desktop_vault.exists(Path(output)):
        raise HTTPException(status_code=404, detail="Output not available for rollback")
    _require_owned_file(output, user, (OUTPUTS_DIR,))
    dest = OUTPUTS_DIR / f"rollback_{run_id}_{Path(output).name}"
    source = desktop_vault.materialize(Path(output)) if desktop_vault.is_initialized() else Path(output)
    desktop_vault.copy_to_managed_output(source, dest)
    _write_file_owner(dest, user)
    _seal_desktop_artifact(dest)
    rollback_record = {
        "rollback_of": run_id,
        "performed_at": datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),
        "rollback_path": str(dest.resolve()),
    }
    if user:
        rollback_record["owner"] = {"user_id": str(user["id"])}
    rbpath = HISTORY_DIR / f"rollback_{run_id}.json"
    _write_record(rbpath, rollback_record)
    return {"rollback": rollback_record}


@app.delete("/history/{run_id}")
def delete_history_entry(run_id: str, request: Request):
    user = _file_access_user(request)
    p, _ = _owned_record(HISTORY_DIR, run_id, user)
    try:
        _delete_record(p)
        return {"deleted": run_id}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/history/dedupe")
def dedupe_history(request: Request, by: str = "output_path"):
    """Remove duplicate history records. By default de-duplicates by `output_path`.

    Returns list of removed run ids.
    """
    try:
        user = _file_access_user(request)
        seen = set()
        removed = []
        for p in sorted(_record_files(HISTORY_DIR), key=_record_mtime, reverse=True):
            try:
                data = _read_record(p)
            except desktop_vault.DesktopVaultError:
                raise
            except Exception:
                continue
            if not _record_is_owned(data, user):
                continue
            key = data.get(by)
            # fallback to full record hash when key is missing
            if not key:
                key = hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()
            if key in seen:
                try:
                    removed.append(data.get("id") or p.stem)
                    _delete_record(p)
                except Exception:
                    continue
            else:
                seen.add(key)
        return {"removed": removed}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/recipes/{rid}/export_sheets")
def export_recipe_to_sheets(rid: str, request: Request, sheet_name: str = "Sheet1"):
    _, _, user = _load_recipe_for_request(rid, request)

    # find latest completed run for this recipe
    completed = []
    for h in _record_files(HISTORY_DIR, "run_*.json"):
        try:
            data = _read_record(h)
            if data.get("recipe_id") == rid and data.get("status") == "completed":
                completed.append(data)
        except desktop_vault.DesktopVaultError:
            logger.exception("Could not decrypt history record %s", h.name)
            raise HTTPException(status_code=500, detail="Could not decrypt a history record")
        except Exception:
            continue

    if not completed:
        raise HTTPException(status_code=400, detail="No completed run found for this recipe. Run the recipe first.")

    latest = sorted(completed, key=lambda r: r.get("finished_at", ""), reverse=True)[0]
    if user:
        run_owner = latest.get("owner") or {}
        if str(run_owner.get("user_id") or "") != str(user.get("id") or ""):
            raise HTTPException(status_code=404, detail="Recipe run not found")
    output_path = latest.get("output_path")

    def _owner_opt_out_from_run(record):
        try:
            owner = record.get("owner")
            if owner and owner.get("user_id") and _is_opted_out(user_id=owner.get("user_id")):
                return True
        except Exception:
            pass
        return False

    export_id = f"export_{uuid4().hex[:8]}"
    token = _google_drive_access_token()
    record = {
        "id": export_id,
        "recipe_id": rid,
        "requested_at": datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),
        "output_path": output_path,
        "sheet_name": sheet_name,
    }

    # If the latest completed run's owner has opted out, block this export
    try:
        if latest and _owner_opt_out_from_run(latest):
            _privacy_audit("blocked_recipe_export_owner_opt_out", {"recipe_id": rid, "run": latest.get("id")})
            raise HTTPException(status_code=403, detail="Recipe run owner has opted out of exports")
    except HTTPException:
        raise
    except Exception:
        pass

    if not token:
        record["status"] = "pending_auth"
        out = HISTORY_DIR / f"{export_id}.json"
        _write_record(out, record)
        raise HTTPException(status_code=501, detail="Google Drive token not configured. Set the env var to enable exports.")

    # Token present: record queued export (scaffold)
    record["status"] = "queued"
    out = HISTORY_DIR / f"{export_id}.json"
    _write_record(out, record)
    return {"export_id": export_id, "status": "queued", "output_path": output_path}


@app.post("/cleaning-suggestions")
def cleaning_suggestions(spec: SourceSpec, request: Request):
    try:
        user = _file_access_user(request)
        _require_owned_file(spec.path, user)
        profile = cleaner.profile(spec.path)
        return {
            "suggestions": [
                {"column": col, "score": score, "reason": reason}
                for col, score, reason in suggest_columns_to_clean(profile)
            ]
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/join-suggestions")
def join_suggestions(spec: JoinSuggestionSpec, request: Request):
    try:
        user = _file_access_user(request)
        _require_owned_file(spec.left_path, user)
        _require_owned_file(spec.right_path, user)
        # Resolve provided paths first so we can give a clear 404 when files
        # are missing instead of bubbling up a FileNotFoundError as a 500.
        left_res = resolve_source(spec.left_path)
        right_res = resolve_source(spec.right_path)
        try:
            logger.info("/join-preview resolved left: %s", left_res.to_dict() if hasattr(left_res, 'to_dict') else str(left_res))
            logger.info("/join-preview resolved right: %s", right_res.to_dict() if hasattr(right_res, 'to_dict') else str(right_res))
        except Exception:
            pass
        if not left_res.exists:
            raise HTTPException(status_code=404, detail=f"Left source not found: {spec.left_path}")
        if not right_res.exists:
            raise HTTPException(status_code=404, detail=f"Right source not found: {spec.right_path}")

        left_profile = cleaner.profile(left_res.materialized_path or left_res.path)
        right_profile = cleaner.profile(right_res.materialized_path or right_res.path)
        joins = suggest_join_rules(left_profile, right_profile, left_name=spec.left_path, right_name=spec.right_path)
        return {
            "joins": [join.model_dump() if hasattr(join, "model_dump") else join.dict() for join in joins]
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/join-preview")
def join_preview(spec: JoinPreviewSpec, request: Request = None):
    try:
        user = _file_access_user(request)
        _require_owned_file(spec.left_path, user)
        _require_owned_file(spec.right_path, user)
        left_res = resolve_source(spec.left_path)
        right_res = resolve_source(spec.right_path)
        if not left_res.exists:
            raise HTTPException(status_code=404, detail=f"Left source not found: {spec.left_path}")
        if not right_res.exists:
            raise HTTPException(status_code=404, detail=f"Right source not found: {spec.right_path}")

        left_mat = getattr(left_res, 'materialized_path', None) or getattr(left_res, 'path', None)
        right_mat = getattr(right_res, 'materialized_path', None) or getattr(right_res, 'path', None)
        left_df = _read_table(left_mat)
        right_df = _read_table(right_mat)

        # If ingestion produced long-form rows (with `unit_kind` and `text` columns),
        # reconstruct a table-like DataFrame by parsing the `text` lines into columns
        # so join logic can operate on tabular data.
        try:
            import csv as _csv
            import io as _io
            try:
                import polars as pl
            except Exception:
                pl = None
            def _reconstruct_table(df):
                try:
                    if not (hasattr(df, 'columns') and {'unit_kind', 'text'}.issubset(set(df.columns if hasattr(df, 'columns') else []))):
                        return df
                    # gather line units
                    if _is_polars_df(df):
                        try:
                            lines = df.filter(pl.col('unit_kind') == 'line').sort('row_index').select(['row_index', 'text']).to_dicts()
                        except Exception:
                            lines = df.filter(pl.col('unit_kind') == 'line').select(['row_index', 'text']).to_dicts()
                    else:
                        lines = df[df.get('unit_kind') == 'line'][['row_index', 'text']].to_dict('records')
                    if not lines:
                        logger.info('/join-preview reconstruction: no line units found')
                        return df
                    sample = '\n'.join(str(r.get('text', '')) for r in lines[:8])
                    counts = {',': sample.count(','), '\t': sample.count('\t'), ';': sample.count(';'), '|': sample.count('|')}
                    delim = max(counts.items(), key=lambda kv: kv[1])[0]
                    logger.info('/join-preview reconstruction: lines=%s delim=%s', len(lines), delim)
                    parsed = []
                    for r in lines:
                        text = r.get('text') or ''
                        try:
                            reader = _csv.reader(_io.StringIO(text), delimiter=delim)
                            row = next(reader, [])
                        except Exception:
                            row = []
                        if row:
                            parsed.append(row)
                    if not parsed:
                        logger.info('/join-preview reconstruction: parsing produced 0 parsed rows')
                        return df
                    # assume first row is header if it contains non-numeric values
                    header = parsed[0]
                    logger.info('/join-preview reconstruction: header=%s', header)
                    data_rows = parsed[1:]
                    if not data_rows:
                        # single-row file: treat header as data
                        cols = [f'col{i}' for i in range(len(header))]
                        data = [dict(zip(cols, header))]
                    else:
                        cols = header
                        data = [dict(zip(cols, r)) for r in data_rows]
                    try:
                        return pl.DataFrame(data) if pl is not None else __import__('pandas').DataFrame(data)
                    except Exception:
                        import pandas as _pd
                        return _pd.DataFrame(data)
                except Exception:
                    return df

            left_df = _reconstruct_table(left_df)
            right_df = _reconstruct_table(right_df)
        except Exception:
            pass
        try:
            logger.info('/join-preview left_df columns: %s', list(left_df.columns if _is_polars_df(left_df) else list(left_df.columns)))
            logger.info('/join-preview right_df columns: %s', list(right_df.columns if _is_polars_df(right_df) else list(right_df.columns)))
        except Exception:
            pass

        # determine join keys
        left_on = spec.left_on
        right_on = spec.right_on
        if (not left_on or not right_on) or (len(left_on) == 0 or len(right_on) == 0):
            # infer common columns if not provided
            lcols = set(left_df.columns)
            rcols = set(right_df.columns)
            common = list(lcols & rcols)
            if not common:
                raise HTTPException(status_code=400, detail="No join keys provided and no common columns found")
            left_on = common[:1]
            right_on = common[:1]

        how = spec.join_type or "inner"
        # map some common aliases
        how_map = {"outer": "outer", "full": "outer", "left": "left", "right": "right", "inner": "inner", "anti": "anti"}
        how = how_map.get(how.lower(), how.lower())

        # handle conflict resolution options: rename maps and suffix/preference
        conf = spec.conflict_resolution or {}
        suffix_left = conf.get('suffix_left', '_left')
        suffix_right = conf.get('suffix_right', '_right')
        prefer = conf.get('prefer', 'left')
        rename_map = conf.get('rename_map') or []

        # apply rename_map to left/right before join
        try:
            for r in rename_map:
                side = (r.get('side') or '').lower()
                frm = r.get('from')
                to = r.get('to')
                if not frm or not to:
                    continue
                if side == 'left':
                    try:
                        left_df = left_df.rename({frm: to})
                    except Exception:
                        try:
                            import pandas as _pd
                            lpd = left_df.to_pandas() if hasattr(left_df, 'to_pandas') else left_df
                            lpd = lpd.rename(columns={frm: to})
                            left_df = pl.from_pandas(lpd)
                        except Exception:
                            pass
                elif side == 'right':
                    try:
                        right_df = right_df.rename({frm: to})
                    except Exception:
                        try:
                            import pandas as _pd
                            rpd = right_df.to_pandas() if hasattr(right_df, 'to_pandas') else right_df
                            rpd = rpd.rename(columns={frm: to})
                            right_df = pl.from_pandas(rpd)
                        except Exception:
                            pass
        except Exception:
            pass

        # Validate that provided join keys exist in the resolved dataframes
        try:
            # ensure left_on/right_on are lists
            left_on = list(left_on) if left_on is not None else []
            right_on = list(right_on) if right_on is not None else []
        except Exception:
            left_on = left_on or []
            right_on = right_on or []

        # Validate join keys and include available columns in error responses for diagnosis
        left_cols_list = list(left_df.columns if _is_polars_df(left_df) else list(left_df.columns))
        right_cols_list = list(right_df.columns if _is_polars_df(right_df) else list(right_df.columns))
        for k in left_on:
            if k not in (left_df.columns if _is_polars_df(left_df) else list(left_df.columns)):
                # include resolved source info in the error to aid debugging when devtools are unavailable
                raise HTTPException(status_code=400, detail={
                    "message": "Join key not found in left source",
                    "missing_key": k,
                    "left_columns": left_cols_list,
                    "right_columns": right_cols_list,
                    "left_resolved": {"path": getattr(left_res, 'path', None), "materialized_path": getattr(left_res, 'materialized_path', None), "exists": getattr(left_res, 'exists', None)},
                    "right_resolved": {"path": getattr(right_res, 'path', None), "materialized_path": getattr(right_res, 'materialized_path', None), "exists": getattr(right_res, 'exists', None)},
                })
        for k in right_on:
            if k not in (right_df.columns if _is_polars_df(right_df) else list(right_df.columns)):
                raise HTTPException(status_code=400, detail={
                    "message": "Join key not found in right source",
                    "missing_key": k,
                    "left_columns": left_cols_list,
                    "right_columns": right_cols_list,
                    "left_resolved": {"path": getattr(left_res, 'path', None), "materialized_path": getattr(left_res, 'materialized_path', None), "exists": getattr(left_res, 'exists', None)},
                    "right_resolved": {"path": getattr(right_res, 'path', None), "materialized_path": getattr(right_res, 'materialized_path', None), "exists": getattr(right_res, 'exists', None)},
                })

        # perform join (use polars), but first rename conflicting right-side columns
        joined = None
        joined_count = None
        preview_rows = None
        used_lazy_preview = False
        use_lazy_samples = (
            spec.sample is not None
            and spec.sample > 0
            and _is_polars_df(left_df)
            and _is_polars_df(right_df)
        )
        common = []
        try:
            # identify conflict columns (exclude join keys)
            lcols = set(left_df.columns)
            rcols = set(right_df.columns)
            join_keys = set((left_on or []) + (right_on or []))
            common = list((lcols & rcols) - join_keys)
            if common:
                # rename right-side conflicting columns with suffix_right
                rename_map_right = {c: f"{c}{suffix_right}" for c in common}
                try:
                    right_df = right_df.rename(rename_map_right)
                except Exception:
                    try:
                        import pandas as _pd
                        rpd = right_df.to_pandas() if hasattr(right_df, 'to_pandas') else right_df
                        rpd = rpd.rename(columns=rename_map_right)
                        right_df = pl.from_pandas(rpd)
                    except Exception:
                        pass

            if use_lazy_samples and how != "outer":
                joined_lazy = left_df.lazy().join(
                    right_df.lazy(), left_on=left_on, right_on=right_on, how=("full" if how == "outer" else how)
                )
                joined_count = int(joined_lazy.select(pl.len()).collect().item())
                if spec.sample < joined_count:
                    preview_lazy = joined_lazy
                    if prefer == 'right' and common and how != "anti":
                        for base in common:
                            right_name = f"{base}{suffix_right}"
                            if right_name in right_df.columns and base in left_df.columns:
                                try:
                                    preview_lazy = preview_lazy.with_columns(
                                        pl.when(pl.col(right_name).is_not_null())
                                        .then(pl.col(right_name))
                                        .otherwise(pl.col(base))
                                        .alias(base)
                                    ).drop(right_name)
                                except Exception:
                                    pass
                    preview_rows = _df_head_records(preview_lazy.head(spec.sample).collect(), n=spec.sample)
                    used_lazy_preview = True
                else:
                    joined = left_df.join(right_df, left_on=left_on, right_on=right_on, how=("full" if how == "outer" else how))
            else:
                joined = left_df.join(right_df, left_on=left_on, right_on=right_on, how=("full" if how == "outer" else how))
        except Exception:
            # try pandas fallback with explicit suffixes
            joined = None
            joined_count = None
            preview_rows = None
            used_lazy_preview = False
            use_lazy_samples = False
            try:
                import pandas as _pd
                lpd = left_df.to_pandas() if hasattr(left_df, 'to_pandas') else left_df
                rpd = right_df.to_pandas() if hasattr(right_df, 'to_pandas') else right_df
                joined = _pd.merge(lpd, rpd, left_on=left_on, right_on=right_on, how=how, suffixes=(suffix_left, suffix_right))
            except Exception as e:
                raise HTTPException(status_code=500, detail=f"Join failed: {e}")

        # compute stats
        try:
            left_count = len(left_df)
        except Exception:
            try:
                left_count = left_df.shape[0]
            except Exception:
                left_count = None
        try:
            right_count = len(right_df)
        except Exception:
            try:
                right_count = right_df.shape[0]
            except Exception:
                right_count = None
        if not used_lazy_preview:
            try:
                joined_count = len(joined)
            except Exception:
                try:
                    joined_count = joined.shape[0]
                except Exception:
                    joined_count = None

        # unmatched samples
        unmatched_left = None
        unmatched_right = None
        if use_lazy_samples:
            try:
                if how in ("inner", "left", "outer"):
                    unmatched_left_lazy = left_df.lazy().join(
                        right_df.lazy(), left_on=left_on, right_on=right_on, how="anti"
                    )
                    unmatched_left = _df_head_records(unmatched_left_lazy.head(spec.sample).collect(), n=spec.sample)
            except Exception:
                unmatched_left = []
            try:
                if how in ("inner", "right", "outer"):
                    unmatched_right_lazy = right_df.lazy().join(
                        left_df.lazy(), left_on=right_on, right_on=left_on, how="anti"
                    )
                    unmatched_right = _df_head_records(unmatched_right_lazy.head(spec.sample).collect(), n=spec.sample)
            except Exception:
                unmatched_right = []
        else:
            try:
                if how in ("inner", "left", "outer"):
                    unmatched_left_df = left_df.join(right_df, left_on=left_on, right_on=right_on, how="anti")
                    unmatched_left = _df_head_records(unmatched_left_df, n=spec.sample)
            except Exception:
                unmatched_left = []
            try:
                if how in ("inner", "right", "outer"):
                    unmatched_right_df = right_df.join(left_df, left_on=right_on, right_on=left_on, how="anti")
                    unmatched_right = _df_head_records(unmatched_right_df, n=spec.sample)
            except Exception:
                unmatched_right = []

        # If prefer == 'right', collapse suffixed right columns into base names
        try:
            if joined is not None and prefer == 'right' and common:
                if isinstance(joined, dict) or not hasattr(joined, 'columns'):
                    pass
                else:
                    if hasattr(joined, 'to_pandas'):
                        # polars
                        try:
                            # build expressions to prefer right non-null over left
                            exprs = []
                            for base in common:
                                rname = f"{base}{suffix_right}"
                                if rname in joined.columns and base in joined.columns:
                                    try:
                                        # polars expression
                                        joined = joined.with_columns(
                                            pl.when(pl.col(rname).is_not_null()).then(pl.col(rname)).otherwise(pl.col(base)).alias(base)
                                        )
                                        joined = joined.drop(rname)
                                    except Exception:
                                        pass
                        except Exception:
                            pass
                    else:
                        # pandas-like
                        try:
                            pd = joined
                            import pandas as _pd
                            for base in common:
                                rname = f"{base}{suffix_right}"
                                if rname in pd.columns and base in pd.columns:
                                    pd[base] = pd[rname].combine_first(pd[base])
                                    pd = pd.drop(columns=[rname])
                            joined = pd
                        except Exception:
                            pass
        except Exception:
            pass

        if preview_rows is None:
            preview_rows = _df_head_records(joined, n=spec.sample)

        return {
            "stats": {"left_count": left_count, "right_count": right_count, "joined_count": joined_count},
            "preview": preview_rows,
            "unmatched_left_sample": unmatched_left,
            "unmatched_right_sample": unmatched_right,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/join-export")
def join_export(spec: JoinExportSpec, request: Request):
    try:
        user = _file_access_user(request)
        _require_owned_file(spec.left_path, user)
        _require_owned_file(spec.right_path, user)
        # DEBUG: log incoming spec for diagnosis of join key issues
        try:
            logger.info("/join-export incoming spec: %s", json.dumps(spec.dict() if hasattr(spec, 'dict') else spec))
        except Exception:
            try:
                logger.info("/join-export incoming spec raw: %s", str(spec))
            except Exception:
                pass

        left_res = resolve_source(spec.left_path)
        right_res = resolve_source(spec.right_path)
        if not left_res.exists:
            raise HTTPException(status_code=404, detail=f"Left source not found: {spec.left_path}")
        if not right_res.exists:
            raise HTTPException(status_code=404, detail=f"Right source not found: {spec.right_path}")

        left_df = _read_table(left_res.materialized_path or left_res.path)
        right_df = _read_table(right_res.materialized_path or right_res.path)

        # If either source has owner metadata and that owner opted out, block
        try:
            for src in [left_res, right_res]:
                try:
                    meta = Path(src.path).parent / (Path(src.path).name + ".meta.json")
                    if desktop_vault.exists(meta):
                        mj = json.loads(desktop_vault.read_text(meta))
                        owner = mj.get("owner")
                        if owner and owner.get("user_id") and _is_opted_out(user_id=owner.get("user_id")):
                            _privacy_audit("blocked_join_export_owner_opt_out", {"owner": owner, "source": src.path})
                            raise HTTPException(status_code=403, detail="One of the source owners has opted out of exports")
                except HTTPException:
                    raise
                except (OSError, ValueError, desktop_vault.DesktopVaultError) as error:
                    logger.exception("Could not read join source privacy metadata")
                    raise HTTPException(status_code=500, detail="Could not read source privacy metadata") from error
        except HTTPException:
            raise

        left_on = spec.left_on
        right_on = spec.right_on
        if (not left_on or not right_on) or (len(left_on) == 0 or len(right_on) == 0):
            lcols = set(left_df.columns)
            rcols = set(right_df.columns)
            common = list(lcols & rcols)
            if not common:
                raise HTTPException(status_code=400, detail="No join keys provided and no common columns found")
            left_on = common[:1]
            right_on = common[:1]

        how = spec.join_type or "inner"
        how_map = {"outer": "outer", "full": "outer", "left": "left", "right": "right", "inner": "inner", "anti": "anti"}
        how = how_map.get(how.lower(), how.lower())

        # Validate that provided join keys exist in the resolved dataframes
        try:
            left_on = list(left_on) if left_on is not None else []
            right_on = list(right_on) if right_on is not None else []
        except Exception:
            left_on = left_on or []
            right_on = right_on or []
        # Validate that provided join keys exist in the resolved dataframes
        try:
            # ensure left_on/right_on are lists
            left_on = list(left_on) if left_on is not None else []
            right_on = list(right_on) if right_on is not None else []
        except Exception:
            left_on = left_on or []
            right_on = right_on or []

        left_cols_list = list(left_df.columns if _is_polars_df(left_df) else list(left_df.columns))
        right_cols_list = list(right_df.columns if _is_polars_df(right_df) else list(right_df.columns))
        for k in left_on:
            if k not in (left_df.columns if _is_polars_df(left_df) else list(left_df.columns)):
                raise HTTPException(status_code=400, detail={
                    "message": "Join key not found in left source",
                    "missing_key": k,
                    "left_columns": left_cols_list,
                    "right_columns": right_cols_list,
                })
        for k in right_on:
            if k not in (right_df.columns if _is_polars_df(right_df) else list(right_df.columns)):
                raise HTTPException(status_code=400, detail={
                    "message": "Join key not found in right source",
                    "missing_key": k,
                    "left_columns": left_cols_list,
                    "right_columns": right_cols_list,
                })

        # conflict resolution options
        conf = spec.conflict_resolution or {}
        suffix_left = conf.get('suffix_left', '_left')
        suffix_right = conf.get('suffix_right', '_right')
        prefer = conf.get('prefer', 'left')
        rename_map = conf.get('rename_map') or []

        # apply rename_map to left/right before join
        try:
            for r in rename_map:
                side = (r.get('side') or '').lower()
                frm = r.get('from')
                to = r.get('to')
                if not frm or not to:
                    continue
                if side == 'left':
                    try:
                        left_df = left_df.rename({frm: to})
                    except Exception:
                        try:
                            import pandas as _pd
                            lpd = left_df.to_pandas() if hasattr(left_df, 'to_pandas') else left_df
                            lpd = lpd.rename(columns={frm: to})
                            left_df = pl.from_pandas(lpd)
                        except Exception:
                            pass
                elif side == 'right':
                    try:
                        right_df = right_df.rename({frm: to})
                    except Exception:
                        try:
                            import pandas as _pd
                            rpd = right_df.to_pandas() if hasattr(right_df, 'to_pandas') else right_df
                            rpd = rpd.rename(columns={frm: to})
                            right_df = pl.from_pandas(rpd)
                        except Exception:
                            pass
        except Exception:
            pass

        try:
            # identify conflict columns (exclude join keys)
            lcols = set(left_df.columns)
            rcols = set(right_df.columns)
            join_keys = set((left_on or []) + (right_on or []))
            common = list((lcols & rcols) - join_keys)
            if common:
                rename_map_right = {c: f"{c}{suffix_right}" for c in common}
                try:
                    right_df = right_df.rename(rename_map_right)
                except Exception:
                    try:
                        import pandas as _pd
                        rpd = right_df.to_pandas() if hasattr(right_df, 'to_pandas') else right_df
                        rpd = rpd.rename(columns=rename_map_right)
                        right_df = pl.from_pandas(rpd)
                    except Exception:
                        pass

            joined = left_df.join(right_df, left_on=left_on, right_on=right_on, how=("full" if how == "outer" else how))
        except Exception:
            try:
                import pandas as _pd
                lpd = left_df.to_pandas() if hasattr(left_df, 'to_pandas') else left_df
                rpd = right_df.to_pandas() if hasattr(right_df, 'to_pandas') else right_df
                joined = _pd.merge(lpd, rpd, left_on=left_on, right_on=right_on, how=how, suffixes=(suffix_left, suffix_right))
            except Exception as e:
                raise HTTPException(status_code=500, detail=f"Join failed: {e}")

        # apply prefer==right collapse for common columns if requested
        try:
            if prefer == 'right' and common:
                if hasattr(joined, 'to_pandas'):
                    try:
                        for base in common:
                            rname = f"{base}{suffix_right}"
                            if rname in joined.columns and base in joined.columns:
                                try:
                                    joined = joined.with_columns(
                                        pl.when(pl.col(rname).is_not_null()).then(pl.col(rname)).otherwise(pl.col(base)).alias(base)
                                    )
                                    joined = joined.drop(rname)
                                except Exception:
                                    pass
                    except Exception:
                        pass
                else:
                    try:
                        pd = joined
                        for base in common:
                            rname = f"{base}{suffix_right}"
                            if rname in pd.columns and base in pd.columns:
                                pd[base] = pd[rname].combine_first(pd[base])
                                pd = pd.drop(columns=[rname])
                        joined = pd
                    except Exception:
                        pass
        except Exception:
            pass

        # prepare output filename
        fname = spec.filename or f"join_{uuid4().hex[:8]}"
        if user:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", fname):
                raise HTTPException(status_code=400, detail="Invalid output filename")
            fname = f"{fname}_{uuid4().hex}"
        fmt = (spec.export_format or "csv").lower()
        out_path = OUTPUTS_DIR / f"{fname}.{ 'csv' if fmt!='pandas' and fmt!='sql' else ('pkl' if fmt=='pandas' else 'sqlite') }"
        owner_user = _desktop_join_artifact_owner(request, (spec.left_path, spec.right_path), user)
        if desktop_vault.is_initialized() and os.environ.get("FALCONBROOM_TEST_ACCOUNT_DELETION") == "1":
            paths = [out_path]
            if fmt == "xlsx":
                paths.append(OUTPUTS_DIR / f"{fname}.xlsx")
            if fmt == "pandas":
                paths.append(OUTPUTS_DIR / f"{fname}.parquet")
            for existing in paths:
                if not existing.resolve().is_relative_to(OUTPUTS_DIR.resolve()):
                    raise HTTPException(status_code=400, detail="Invalid output filename")
                metadata = existing.with_name(existing.name + ".meta.json")
                if desktop_vault.exists(existing) or desktop_vault.exists(metadata):
                    if not owner_user:
                        raise HTTPException(status_code=409, detail="Existing output ownership requires review")
                    try:
                        _require_owned_file(str(existing), owner_user, (OUTPUTS_DIR,))
                    except HTTPException as error:
                        if error.status_code != 404:
                            raise
                        raise HTTPException(status_code=409, detail="Existing output ownership requires review") from error

        # CSV export
        if fmt == "csv":
            try:
                if not _write_managed_csv(joined, out_path):
                    _write_csv(joined, str(out_path))
                _write_file_owner(out_path, owner_user)
                # record history entry for this join export
                try:
                    now = datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
                    rec = {
                        "id": f"join_{uuid4().hex}",
                        "type": "join",
                        "status": "success",
                        "started_at": now,
                        "finished_at": now,
                        "left_path": spec.left_path,
                        "right_path": spec.right_path,
                        "left_on": left_on,
                        "right_on": right_on,
                        "join_type": how,
                        "export_format": fmt,
                        "output_path": str(out_path),
                        "filename": fname,
                    }
                    if owner_user:
                        rec["owner"] = {"user_id": str(owner_user["id"])}
                    outp = HISTORY_DIR / f"{rec['id']}.json"
                    _write_record(outp, rec)
                except Exception:
                    logger.exception('Failed to write join history record')
                    if desktop_vault.is_initialized():
                        _seal_desktop_artifact(out_path)
                        raise
                _seal_desktop_artifact(out_path)
                return {"export_path": str(out_path)}
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

        if fmt == "xlsx":
            # write CSV first then convert to xlsx
            try:
                tmp_csv = str(desktop_vault.stage_managed_output(OUTPUTS_DIR / f"{fname}.csv"))
                _write_csv(joined, tmp_csv)
                from openpyxl import Workbook
                import csv as _csv

                wb = Workbook()
                ws = wb.active
                with open(tmp_csv, newline='', encoding='utf-8') as fh:
                    reader = _csv.reader(fh)
                    for r in reader:
                        ws.append(r)
                xlsx_path = str(OUTPUTS_DIR / f"{fname}.xlsx")
                staged = desktop_vault.stage_managed_output(Path(xlsx_path))
                _save_export_workbook(wb, staged)
                desktop_vault.publish_staged_output(staged, Path(xlsx_path))
                _write_file_owner(Path(xlsx_path), owner_user)
                if user or desktop_vault.is_initialized():
                    Path(tmp_csv).unlink()
                try:
                    now = datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
                    rec = {"id": f"join_{uuid4().hex}", "type": "join", "status": "success", "started_at": now, "finished_at": now, "left_path": spec.left_path, "right_path": spec.right_path, "left_on": left_on, "right_on": right_on, "join_type": how, "export_format": 'xlsx', "output_path": xlsx_path, "filename": fname}
                    if owner_user:
                        rec["owner"] = {"user_id": str(owner_user["id"])}
                    outp = HISTORY_DIR / f"{rec['id']}.json"
                    _write_record(outp, rec)
                except Exception:
                    logger.exception('Failed to write join history record')
                    if desktop_vault.is_initialized():
                        _seal_desktop_artifact(Path(xlsx_path))
                        raise
                _seal_desktop_artifact(Path(xlsx_path))
                return {"export_path": xlsx_path}
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

        if fmt == "pandas":
            try:
                import pandas as _pd
                pd_df = joined.to_pandas() if hasattr(joined, 'to_pandas') else joined
                pkl_path = str(OUTPUTS_DIR / f"{fname}.pkl")
                staged = desktop_vault.stage_managed_output(Path(pkl_path))
                pd_df.to_pickle(staged)
                desktop_vault.publish_staged_output(staged, Path(pkl_path))
                _write_file_owner(Path(pkl_path), owner_user)
                try:
                    now = datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
                    rec = {"id": f"join_{uuid4().hex}", "type": "join", "status": "success", "started_at": now, "finished_at": now, "left_path": spec.left_path, "right_path": spec.right_path, "left_on": left_on, "right_on": right_on, "join_type": how, "export_format": 'pandas', "output_path": pkl_path, "filename": fname}
                    if owner_user:
                        rec["owner"] = {"user_id": str(owner_user["id"])}
                    outp = HISTORY_DIR / f"{rec['id']}.json"
                    _write_record(outp, rec)
                except Exception:
                    logger.exception('Failed to write join history record')
                    if desktop_vault.is_initialized():
                        _seal_desktop_artifact(Path(pkl_path))
                        raise
                _seal_desktop_artifact(Path(pkl_path))
                return {"export_path": pkl_path}
            except (desktop_vault.DesktopVaultError, OSError):
                raise
            except Exception:
                # fallback to parquet using polars
                try:
                    pq_path = str(OUTPUTS_DIR / f"{fname}.parquet")
                    staged = desktop_vault.stage_managed_output(Path(pq_path))
                    try:
                        joined.write_parquet(staged)
                    except Exception:
                        # if joined is pandas
                        pd_df.to_parquet(staged)
                    desktop_vault.publish_staged_output(staged, Path(pq_path))
                    _write_file_owner(Path(pq_path), owner_user)
                    _seal_desktop_artifact(Path(pq_path))
                    return {"export_path": pq_path}
                except Exception as e:
                    raise HTTPException(status_code=500, detail=str(e))

        if fmt == "sql":
            try:
                import sqlite3
                db_path = str(OUTPUTS_DIR / f"{fname}.sqlite")
                staged = desktop_vault.stage_managed_output(Path(db_path))
                # convert to records and insert
                recs = None
                if hasattr(joined, 'to_dicts'):
                    recs = joined.to_dicts()
                else:
                    try:
                        recs = joined.to_dict('records')
                    except Exception:
                        recs = []
                if recs is None:
                    recs = []
                if recs:
                    cols = list(recs[0].keys())
                else:
                    cols = []
                con = sqlite3.connect(staged)
                try:
                    cur = con.cursor()
                    if cols:
                        cols_sql = ", ".join([f'"{c}" TEXT' for c in cols])
                        cur.execute(f'CREATE TABLE joined ({cols_sql})')
                        placeholders = ",".join(["?" for _ in cols])
                        to_insert = [[str(r.get(c, None)) for c in cols] for r in recs]
                        cur.executemany(f'INSERT INTO joined VALUES ({placeholders})', to_insert)
                        con.commit()
                finally:
                    con.close()
                desktop_vault.publish_staged_output(staged, Path(db_path))
                _write_file_owner(Path(db_path), owner_user)
                try:
                    now = datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
                    rec = {"id": f"join_{uuid4().hex}", "type": "join", "status": "success", "started_at": now, "finished_at": now, "left_path": spec.left_path, "right_path": spec.right_path, "left_on": left_on, "right_on": right_on, "join_type": how, "export_format": 'sql', "output_path": db_path, "filename": fname}
                    if owner_user:
                        rec["owner"] = {"user_id": str(owner_user["id"])}
                    outp = HISTORY_DIR / f"{rec['id']}.json"
                    _write_record(outp, rec)
                except Exception:
                    logger.exception('Failed to write join history record')
                    if desktop_vault.is_initialized():
                        _seal_desktop_artifact(Path(db_path))
                        raise
                _seal_desktop_artifact(Path(db_path))
                return {"export_path": db_path}
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

        # default: fallback to csv
        try:
            if not _write_managed_csv(joined, out_path):
                _write_csv(joined, str(out_path))
            _write_file_owner(out_path, owner_user)
            try:
                now = datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
                rec = {"id": f"join_{uuid4().hex}", "type": "join", "status": "success", "started_at": now, "finished_at": now, "left_path": spec.left_path, "right_path": spec.right_path, "left_on": left_on, "right_on": right_on, "join_type": how, "export_format": fmt, "output_path": str(out_path), "filename": fname}
                if owner_user:
                    rec["owner"] = {"user_id": str(owner_user["id"])}
                outp = HISTORY_DIR / f"{rec['id']}.json"
                _write_record(outp, rec)
            except Exception:
                logger.exception('Failed to write join history record')
                if desktop_vault.is_initialized():
                    _seal_desktop_artifact(out_path)
                    raise
            _seal_desktop_artifact(out_path)
            return {"export_path": str(out_path)}
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/apply")
def apply_recipe(recipe: Recipe, request: Request):
    try:
        user = _file_access_user(request)
        _require_recipe_sources_owned(recipe, user)
        if user:
            recipe.outputs = [{"path": str(OUTPUTS_DIR / f"apply_{uuid4().hex}.csv")}]
        elif desktop_vault.is_initialized() and recipe.outputs:
            recipe.outputs[0]["path"] = _desktop_default_output(recipe.outputs[0]["path"])
        # Debug: log incoming recipe payload (truncated) to help diagnose 500s
        try:
            raw = recipe.json() if hasattr(recipe, 'json') else str(recipe)
            import logging
            logging.getLogger(__name__).debug("INCOMING /apply payload: %s", raw[:2000])
        except Exception:
            import logging
            logging.getLogger(__name__).debug("INCOMING /apply payload: <unserializable recipe>")
        # validate source exists before attempting to run heavy transforms
        src = recipe.sources[0]["path"] if recipe.sources else None
        if not src:
            raise HTTPException(status_code=400, detail="Recipe missing source path")
        if not desktop_vault.exists(Path(src)):
            raise HTTPException(status_code=400, detail=f"Source path not found: {src}")
        out = cleaner.apply_recipe_from_spec(recipe)
        _write_snapshot_owner(out, user)
        if user:
            _write_file_owner(Path(out["written"]), user)
        if out.get("written"):
            _seal_desktop_artifact(Path(out["written"]))
        return {"result": out}
    except Exception as e:
        traceback.print_exc()
        # Friendly message for common runtime error when polars isn't installed
        if isinstance(e, RuntimeError) and "Polars not installed" in str(e):
            raise HTTPException(status_code=500, detail=str(e))
        if isinstance(e, HTTPException):
            raise
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/apply-patch")
def apply_patch(spec: PatchSpec, request: Request):
    try:
        user = _file_access_user(request)
        _require_owned_file(spec.path, user)
        if spec.recipe:
            # run every recipe step on the whole file so row-changing steps (drops, dedupe) are honored
            out_name = f"patched_{Path(spec.path).stem}_{uuid4().hex[:8]}.csv"
            out_path = OUTPUTS_DIR / out_name
            recipe_dict = dict(spec.recipe)
            recipe_dict["sources"] = [{"path": spec.path}]
            recipe_dict["outputs"] = [{"path": str(out_path)}]
            _require_recipe_sources_owned(recipe_dict, user)
            try:
                recipe_obj = Recipe.model_validate(recipe_dict)
            except Exception:
                recipe_obj = Recipe.parse_obj(recipe_dict)
            result = cleaner.apply_recipe_from_spec(recipe_obj)
            _write_snapshot_owner(result, user)
            upload_path = UPLOAD_DIR / out_name
            readable = desktop_vault.materialize(out_path) if desktop_vault.is_initialized() else out_path
            desktop_vault.copy_to_managed_output(readable, upload_path)
            _write_file_owner(out_path, user)
            _write_file_owner(upload_path, user)
            _copy_text_columns(out_path, upload_path)
            _seal_desktop_artifact(out_path)
            _seal_desktop_artifact(upload_path)
            stat_path = desktop_vault.encrypted_path(upload_path) if desktop_vault.is_initialized() else upload_path
            stat = stat_path.stat()
            return {"patched_path": str(out_path.resolve()), "upload_path": str(upload_path.resolve()), "applied": len(recipe_obj.cleaning_steps), "size": stat.st_size, "modified_at": datetime.utcfromtimestamp(stat.st_mtime).isoformat() + "Z", "mode": "recipe"}
        # read source table as list of dicts
        df = _read_table(spec.path)
        rows = df.to_dicts()
        # apply patches: each patch is {row: int, column: str, value: any}
        applied = 0
        for p in spec.patches:
            try:
                r = int(p.get("row", -1))
                col = p.get("column")
                val = p.get("value")
            except Exception:
                continue
            if r < 0 or r >= len(rows):
                continue
            # ensure column exists; if not, create it
            if col not in rows[r]:
                # add column with empty values for previous rows
                for rr in rows:
                    rr.setdefault(col, "")
            rows[r][col] = val
            applied += 1

        out_name = f"patched_{Path(spec.path).stem}_{uuid4().hex[:8]}.csv"
        out_path = OUTPUTS_DIR / out_name
        # determine column order (preserve original df.columns, but include any new columns appended)
        cols = list(df.columns)
        for r in rows:
            for c in r.keys():
                if c not in cols:
                    cols.append(c)

        staged = desktop_vault.stage_managed_output(out_path)
        with open(staged, "w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(cols)
            for row in rows:
                writer.writerow([row.get(c, "") for c in cols])
        desktop_vault.publish_staged_output(staged, out_path)

        # also copy into uploads for visibility/reuse
        upload_name = out_name
        upload_path = UPLOAD_DIR / upload_name
        readable = desktop_vault.materialize(out_path) if desktop_vault.is_initialized() else out_path
        desktop_vault.copy_to_managed_output(readable, upload_path)
        _write_file_owner(out_path, user)
        _write_file_owner(upload_path, user)

        # gather metadata
        _seal_desktop_artifact(out_path)
        _seal_desktop_artifact(upload_path)
        stat_path = desktop_vault.encrypted_path(upload_path) if desktop_vault.is_initialized() else upload_path
        stat = stat_path.stat()
        size = stat.st_size
        modified_at = datetime.utcfromtimestamp(stat.st_mtime).isoformat() + "Z"

        return {"patched_path": str(out_path.resolve()), "upload_path": str(upload_path.resolve()), "applied": applied, "size": size, "modified_at": modified_at}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/uploads/delete")
def delete_upload(payload: dict, request: Request):
    try:
        user = _file_access_user(request)
        path = payload.get("path")
        if not path:
            raise HTTPException(status_code=400, detail="Missing path")
        resolved = _require_owned_file(path, user).resolve()
        if not resolved.is_relative_to(UPLOAD_DIR.resolve()):
            raise HTTPException(status_code=403, detail="Delete restricted to uploads directory")
        if not desktop_vault.exists(resolved):
            raise HTTPException(status_code=404, detail="File not found")
        associated = {resolved}
        conversion_metadata = resolved.with_suffix(".json")
        if desktop_vault.exists(conversion_metadata):
            try:
                details = json.loads(desktop_vault.read_text(conversion_metadata))
                for key in ("source_path", "normalized_path"):
                    candidate = Path(details.get(key, "")).resolve()
                    if candidate.is_relative_to(UPLOAD_DIR.resolve()):
                        associated.add(candidate)
            except (OSError, ValueError, TypeError):
                logger.exception("Could not read upload metadata while deleting %s", resolved.name)
                raise HTTPException(status_code=500, detail="Could not securely delete upload")
        associated.add(conversion_metadata)
        associated.update(item.with_name(item.name + ".meta.json") for item in tuple(associated))
        for item in associated:
            if item.is_relative_to(UPLOAD_DIR.resolve()):
                desktop_vault.delete(item)
        # attempt to log/audit this deletion
        try:
            logger.info(f"Upload deleted: {resolved}")
        except Exception:
            pass
        try:
            _append_audit_event(Path('data') / 'upload_audit', 'upload_deleted', { 'path': str(resolved), 'deleted_by': None })
        except Exception:
            pass
        # notify websocket clients of updated uploads list
        try:
            import asyncio
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(_broadcast_shared_update_message({"type": "uploads_changed", "deleted": str(resolved)}))
            except RuntimeError:
                pass
        except Exception:
            pass
        return {"deleted": str(resolved)}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/uploads/duplicates")
def find_upload_duplicates(request: Request):
    try:
        user = _file_access_user(request)
        groups = {}
        files = (
            desktop_vault.logical_files(UPLOAD_DIR)
            if desktop_vault.is_initialized()
            else [p for p in UPLOAD_DIR.iterdir() if p.is_file()]
        )
        for p in files:
            if user:
                try:
                    _require_owned_file(str(p), user)
                except HTTPException as error:
                    if error.status_code == 404:
                        continue
                    raise
            try:
                readable = desktop_vault.materialize(p) if desktop_vault.is_initialized() else p
                sz = readable.stat().st_size
            except Exception:
                sz = None
            groups.setdefault(sz, []).append(p)

        dup_groups = []
        for sz, files in groups.items():
            if len(files) < 2:
                continue
            # compute quick sha256 for same-size files to confirm duplicates
            hashes = {}
            for f in files:
                try:
                    readable = desktop_vault.materialize(f) if desktop_vault.is_initialized() else f
                    h = hashlib.sha256()
                    with open(readable, "rb") as fh:
                        while True:
                            chunk = fh.read(8192)
                            if not chunk:
                                break
                            h.update(chunk)
                    digest = h.hexdigest()
                    hashes.setdefault(digest, []).append(str(f.resolve()))
                except Exception:
                    continue
            for digest, paths in hashes.items():
                if len(paths) > 1:
                    dup_groups.append({"hash": digest, "paths": paths, "size": sz})

        return {"duplicates": dup_groups}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/uploads/explanations")
def persist_explanations(spec: ExplanationsLogSpec, request: Request):
    """Persist explanation history for a source upload.

    Body: { source_path, recipe_id, explanations }
    Creates or updates a meta file next to the upload named `<filename>.meta.json` with
    an `explanations_history` array (newest first).
    """
    try:
        user = _file_access_user(request)
        _require_owned_file(spec.source_path, user)
        src = Path(spec.source_path)
        # prefer exact path, otherwise attempt to find matching upload by name
        if not desktop_vault.exists(src):
            candidates = (
                [p for p in desktop_vault.logical_files(UPLOAD_DIR) if p.name == src.name]
                if desktop_vault.is_initialized()
                else list(UPLOAD_DIR.glob(src.name))
            )
            if candidates:
                src = candidates[0]
            else:
                matches = (
                    [p for p in desktop_vault.logical_files(UPLOAD_DIR) if p.name == src.name]
                    if desktop_vault.is_initialized()
                    else [p for p in UPLOAD_DIR.iterdir() if p.name == src.name]
                )
                if matches:
                    src = matches[0]
        if not desktop_vault.exists(src):
            raise HTTPException(status_code=404, detail="Source upload not found")

        meta = src.parent / (src.name + ".meta.json")
        existing = {}
        if desktop_vault.exists(meta):
            try:
                existing = json.loads(desktop_vault.read_text(meta))
            except Exception:
                existing = {}

        hist = existing.get("explanations_history") or []
        entry = {"recipe_id": spec.recipe_id, "timestamp": datetime.now(timezone.utc).isoformat().replace('+00:00','Z'), "explanations": spec.explanations}
        hist.insert(0, entry)
        # cap history length
        existing["explanations_history"] = hist[:20]
        serialized = json.dumps(existing, indent=2, ensure_ascii=False).encode("utf-8")
        if desktop_vault.is_initialized():
            desktop_vault.write_encrypted_bytes(meta, serialized)
        else:
            meta.write_bytes(serialized)
        return {"ok": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/consent/export-job")
def enqueue_export_job(request: Request, user_id: Optional[str] = None):
    try:
        auth_user = _require_job_auth(request)
        requester_id = (auth_user or {}).get("id")
        if not requester_id and _is_local_desktop_mode():
            requester_id = user_id
        if not requester_id:
            raise HTTPException(status_code=401, detail="Authenticated user required")
        if user_id and user_id != requester_id:
            raise HTTPException(status_code=403, detail="Cannot export another user's consent records")
        return _enqueue_consent_job("export_consents", requester_id, requester_id)
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Unable to enqueue consent export job")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/consent/delete-job")
def enqueue_delete_job(request: Request, user_id: Optional[str] = None):
    try:
        auth_user = _require_job_auth(request)
        requester_id = (auth_user or {}).get("id")
        if not requester_id and _is_local_desktop_mode():
            requester_id = user_id
        if not requester_id:
            raise HTTPException(status_code=401, detail="Authenticated user required")
        if user_id and user_id != requester_id:
            raise HTTPException(status_code=403, detail="Cannot delete another user's consent records")
        return _enqueue_consent_job("delete_consents", requester_id, requester_id)
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Unable to enqueue consent deletion job")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/jobs/{job_id}")
def get_job_status(job_id: str, request: Request, download: bool = False):
    try:
        auth_user = _require_job_auth(request)
        if not re.fullmatch(r"job_[0-9a-f]{8}", job_id):
            raise HTTPException(status_code=404, detail="Job not found")
        job_file = _job_file_path(job_id)
        if not desktop_vault.exists(job_file):
            raise HTTPException(status_code=404, detail="Job not found")
        job = _read_job(job_file)
        requester_id = (auth_user or {}).get("id")
        if not _is_local_desktop_mode() and (
            not requester_id or job.get("requester_user_id") != requester_id
        ):
            raise HTTPException(status_code=404, detail="Job not found")
        if download:
            _require_desktop_consent_storage()
            if job.get("type") != "export_consents" or job.get("status") != "completed":
                raise HTTPException(status_code=404, detail="Export not available")
            target_user = job.get("user_id")
            if target_user and _is_opted_out(user_id=target_user):
                _consent_audit("blocked_job_download_opt_out", {"job_id": job_id, "user_id": target_user})
                raise HTTPException(status_code=403, detail="Target user has opted out of exports")
            export_path = (job.get("result") or {}).get("export_path")
            consent_dir = Path("data") / "consents"
            export_dir = consent_dir / "exports"
            if desktop_vault.is_initialized() and (consent_dir.is_symlink() or export_dir.is_symlink()):
                raise desktop_vault.DesktopVaultError("Consent export storage is redirected")
            consent_root = consent_dir.resolve()
            expected_dir = export_dir.resolve()
            if not isinstance(export_path, str):
                raise HTTPException(status_code=404, detail="Export not available")
            if desktop_vault.is_initialized() and (
                Path(export_path).is_symlink() or desktop_vault.encrypted_path(Path(export_path)).is_symlink()
            ):
                raise desktop_vault.DesktopVaultError("Consent export is redirected")
            resolved_export = Path(export_path).resolve()
            expected_name = f"export_{job_id}.json"
            if (
                expected_dir.parent != consent_root
                or resolved_export.parent != expected_dir
                or resolved_export.name != expected_name
                or not desktop_vault.exists(resolved_export)
            ):
                raise HTTPException(status_code=404, detail="Export not available")
            if desktop_vault.is_initialized() and desktop_vault.encrypted_path(resolved_export).is_file():
                if resolved_export.exists() or resolved_export.is_symlink() or desktop_vault.encrypted_path(resolved_export).is_symlink():
                    raise desktop_vault.DesktopVaultError("Consent export copies require review")
                return Response(
                    content=desktop_vault.read_bytes(resolved_export),
                    media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{expected_name}"', "Cache-Control": "no-store"},
                )
            return FileResponse(
                resolved_export,
                filename=expected_name,
                media_type="application/json",
            )
        return {
            "job_id": job_id,
            "type": job.get("type"),
            "status": job.get("status"),
            "created_at": job.get("created_at"),
            "updated_at": job.get("updated_at"),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Unable to retrieve consent job")
        raise HTTPException(status_code=500, detail=str(e))


class ConsentEncryptedDownloadSpec(BaseModel):
    password: str


@app.post("/jobs/{job_id}/encrypted-download")
def encrypted_consent_job_download(job_id: str, spec: ConsentEncryptedDownloadSpec, request: Request):
    if not remote_services.desktop_mode() or not desktop_vault.is_initialized():
        raise HTTPException(status_code=404, detail="Encrypted downloads require the local desktop backend")
    if len(spec.password) < 20 or len(spec.password.encode("utf-8")) > 1024:
        raise HTTPException(status_code=400, detail="Use a passphrase of at least 20 characters")
    download = get_job_status(job_id, request, download=True)
    if isinstance(download, FileResponse):
        content = Path(download.path).read_bytes()
    else:
        content = download.body
    archive_buffer = io.BytesIO()
    with pyzipper.AESZipFile(archive_buffer, "w", compression=pyzipper.ZIP_DEFLATED) as archive:
        archive.setpassword(spec.password.encode("utf-8"))
        archive.setencryption(pyzipper.WZ_AES, nbits=256)
        archive.writestr("consents.json", content)
    return Response(
        content=archive_buffer.getvalue(), media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="falconbroom-consents.zip"', "Cache-Control": "no-store"},
    )


def _enqueue_consent_job(job_type: str, target_user_id: str, requester_user_id: str):
    _require_desktop_consent_storage()
    if job_type not in {"export_consents", "delete_consents"}:
        raise ValueError("Unsupported consent job type")
    if not target_user_id or not requester_user_id:
        raise HTTPException(status_code=400, detail="A user ID is required")
    if job_type == "export_consents" and _is_opted_out(user_id=target_user_id):
        _consent_audit("blocked_enqueue_export_opt_out", {"user_id": target_user_id})
        raise HTTPException(status_code=403, detail="Target user has opted out of exports")

    job = {
        "type": job_type,
        "user_id": target_user_id,
        "requester_user_id": requester_user_id,
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    job_id = _write_job(job)
    _consent_audit(
        "enqueue_export" if job_type == "export_consents" else "enqueue_delete",
        {"job_id": job_id, "user_id": target_user_id},
    )
    task = celery_process_export_job if job_type == "export_consents" else celery_process_delete_job
    try:
        if _is_local_desktop_mode() and os.environ.get("FALCONBROOM_DESKTOP_SECRET"):
            task(job_id, coordinated=True)
        else:
            try:
                task.delay(job_id)
            except Exception:
                task(job_id)
    except Exception as e:
        _update_job_status(job_id, "failed", {"error": "job_dispatch_failed"})
        logger.exception("Consent job dispatch failed for %s", job_id)
        raise HTTPException(status_code=503, detail="Consent job could not be started") from e
    return {"job_id": job_id}
@app.post("/consent")
def record_consent(spec: ConsentSpec, request: Request):
    try:
        _require_desktop_consent_storage()
        auth_user = _require_production_auth(request)
        CONSENT_DIR = Path("data") / "consents"
        _consent_record_files(CONSENT_DIR)
        CONSENT_DIR.mkdir(parents=True, exist_ok=True)
        cid = f"consent_{uuid4().hex[:8]}"
        # prefer explicitly provided IP, otherwise infer from request headers
        ip = spec.ip or request.headers.get("x-forwarded-for") or (request.client.host if request.client else None)
        ua = spec.user_agent or request.headers.get("user-agent")
        payload = {
            "id": cid,
            "user_id": auth_user.get("id") if auth_user else spec.user_id,
            "consents": spec.consents,
            "user_agent": ua,
            "ip": ip,
            "timestamp": datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),
        }
        dest = CONSENT_DIR / f"{cid}.json"
        _write_record(dest, payload)
        # audit
        try:
            _consent_audit("record_consent", {"id": cid, "user_id": payload["user_id"], "ip": ip, "user_agent": ua})
        except Exception:
            if _is_local_desktop_mode() and desktop_vault.is_desktop_enabled():
                raise
            pass
        return {"ok": True, "id": cid}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/consent")
def get_consents(request: Request, user_id: Optional[str] = None):
    try:
        _require_desktop_consent_storage()
        auth_user = _require_production_auth(request)
        if auth_user:
            user_id = auth_user.get("id")
        CONSENT_DIR = Path("data") / "consents"
        out = []
        for p in sorted(_consent_record_files(CONSENT_DIR), key=_record_mtime, reverse=True):
            try:
                data = _read_consent_record(p)
                if data.get("user_id") != user_id:
                    continue
                out.append(data)
            except Exception:
                if desktop_vault.is_initialized():
                    raise
                continue
        return {"consents": out}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/consent/export")
def export_consents(request: Request, user_id: Optional[str] = None):
    """Export consent receipts as a JSON attachment. If `user_id` is provided,
    only exports receipts for that user, otherwise exports all receipts.
    """
    try:
        _require_desktop_consent_storage()
        auth_user = _require_production_auth(request)
        if auth_user:
            user_id = auth_user.get("id")
        CONSENT_DIR = Path("data") / "consents"
        out = []
        if not _consent_record_files(CONSENT_DIR):
            return {"consents": []}
        # if exporting consents for a specific user, ensure they have not opted out
        if user_id and _is_opted_out(user_id=user_id):
            _consent_audit("blocked_export_opt_out", {"user_id": user_id})
            raise HTTPException(status_code=403, detail="Target user has opted out of exports")

        for p in sorted(_consent_record_files(CONSENT_DIR), key=_record_mtime, reverse=True):
            try:
                data = _read_consent_record(p)
                if user_id and data.get("user_id") != user_id:
                    continue
                out.append(data)
            except Exception:
                if desktop_vault.is_initialized():
                    raise
                continue
        # return as inline JSON; clients can save the response
        return {"consents": out}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/consent/{consent_id}")
def delete_consent(consent_id: str, request: Request):
        """Delete a single consent receipt immediately. Also logs an audit entry."""
        try:
            auth_user = _require_production_auth(request)
            CONSENT_DIR = Path("data") / "consents"
            _require_desktop_consent_storage()
            _consent_record_files(CONSENT_DIR)
            p = CONSENT_DIR / f"{consent_id}.json"
            if p.parent.resolve() != CONSENT_DIR.resolve() or not desktop_vault.exists(p):
                raise HTTPException(status_code=404, detail="Consent receipt not found")
            data = _read_consent_record(p)
            if auth_user and data and data.get("user_id") != auth_user.get("id"):
                raise HTTPException(status_code=403, detail="Cannot delete another user's consent record")
            _delete_record(p)
            _consent_audit("delete_consent", {"id": consent_id, "user_id": data.get("user_id") if data else None})
            return {"deleted": consent_id}
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))


@app.delete("/consent")
def delete_consents_by_user(request: Request, user_id: Optional[str] = None):
        """Delete all consent receipts for a given `user_id`. If no user_id provided,
        returns 400. This endpoint can be used to withdraw consent and erase records.
        """
        try:
            _require_desktop_consent_storage()
            auth_user = _require_production_auth(request)
            if auth_user:
                user_id = auth_user.get("id")
            elif not user_id:
                raise HTTPException(status_code=400, detail="Missing user_id")
            CONSENT_DIR = Path("data") / "consents"
            deleted = []
            for p in _consent_record_files(CONSENT_DIR):
                try:
                    data = _read_consent_record(p)
                    if data.get("user_id") == user_id:
                        deleted.append(data.get("id") or p.stem)
                        _delete_record(p)
                except Exception:
                    if desktop_vault.is_initialized():
                        raise
                    continue
            return {"deleted": deleted}
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))


def _write_job(job: dict):
    _require_desktop_consent_storage()
    jid = job.get("id") or f"job_{uuid4().hex[:8]}"
    job["id"] = jid
    job_file = _job_file_path(jid)
    if desktop_vault.is_initialized() and (
        job_file.is_symlink() or desktop_vault.encrypted_path(job_file).is_symlink()
        or (job_file.exists() and desktop_vault.encrypted_path(job_file).exists())
    ):
        raise desktop_vault.DesktopVaultError("Consent job copies require review")
    _write_record(job_file, job)
    return jid


def _job_file_path(job_id: str):
    if not isinstance(job_id, str) or not re.fullmatch(r"job_[0-9a-f]{8}", job_id):
        raise ValueError("Invalid job ID")
    if desktop_vault.is_initialized() and JOBS_DIR.is_symlink():
        raise desktop_vault.DesktopVaultError("Consent job storage is redirected")
    jobs_root = JOBS_DIR.resolve()
    return jobs_root / f"{job_id}.json"


def _read_job(path: Path):
    _require_desktop_consent_storage()
    return _read_consent_record(path)


def _job_files():
    return [path for path in _consent_record_files(JOBS_DIR) if path.match("job_*.json")]


def _update_job_status(jid: str, status: str, result: Optional[dict] = None):
    job_file = _job_file_path(jid)
    try:
        job = _read_job(job_file)
    except Exception:
        if desktop_vault.is_initialized() or (_is_local_desktop_mode() and desktop_vault.is_desktop_enabled()):
            raise
        job = {"id": jid}
    job["status"] = status
    if result is not None:
        job["result"] = result
    job["updated_at"] = datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
    _write_record(job_file, job)


def _process_export_job(job: dict):
    jid = job.get("id")
    user_id = job.get("user_id")
    try:
        _require_desktop_consent_storage()
        if not user_id:
            return {"error": "missing_target_user"}
        # If the job targets an opted-out user, abort and audit
        if user_id and _is_opted_out(user_id=user_id):
            _consent_audit("blocked_process_export_opt_out", {"job_id": jid, "user_id": user_id})
            return {"error": "target_user_opted_out"}

        # gather consents matching user_id (or all)
        CONSENT_DIR = Path("data") / "consents"
        out = []
        for p in sorted(_consent_record_files(CONSENT_DIR), key=_record_mtime, reverse=True):
            try:
                data = _read_consent_record(p)
                if user_id and data.get("user_id") != user_id:
                    continue
                out.append(data)
            except Exception:
                if desktop_vault.is_initialized():
                    raise
                continue
        if desktop_vault.is_initialized() and (CONSENT_DIR.is_symlink() or (CONSENT_DIR / "exports").is_symlink()):
            raise desktop_vault.DesktopVaultError("Consent export storage is redirected")
        consent_root = CONSENT_DIR.resolve()
        export_dir = consent_root / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        export_dir = export_dir.resolve()
        if export_dir.parent != consent_root:
            raise ValueError("Invalid consent export directory")
        export_path = export_dir / f"export_{jid}.json"
        _write_record(export_path, {"consents": out})
        _consent_audit("export_consents", {"job_id": jid, "user_id": user_id, "export_path": str(export_path)})
        return {"export_path": str(export_path), "count": len(out)}
    except Exception as e:
        return {"error": str(e)}


def _process_delete_job(job: dict):
    jid = job.get("id")
    user_id = job.get("user_id")
    try:
        _require_desktop_consent_storage()
        deleted = []
        CONSENT_DIR = Path("data") / "consents"
        for p in _consent_record_files(CONSENT_DIR):
            try:
                data = _read_consent_record(p)
                if data.get("user_id") == user_id:
                    deleted.append(data.get("id") or p.stem)
                    _delete_record(p)
            except Exception:
                if desktop_vault.is_initialized():
                    raise
                continue
        _consent_audit("delete_consents", {"job_id": jid, "user_id": user_id, "deleted": deleted})
        return {"deleted": deleted}
    except Exception as e:
        return {"error": str(e)}


def _run_consent_job(jid: str, processor, coordinated: bool):
    gate = (
        desktop_startup_gate()
        if os.name == "nt" and _is_local_desktop_mode() and desktop_vault.is_desktop_enabled() and not coordinated
        else nullcontext()
    )
    with gate:
        jf = _job_file_path(jid)
        try:
            job = _read_job(jf)
        except Exception:
            if desktop_vault.is_initialized() or (_is_local_desktop_mode() and desktop_vault.is_desktop_enabled()):
                raise
            job = {"id": jid}
        user_id = job.get("user_id")
        account_lock = (
            account_deletion_gate.AccountWriteLock(user_id)
            if isinstance(user_id, str) and _is_uuid(user_id) and not _is_local_desktop_mode()
            else None
        )
        if account_lock is not None:
            account_lock.acquire(exclusive=False)
        try:
            if account_lock is not None and account_deletion_gate.account_is_blocked(user_id):
                logger.info("Skipped consent job while account deletion is active")
                return
            _update_job_status(jid, "processing")
            res = processor(job)
            _update_job_status(jid, "completed" if not res.get('error') else 'failed', res)
        finally:
            if account_lock is not None:
                account_lock.release()


@celery_app.task(name='fbroom.process_export_job')
def celery_process_export_job(jid: str, coordinated: bool = False):
    _run_consent_job(jid, _process_export_job, coordinated)


@celery_app.task(name='fbroom.process_delete_job')
def celery_process_delete_job(jid: str, coordinated: bool = False):
    _run_consent_job(jid, _process_delete_job, coordinated)


# --- Simple user account and Utah-style privacy request flow ---


class UserCreate(BaseModel):
    username: str
    email: str
    password: str
    role: Optional[str] = None


class UserLogin(BaseModel):
    username: Optional[str] = None
    email: Optional[str] = None
    password: str
    persistent: Optional[bool] = False


class DeleteAccountRequest(BaseModel):
    password: str
    confirm_text: str
    test_anon_key: Optional[str] = None
    test_user_id: Optional[str] = None


def _users_dir():
    d = Path("data") / "users"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _sessions_dir():
    d = Path("data") / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _hash_password(password: str, salt: Optional[bytes] = None):
    if salt is None:
        salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)
    return salt.hex(), dk.hex()


def _verify_password(password: str, salt_hex: str, hash_hex: str) -> bool:
    salt = bytes.fromhex(salt_hex)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)
    return dk.hex() == hash_hex


def _is_uuid(value: Optional[str]) -> bool:
    try:
        UUID(str(value))
        return True
    except (TypeError, ValueError):
        return False


def _find_user_by_username(username: str):
    d = _users_dir()
    for p in d.glob("*.json"):
        try:
            u = json.loads(p.read_text(encoding="utf-8"))
            if u.get("username") == username:
                return u
        except Exception:
            continue
    return None


def _find_user_by_email(email: str):
    d = _users_dir()
    for p in d.glob("*.json"):
        try:
            u = json.loads(p.read_text(encoding="utf-8"))
            if u.get("email") == email:
                return u
        except Exception:
            continue
    return None


def _create_user(username: str, email: str, password: str, role: Optional[str] = None, is_admin: bool = False):
    uid = f"user_{uuid4().hex[:8]}"
    salt, ph = _hash_password(password)
    # normalize role
    allowed_roles = ("member", "admin")
    r = (role or "member")
    if r not in allowed_roles:
        r = "member"
    user = {
        "id": uid,
        "username": username,
        "email": email,
        "pw_salt": salt,
        "pw_hash": ph,
        "auth_provider": "local",
        "created_at": datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),
        "role": r,
        "is_admin": True if (is_admin or r == "admin") else False,
    }
    p = _users_dir() / f"{uid}.json"
    p.write_text(json.dumps(user, indent=2, ensure_ascii=False), encoding="utf-8")
    _consent_audit("create_user", {"user_id": uid, "username": username, "email": email, "role": user.get("role")})
    return user


def _create_session(user_id: str, duration_seconds: Optional[int] = 60 * 60 * 24 * 7):
    # Create a JWT for production-style bearer sessions
    jwt_secret = JWT_SECRET
    jwt_algo = JWT_ALGO
    now = datetime.now(timezone.utc)
    jti = uuid4().hex
    payload = {"sub": user_id, "iat": int(now.timestamp()), "jti": jti}
    if duration_seconds is not None:
        exp = now.timestamp() + float(duration_seconds)
        payload["exp"] = int(exp)
    token = jwt.encode(payload, jwt_secret, algorithm=jwt_algo)
    # persist a lightweight session record for revocation/inspection
    try:
        s = {"token": token, "user_id": user_id, "created_at": now.isoformat() + "Z", "jti": jti}
        p = _sessions_dir() / f"session_{jti}.json"
        p.write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return token


def _create_session_tokens(user_id: str, access_seconds: int = 60 * 15, refresh_seconds: Optional[int] = 60 * 60 * 24 * 30, persistent: bool = False, ip: Optional[str] = None, user_agent: Optional[str] = None):
    jwt_secret = JWT_SECRET
    jwt_algo = JWT_ALGO
    now = datetime.now(timezone.utc)
    rjti = uuid4().hex
    ajti = uuid4().hex

    # Refresh token: if persistent, omit exp to allow server-side session file to control lifetime
    refresh_payload = {"sub": user_id, "iat": int(now.timestamp()), "jti": rjti, "purpose": "refresh"}
    if not persistent and refresh_seconds is not None:
        refresh_payload["exp"] = int(now.timestamp() + float(refresh_seconds))
    refresh_token = jwt.encode(refresh_payload, jwt_secret, algorithm=jwt_algo)

    # Access token references the refresh jti so we can validate against the session record
    access_payload = {"sub": user_id, "iat": int(now.timestamp()), "jti": ajti, "rjti": rjti}
    if access_seconds is not None:
        access_payload["exp"] = int(now.timestamp() + float(access_seconds))
    access_token = jwt.encode(access_payload, jwt_secret, algorithm=jwt_algo)

    # persist session record keyed by refresh jti
    try:
        s = {
            "refresh_jti": rjti,
            "access_jti": ajti,
            "user_id": user_id,
            "created_at": now.isoformat() + "Z",
            "last_seen": now.isoformat() + "Z",
            "ip": ip,
            "user_agent": user_agent,
        }
        p = _sessions_dir() / f"session_{rjti}.json"
        # write with optional encryption or restrictive permissions
        try:
            _write_session_file(p, s)
        except Exception:
            p.write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")
            try:
                os.chmod(p, 0o600)
            except Exception:
                pass
    except Exception:
        pass

    return {"access_token": access_token, "refresh_token": refresh_token, "refresh_jti": rjti, "access_jti": ajti}


def _get_user_by_id(user_id: str):
    p = _users_dir() / f"{user_id}.json"
    if not p.exists():
        return None
    try:
        user = json.loads(p.read_text(encoding="utf-8"))
        if user.get("account_deletion_status") == "pending":
            return None
        return user
    except Exception:
        return None


def _find_team_owner_by_name(team_name: str):
    """Find a canonical owner user object for a given team name.
    Preference: user with explicit 'team_owner' flag; otherwise first user with matching team_name.
    """
    if not team_name:
        return None
    try:
        udir = _users_dir()
        candidates = []
        for p in udir.glob("*.json"):
            try:
                uu = json.loads(p.read_text(encoding="utf-8"))
                if uu.get("team_name") == team_name:
                    if uu.get("team_owner"):
                        return uu
                    candidates.append(uu)
            except Exception:
                continue
        if candidates:
            return candidates[0]
    except Exception:
        pass
    return None


TEAM_ROLES = ("member", "admin", "guest")


def _team_owner_for(user: dict):
    """Return the owner record of the team this user belongs to (or owns), else None."""
    if not user:
        return None
    if user.get("team_name"):
        return _find_team_owner_by_name(user.get("team_name")) or user
    email = (user.get("email") or "").lower()
    if not email:
        return None
    try:
        for p in _users_dir().glob("*.json"):
            try:
                uu = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            if email in [str(m).lower() for m in (uu.get("team_members") or [])]:
                return uu
    except Exception:
        pass
    return None


def _get_user_from_token(
    token: str,
    request: Optional[Request] = None,
    *,
    allow_deleting: bool = False,
    create_local: bool = True,
):
    # Support both pre-existing session files and JWT tokens
    try:
        # if token contains dots assume JWT
        if "." in token:
            jwt_secret = JWT_SECRET
            jwt_algo = JWT_ALGO
            try:
                payload = jwt.decode(token, jwt_secret, algorithms=[jwt_algo], leeway=60)
                try:
                    kid = jwt.get_unverified_header(token).get('kid')
                except Exception:
                    kid = None
                logger.info(f"Token verified with local JWT_SECRET (kid={kid})")
            except Exception:
                # Initial HS256 decode failed. Try structured fallbacks:
                # 1) If SUPABASE_JWT_SECRET is set, try decode with it (HS256).
                # 2) If available, use JWKS (PyJWKClient) to verify ES256/RS256 tokens.
                # If neither works, fail (no signature-less decoding).
                payload = None
                supa_secret = os.environ.get('SUPABASE_JWT_SECRET')
                if supa_secret:
                    try:
                        payload = jwt.decode(token, supa_secret, algorithms=[jwt_algo], leeway=60)
                        try:
                            kid = jwt.get_unverified_header(token).get('kid')
                        except Exception:
                            kid = None
                        logger.info(f"Token verified with SUPABASE_JWT_SECRET (kid={kid})")
                    except Exception:
                        payload = None

                # If still not decoded, attempt JWKS verification using SUPABASE_JWKS_URL or SUPABASE_URL
                if not payload and PyJWKClient is not None:
                    try:
                        jwks_url = os.environ.get('SUPABASE_JWKS_URL')
                        if not jwks_url:
                            supabase_url = os.environ.get('SUPABASE_URL')
                            if supabase_url:
                                jwks_url = supabase_url.rstrip('/') + '/auth/v1/.well-known/jwks.json'
                        # As a last resort, try issuer from unverified claims
                        if not jwks_url:
                            try:
                                unverified = jwt.decode(token, options={"verify_signature": False})
                                iss = unverified.get('iss')
                                if iss:
                                    jwks_url = iss.rstrip('/') + '/.well-known/jwks.json'
                            except Exception:
                                jwks_url = None
                        if jwks_url:
                            try:
                                # Try cached JWKS first
                                try:
                                    jwks = _fetch_jwks_cached(jwks_url)
                                except Exception:
                                    jwks = None
                                try:
                                    kid = jwt.get_unverified_header(token).get('kid')
                                except Exception:
                                    kid = None

                                key_dict = None
                                if jwks and kid:
                                    key_dict = _find_jwk_for_kid(jwks, kid)

                                if key_dict:
                                    # Try to build public key from JWK locally to avoid extra network calls
                                    try:
                                        jwk_json = json.dumps(key_dict)
                                        public_key = None
                                        try:
                                            public_key = jwt.algorithms.RSAAlgorithm.from_jwk(jwk_json)
                                        except Exception:
                                            try:
                                                public_key = jwt.algorithms.ECAlgorithm.from_jwk(jwk_json)
                                            except Exception:
                                                public_key = None
                                        if public_key is None:
                                            raise Exception("Unsupported JWK algorithm for local key construction")
                                        payload = jwt.decode(token, public_key, algorithms=["ES256", "RS256"], leeway=60, options={"verify_aud": False})
                                        logger.info(f"Token verified via cached JWKS {jwks_url} (kid={kid})")
                                    except Exception:
                                        # Local construction failed — fall back to PyJWKClient if available
                                        try:
                                            if PyJWKClient is not None:
                                                jwks_client = PyJWKClient(jwks_url)
                                                signing_key = jwks_client.get_signing_key_from_jwt(token)
                                                public_key = signing_key.key
                                                payload = jwt.decode(token, public_key, algorithms=["ES256", "RS256"], leeway=60, options={"verify_aud": False})
                                                logger.info(f"Token verified via JWKS {jwks_url} (kid={kid})")
                                            else:
                                                raise
                                        except Exception:
                                            logger.exception("JWKS verification attempt failed")
                                            payload = None
                                else:
                                    # No matching kid in cached JWKS — try fetching via PyJWKClient as fallback
                                    try:
                                        if PyJWKClient is not None:
                                            jwks_client = PyJWKClient(jwks_url)
                                            signing_key = jwks_client.get_signing_key_from_jwt(token)
                                            public_key = signing_key.key
                                            payload = jwt.decode(token, public_key, algorithms=["ES256", "RS256"], leeway=60, options={"verify_aud": False})
                                            try:
                                                kid = jwt.get_unverified_header(token).get('kid')
                                            except Exception:
                                                kid = None
                                            logger.info(f"Token verified via JWKS {jwks_url} (kid={kid})")
                                        else:
                                            payload = None
                                    except Exception:
                                        logger.exception("JWKS verification attempt failed")
                                        payload = None
                            except Exception:
                                payload = None
                    except Exception:
                        payload = None

                if not payload:
                    logger.info("Token could not be decoded with configured secrets or JWKS")
                    return None

                # build minimal user object from decoded claims and map/create local user
                uid = payload.get('sub') or payload.get('user_id') or payload.get('aud')
                if not uid:
                    logger.info("Token decoded but no uid found in claims")
                    return None
                if _is_uuid(str(uid)) and not _is_local_desktop_mode():
                    try:
                        if not allow_deleting:
                            lock = getattr(request.state, "account_write_lock", None) if request else None
                            if request is not None and lock is None:
                                lock = account_deletion_gate.AccountWriteLock(str(uid))
                                lock.acquire(exclusive=False)
                                try:
                                    blocked = account_deletion_gate.account_is_blocked(str(uid))
                                except BaseException:
                                    lock.release()
                                    raise
                                if blocked:
                                    lock.release()
                                    request.state.account_deletion_active = True
                                    return None
                                request.state.account_write_lock = lock
                            elif account_deletion_gate.account_is_blocked(str(uid)):
                                if request is not None:
                                    request.state.account_deletion_active = True
                                return None
                    except account_deletion_gate.AccountDeletionGateError:
                        logger.exception("Could not verify Supabase account deletion state")
                        if request is not None:
                            request.state.account_deletion_unavailable = True
                        return None
                    except TimeoutError:
                        if request is not None:
                            request.state.account_deletion_active = True
                        return None
                local_path = _users_dir() / f"{uid}.json"
                if local_path.is_file():
                    try:
                        local = json.loads(local_path.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        local = None
                    if local:
                        if not allow_deleting and local.get("account_deletion_status") == "pending":
                            if request is not None:
                                request.state.account_deletion_active = True
                            return None
                        return local
                user = {
                    'id': uid,
                    'username': payload.get('email') or str(uid),
                    'email': payload.get('email'),
                    'created_at': datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),
                    'role': payload.get('role') or payload.get('app_role') or 'member',
                    'is_admin': True if (payload.get('role') == 'admin') else False,
                    'auth_provider': 'supabase' if _is_uuid(uid) else 'local',
                }
                if not create_local:
                    return user
                try:
                    p = _users_dir() / f"{uid}.json"
                    p.write_text(json.dumps(user, indent=2, ensure_ascii=False), encoding='utf-8')
                    logger.info(f"Created local user file from token: {p}")
                    try:
                        _consent_audit('create_user_from_supabase', {'user_id': uid, 'email': user.get('email')})
                    except Exception:
                        pass
                    return user
                except Exception:
                    return {
                        'id': uid,
                        'email': payload.get('email'),
                        'username': payload.get('email') or uid,
                        'role': payload.get('role') or payload.get('app_role') or 'authenticated',
                        'is_admin': payload.get('role') == 'admin'
                    }
            uid = payload.get("sub")
            # Refresh tokens carry purpose="refresh" and their jti is the session key
            if payload.get("purpose") == "refresh":
                rjti = payload.get("jti")
                if not rjti:
                    return None
                p = _sessions_dir() / f"session_{rjti}.json"
                if not p.exists():
                    return None
                # update last_seen
                try:
                    s = _read_session_file(p)
                    s["last_seen"] = datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
                    try:
                        _write_session_file(p, s)
                    except Exception:
                        p.write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")
                except Exception:
                    pass
                return _get_user_by_id(uid)
            # Access tokens carry rjti linking to session record
            rjti = payload.get("rjti")
            if not rjti:
                return None
            p = _sessions_dir() / f"session_{rjti}.json"
            if not p.exists():
                return None
            # update last_seen
            try:
                s = _read_session_file(p)
                s["last_seen"] = datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
                try:
                    _write_session_file(p, s)
                except Exception:
                    p.write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
            return _get_user_by_id(uid)
    except Exception:
        pass
    # fallback: legacy session file keyed by jti or token
    p = _sessions_dir() / f"session_{token}.json"
    if not p.exists():
        return None
    try:
        s = json.loads(p.read_text(encoding="utf-8"))
        return _get_user_by_id(s.get("user_id"))
    except Exception:
        return None


def _send_email_message(to_email: str, subject: str, body: str):
    smtp_host = os.environ.get("SMTP_HOST")
    smtp_port = int(os.environ.get("SMTP_PORT", "587"))
    smtp_user = os.environ.get("SMTP_USER")
    smtp_pass = os.environ.get("SMTP_PASS")
    from_addr = os.environ.get("FROM_EMAIL") or "noreply@falconbroom.local"
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_email
    msg.set_content(body)
    if not smtp_host:
        # no SMTP configured: persist locally so the message can be retrieved, and report not sent
        try:
            edir = Path("data") / "emails"
            edir.mkdir(parents=True, exist_ok=True)
            (edir / f"email_{uuid4().hex}.json").write_text(json.dumps({"to": to_email, "subject": subject, "body": body}, indent=2), encoding="utf-8")
        except Exception:
            pass
        return False
    import smtplib
    with remote_services.network_access("smtp"):
        with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as s:
            try:
                s.starttls()
            except Exception:
                pass
            if smtp_user and smtp_pass:
                s.login(smtp_user, smtp_pass)
            s.send_message(msg)
    return True


# Session file helpers: optional encryption using SESSION_ENCRYPTION_KEY env var.
def _get_session_encryption_key():
    k = os.environ.get("SESSION_ENCRYPTION_KEY")
    if not k:
        return None
    try:
        return k.encode('utf-8')
    except Exception:
        return None

def _write_session_file(path: Path, obj: dict):
    key = _get_session_encryption_key()
    data = json.dumps(obj, indent=2, ensure_ascii=False).encode('utf-8')
    if key:
        try:
            # use cryptography.Fernet if available
            from cryptography.fernet import Fernet
            f = Fernet(key)
            enc = f.encrypt(data)
            path.write_bytes(enc)
            try:
                os.chmod(path, 0o600)
            except Exception:
                pass
            return
        except Exception:
            pass
    # fallback: write plaintext and tighten perms when possible
    path.write_text(data.decode('utf-8'), encoding='utf-8')
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass

def _read_session_file(path: Path):
    key = _get_session_encryption_key()
    raw = path.read_bytes()
    if key:
        try:
            from cryptography.fernet import Fernet
            f = Fernet(key)
            dec = f.decrypt(raw)
            return json.loads(dec.decode('utf-8'))
        except Exception:
            pass
    try:
        return json.loads(raw.decode('utf-8'))
    except Exception:
        # fall back to reading as text
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except Exception:
            return {}
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_email
    msg.set_content(body)
    # If SMTP configured, send; otherwise persist to data/emails for dev
    if smtp_host and smtp_user and smtp_pass:
        try:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as s:
                s.starttls()
                s.login(smtp_user, smtp_pass)
                s.send_message(msg)
            return True
        except Exception:
            pass
    # fallback: write to data/emails
    try:
        emdir = Path("data") / "emails"
        emdir.mkdir(parents=True, exist_ok=True)
        fn = emdir / f"email_{uuid4().hex}.txt"
        fn.write_text(f"To: {to_email}\nSubject: {subject}\n\n{body}\n", encoding="utf-8")
        return True
    except Exception:
        return False


if __name__ == '__main__':
    # Programmatic Uvicorn entrypoint for local development and tooling.
    # This ensures `python fbroom/main.py` behaves like `uvicorn fbroom.main:app`.
    try:
        import uvicorn
    except Exception:
        raise

    host = os.environ.get('HOST', '127.0.0.1')
    port = int(os.environ.get('PORT', os.environ.get('PORT', '3009')))
    log_level = os.environ.get('LOG_LEVEL', 'info').lower()
    reload_flag = os.environ.get('DEV_RELOAD', 'false').lower() in ('1', 'true', 'yes')

    # Pass the already-imported `app` object to avoid re-importing this module
    uvicorn.run(app, host=host, port=port, log_level=log_level, reload=reload_flag)


def _make_verification_token(user_id: str, email: str, expires_seconds: int = 60 * 60 * 24):
    jwt_secret = JWT_SECRET
    jwt_algo = JWT_ALGO
    now = datetime.now(timezone.utc)
    exp = now.timestamp() + expires_seconds
    payload = {"sub": user_id, "email": email, "purpose": "verify_email", "iat": int(now.timestamp()), "exp": int(exp), "jti": uuid4().hex}
    return jwt.encode(payload, jwt_secret, algorithm=jwt_algo)


def _make_invite_token(inviter_id: str, invitee_email: str, team_name: Optional[str] = None, expires_seconds: int = 60 * 60 * 24 * 7, role: str = "member"):
    jwt_secret = JWT_SECRET
    jwt_algo = JWT_ALGO
    now = datetime.now(timezone.utc)
    exp = now.timestamp() + expires_seconds
    payload = {"inviter": inviter_id, "email": invitee_email, "team": team_name, "role": role, "purpose": "invite", "iat": int(now.timestamp()), "exp": int(exp), "jti": uuid4().hex}
    return jwt.encode(payload, jwt_secret, algorithm=jwt_algo)


def _require_auth(request: Request):
    verified = getattr(request.state, "desktop_verified_user", None)
    if verified is not None:
        return verified
    auth = request.headers.get("authorization") or request.headers.get("Authorization")
    if not auth or not auth.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    token = auth.split(None, 1)[1].strip()
    allow_deleting = request.url.path in {"/account/delete", "/dsar/delete"}
    user = _get_user_from_token(
        token,
        request,
        allow_deleting=allow_deleting,
        create_local=not allow_deleting,
    )
    if not user:
        if getattr(request.state, "account_deletion_unavailable", False):
            raise HTTPException(status_code=503, detail="Account data is temporarily unavailable")
        if getattr(request.state, "account_deletion_active", False):
            raise HTTPException(status_code=423, detail="Account deletion is in progress")
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    if (
        _is_supabase_account(user)
        and not _is_local_desktop_mode()
        and request.url.path not in {"/account/delete", "/dsar/delete"}
        and getattr(request.state, "account_write_lock", None) is None
    ):
        try:
            lock = account_deletion_gate.AccountWriteLock(str(user["id"]))
            lock.acquire(exclusive=False)
            try:
                if account_deletion_gate.account_is_blocked(str(user["id"])):
                    raise HTTPException(status_code=423, detail="Account deletion is in progress")
            except BaseException:
                lock.release()
                raise
            request.state.account_write_lock = lock
        except TimeoutError as error:
            raise HTTPException(status_code=423, detail="Account deletion is in progress") from error
        except account_deletion_gate.AccountDeletionGateError as error:
            logger.exception("Could not verify account write coordination")
            raise HTTPException(status_code=503, detail="Account data is temporarily unavailable") from error
    return user


def _is_local_desktop_mode():
    return os.environ.get("FALCONBROOM_LOCAL_MODE", "").strip().lower() in {"1", "true", "yes"}


def _require_job_auth(request: Request):
    if _is_local_desktop_mode():
        return None
    return _require_auth(request)


def _require_team_features():
    if not TEAM_FEATURES_ENABLED or (
        _is_local_desktop_mode() and os.environ.get("FALCONBROOM_DESKTOP_ACCOUNT_ISOLATION") == "1"
    ):
        raise HTTPException(status_code=404, detail="Team and sharing features are disabled")


def _require_production_auth(request: Request):
    if os.environ.get("ENV", "").strip().lower() == "production":
        return _require_auth(request)
    return None


def _require_admin(request: Request):
    # allow admin by bearer token user role or by ADMIN_TOKEN header
    try:
        user = None
        try:
            user = _require_auth(request)
        except Exception:
            user = None
        if user and (user.get('role') == 'admin' or user.get('is_admin')):
            return user
        # fallback: allow with ADMIN_TOKEN env var or AUDIT_EXPORT_KEY header
        hdr = request.headers.get('X-Admin-Token') or request.headers.get('X-Audit-Export-Key')
        if hdr and (hdr == os.environ.get('ADMIN_TOKEN') or hdr == os.environ.get('AUDIT_EXPORT_KEY')):
            return {'id': 'system', 'username': 'admin-token'}
    except Exception:
        pass
    raise HTTPException(status_code=403, detail='Admin required')


@app.post("/signup")
def signup(spec: UserCreate):
    try:
        if _find_user_by_username(spec.username):
            raise HTTPException(status_code=400, detail="Username already exists")
        if _find_user_by_email(spec.email):
            raise HTTPException(status_code=400, detail="Email already registered")
        # honor requested role, but prevent self-assigning admin unless a valid ADMIN_TOKEN header provided
        requested_role = getattr(spec, 'role', None) or None
        role_to_assign = None
        if requested_role == 'admin':
            # require admin token header to allow creating an admin via signup
            hdr = None
            try:
                hdr = None
            except Exception:
                hdr = None
            # Check explicit ADMIN_TOKEN env or header - prefer header
            try:
                header_token = None
            except Exception:
                header_token = None
            # default: disallow admin signup
            if os.environ.get('ADMIN_TOKEN') and False:
                role_to_assign = 'admin'
            else:
                role_to_assign = 'member'
        else:
            role_to_assign = requested_role or 'member'
        user = _create_user(spec.username, spec.email, spec.password, role=role_to_assign)
        # send verification email if email present
        try:
            if spec.email:
                token = _make_verification_token(user.get("id"), spec.email)
                link = os.environ.get("APP_URL", "http://localhost:3000") + f"/verify-email?token={token}"
                _send_email_message(spec.email, "Verify your FalconBroom email", f"Please verify your email by visiting: {link}")
                _consent_audit("send_verification", {"user_id": user.get("id"), "email": spec.email})
        except Exception:
            pass
        return {"ok": True, "user_id": user["id"]}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/login")
def login(spec: UserLogin, request: Request, response: Response):
    try:
        user = None
        if spec.username:
            user = _find_user_by_username(spec.username)
        if not user and spec.email:
            user = _find_user_by_email(spec.email)
        if not user:
            raise HTTPException(status_code=400, detail="Invalid credentials")
        if not _verify_password(spec.password, user.get("pw_salt"), user.get("pw_hash")):
            raise HTTPException(status_code=400, detail="Invalid credentials")
        # Create access + refresh tokens; include request metadata if available
        req = None
        try:
            # FastAPI will inject Request if provided; attempt to get from locals
            req = globals().get('request')
        except Exception:
            req = None
        ip = None
        ua = None
        # If a Request object is available via the framework, capture client info
        try:
            # 'spec' is the body model; the actual Request is not passed here. Use environment heuristics.
            pass
        except Exception:
            pass
        ip = None
        ua = None
        try:
            ip = request.client.host if getattr(request, 'client', None) else None
            ua = request.headers.get('user-agent')
        except Exception:
            pass
        tokens = _create_session_tokens(user.get("id"), persistent=getattr(spec, "persistent", False), ip=ip, user_agent=ua)
        # set httpOnly refresh cookie; access token returned in body only
        cookie_name = os.environ.get("REFRESH_COOKIE_NAME") or "falconbroom_refresh"
        secure_flag = True if os.environ.get("ENV") == "production" else False
        # For production, prefer SameSite=None with Secure; for local dev use Lax so browsers will send cookie
        samesite_flag = "none" if secure_flag else "lax"
        cookie_domain = os.environ.get("COOKIE_DOMAIN") or None
        try:
            response.set_cookie(cookie_name, tokens.get("refresh_token"), httponly=True, samesite=samesite_flag, secure=secure_flag, domain=cookie_domain)
        except Exception:
            pass
        _consent_audit("login", {"user_id": user.get("id")})
        resp = {"access_token": tokens.get("access_token"), "user_id": user.get("id")}
        # In non-production dev environments, return the refresh token in the body to aid local dev flows
        if os.environ.get("ENV") != "production":
            try:
                resp["refresh_token"] = tokens.get("refresh_token")
            except Exception:
                pass
        return resp
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/logout")
def logout(request: Request, response: Response):
    try:
        auth = request.headers.get("authorization") or request.headers.get("Authorization")
        if not auth or not auth.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="Missing Authorization header")
        token = auth.split(None, 1)[1].strip()
        # If token is a JWT, decode to find the session refresh jti and remove the session record
        try:
            if "." in token:
                jwt_secret = JWT_SECRET
                jwt_algo = JWT_ALGO
                payload = jwt.decode(token, jwt_secret, algorithms=[jwt_algo])
                # refresh tokens have purpose="refresh" and jti is the session key
                if payload.get("purpose") == "refresh":
                    rjti = payload.get("jti")
                else:
                    rjti = payload.get("rjti")
                    if rjti:
                        p = _sessions_dir() / f"session_{rjti}.json"
                        if p.exists():
                            p.unlink()
                        # clear cookie
                        cookie_name = os.environ.get("REFRESH_COOKIE_NAME") or "falconbroom_refresh"
                        try:
                            response.delete_cookie(cookie_name)
                        except Exception:
                            pass
                        return {"ok": True}
        except Exception:
            pass
        # Fallback: legacy session file keyed by token
        p = _sessions_dir() / f"session_{token}.json"
        if p.exists():
            p.unlink()
        cookie_name = os.environ.get("REFRESH_COOKIE_NAME") or "falconbroom_refresh"
        try:
            response.delete_cookie(cookie_name)
        except Exception:
            pass
        return {"ok": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/verify-email")
def verify_email(payload: dict):
    try:
        token = payload.get("token")
        if not token:
            raise HTTPException(status_code=400, detail="Missing token")
        jwt_secret = JWT_SECRET
        jwt_algo = JWT_ALGO
        try:
            # Allow small clock skew when verifying tokens
            data = jwt.decode(token, jwt_secret, algorithms=[jwt_algo], leeway=60)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid or expired token")
        if data.get("purpose") != "verify_email":
            raise HTTPException(status_code=400, detail="Invalid token purpose")
        uid = data.get("sub")
        email = data.get("email")
        user = _get_user_by_id(uid)
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        user["email_verified"] = True
        user["email"] = email
        p = _users_dir() / f"{uid}.json"
        p.write_text(json.dumps(user, indent=2, ensure_ascii=False), encoding="utf-8")
        _consent_audit("verify_email", {"user_id": uid, "email": email})
        return {"ok": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/refresh")
async def refresh_token(request: Request, response: Response):
    try:
        # read refresh token from httpOnly cookie
        cookie_name = os.environ.get("REFRESH_COOKIE_NAME") or "falconbroom_refresh"
        token = None
        try:
            token = request.cookies.get(cookie_name)
        except Exception:
            token = None
        # If cookie is missing, allow dev-only fallback to accept a refresh token in the JSON body
        if not token:
            # 1) Check Authorization header for Bearer token (dev-only)
            auth_hdr = request.headers.get("authorization") or request.headers.get("Authorization")
            if auth_hdr and auth_hdr.lower().startswith("bearer ") and os.environ.get("ENV") != "production":
                token = auth_hdr.split(None, 1)[1].strip()
                logger.info("Using refresh token from Authorization header (dev-only)")

            # 2) If still missing, allow dev-only JSON body fallback
            if not token:
                if os.environ.get("ENV") != "production":
                    try:
                        body = await request.json()
                        token = body.get("refresh_token")
                    except Exception:
                        token = None
            if not token:
                raise HTTPException(status_code=400, detail="Missing refresh_token")
        jwt_secret = JWT_SECRET
        jwt_algo = JWT_ALGO
        try:
            data = jwt.decode(token, jwt_secret, algorithms=[jwt_algo], leeway=60)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid or expired refresh token")
        if data.get("purpose") != "refresh":
            raise HTTPException(status_code=400, detail="Invalid token purpose")
        old_rjti = data.get("jti")
        if not old_rjti:
            raise HTTPException(status_code=400, detail="Invalid token")
        p = _sessions_dir() / f"session_{old_rjti}.json"
        if not p.exists():
            # Possible token reuse or already-rotated token
            raise HTTPException(status_code=401, detail="Session revoked or token reuse detected")

        # Read existing session and create rotated session with new refresh jti
        try:
            s = _read_session_file(p)
        except Exception:
            s = {}

        now = datetime.now(timezone.utc)
        new_rjti = uuid4().hex
        new_ajti = uuid4().hex

        # create new refresh token (rotate)
        refresh_payload = {"sub": data.get("sub"), "iat": int(now.timestamp()), "jti": new_rjti, "purpose": "refresh"}
        # preserve expiration semantics: if previous had exp, include similar TTL
        if data.get("exp"):
            ttl = int(data.get("exp")) - int(data.get("iat") or int(now.timestamp()))
            if ttl > 0:
                refresh_payload["exp"] = int(now.timestamp() + ttl)
        new_refresh_token = jwt.encode(refresh_payload, jwt_secret, algorithm=jwt_algo)

        # create new access token referencing new refresh jti
        access_payload = {"sub": data.get("sub"), "iat": int(now.timestamp()), "jti": new_ajti, "rjti": new_rjti}
        access_payload["exp"] = int(now.timestamp() + float(60 * 15))
        access_token = jwt.encode(access_payload, jwt_secret, algorithm=jwt_algo)

        # write new session file and remove old one
        try:
            new_s = {
                "refresh_jti": new_rjti,
                "access_jti": new_ajti,
                "user_id": s.get("user_id") or data.get("sub"),
                "created_at": s.get("created_at") or now.isoformat() + "Z",
                "last_seen": now.isoformat() + "Z",
                "ip": s.get("ip"),
                "user_agent": s.get("user_agent"),
            }
            p_new = _sessions_dir() / f"session_{new_rjti}.json"
            _write_session_file(p_new, new_s)
            try:
                p.unlink()
            except Exception:
                pass
        except Exception:
            pass

        # set rotated refresh cookie
        secure_flag = True if os.environ.get("ENV") == "production" else False
        samesite_flag = "none" if secure_flag else "lax"
        cookie_domain = os.environ.get("COOKIE_DOMAIN") or None
        try:
            response.set_cookie(cookie_name, new_refresh_token, httponly=True, samesite=samesite_flag, secure=secure_flag, domain=cookie_domain)
        except Exception:
            pass

        return {"access_token": access_token}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/sessions")
def list_sessions(request: Request):
    try:
        user = _require_auth(request)
        sessions = []
        d = _sessions_dir()
        for p in d.glob("session_*.json"):
            try:
                s = json.loads(p.read_text(encoding="utf-8"))
                if s.get("user_id") == user.get("id"):
                    sessions.append({"refresh_jti": s.get("refresh_jti"), "access_jti": s.get("access_jti"), "created_at": s.get("created_at"), "last_seen": s.get("last_seen"), "ip": s.get("ip"), "user_agent": s.get("user_agent")})
            except Exception:
                continue
        return {"sessions": sessions}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/sessions/revoke")
def revoke_session(request: Request, payload: dict):
    try:
        user = _require_auth(request)
        jti = payload.get("jti")
        if not jti:
            raise HTTPException(status_code=400, detail="Missing jti")
        p = _sessions_dir() / f"session_{jti}.json"
        if not p.exists():
            return {"ok": True}
        try:
            s = json.loads(p.read_text(encoding="utf-8"))
            if s.get("user_id") != user.get("id"):
                raise HTTPException(status_code=403, detail="Not allowed")
        except HTTPException:
            raise
        except Exception:
            pass
        p.unlink()
        return {"ok": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/sessions/revoke_all")
def revoke_all_sessions(request: Request):
    """Revoke all refresh sessions for the authenticated user."""
    try:
        user = _require_auth(request)
        d = _sessions_dir()
        count = 0
        for p in d.glob("session_*.json"):
            try:
                s = _read_session_file(p)
                if s.get("user_id") == user.get("id"):
                    try:
                        p.unlink()
                        count += 1
                    except Exception:
                        pass
            except Exception:
                continue
        return {"ok": True, "revoked": count}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/dsar/request")
def dsar_request(request: Request, payload: dict):
    """Request a Data Subject Access Request (export or delete).
    payload: { action: 'export'|'delete', password?: '<password for verification>' }
    """
    try:
        user = _require_auth(request)
        action = (payload.get("action") or "").lower()
        if action not in ("export", "delete"):
            raise HTTPException(status_code=400, detail="Invalid action")
        dsar_dir = Path("data") / "dsar"
        dsar_dir.mkdir(parents=True, exist_ok=True)
        dsar_id = f"dsar_{uuid4().hex[:8]}"
        record = {"id": dsar_id, "user_id": user.get("id"), "action": action, "requested_at": datetime.now(timezone.utc).isoformat().replace('+00:00','Z'), "status": "requested"}
        # verification: for delete requests, allow password or email verification token
        if action == "delete":
            pwd = payload.get("password")
            if pwd and _verify_password(pwd, user.get("pw_salt"), user.get("pw_hash")):
                record["status"] = "verified"
                record["verification_method"] = "password"
            else:
                # send verification email with short-lived token
                try:
                    token = _make_verification_token(user.get("id"), user.get("email"), expires_seconds=60*30)
                    # decode to extract jti
                    try:
                        dec = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGO])
                        record["verify_jti"] = dec.get("jti")
                        record["verify_expires"] = dec.get("exp")
                    except Exception:
                        record["verify_jti"] = None
                    link = os.environ.get("APP_URL", "http://localhost:3000") + f"/dsar/verify?token={token}"
                    _send_email_message(user.get("email"), "Verify your DSAR deletion request", f"Click to verify deletion: {link}\nThis link expires in 30 minutes.")
                    record["status"] = "verification_sent"
                    record["verification_sent_at"] = datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
                except Exception:
                    # fall back to requiring password if email fails
                    pass
        # write request record and audit
        out = dsar_dir / f"{dsar_id}.json"
        try:
            save_sensitive_json(out, record)
        except Exception:
            out.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
        try:
            _append_audit_event(dsar_dir, "dsar_requested", {"dsar_id": dsar_id, "user_id": user.get("id"), "action": action})
        except Exception:
            pass
        # For exports, create an export artifact synchronously for now
        if action == "export":
            try:
                import zipfile
                export_path = OUTPUTS_DIR / f"{dsar_id}.zip"
                staged_export = desktop_vault.stage_managed_output(export_path) if current_account() is not None else export_path
                with zipfile.ZipFile(staged_export, "w") as zf:
                    # include user profile
                    ufile = _users_dir() / f"{user.get('id')}.json"
                    if ufile.exists():
                        zf.write(str(ufile), arcname=ufile.name)
                    # include session files
                    for p in _sessions_dir().glob("session_*.json"):
                        try:
                            s = _read_session_file(p)
                            if s.get("user_id") == user.get("id"):
                                zf.write(str(p), arcname=p.name)
                        except Exception:
                            continue
                    # include uploads metadata list
                    try:
                        up = UPLOAD_DIR
                        for f in up.iterdir():
                            if f.is_file():
                                zf.write(str(f), arcname=f.name)
                    except Exception:
                        pass
                if current_account() is not None:
                    desktop_vault.publish_staged_output(staged_export, export_path)
                    _write_file_owner(export_path, user)
                record["export_path"] = str(export_path)
                record["status"] = "completed"
                out.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
            except Exception as e:
                record["status"] = "failed"
                record["error"] = str(e)
                out.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
        return {"dsar_id": dsar_id, "status": record.get("status")}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _has_verified_deletion_request(user_id: Optional[str]) -> bool:
    if not user_id:
        return False
    dsar_dir = Path("data") / "dsar"
    if not dsar_dir.exists():
        return False
    for path in dsar_dir.glob("dsar_*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if (
            record.get("user_id") == user_id
            and record.get("action") == "delete"
            and record.get("status") == "verified"
        ):
            return True
    return False


async def _verify_supabase_password(email: str, password: str, expected_user_id: str):
    supabase_url = os.environ.get("SUPABASE_URL")
    anon_key = os.environ.get("SUPABASE_ANON_KEY")
    if not supabase_url or not anon_key:
        raise HTTPException(
            status_code=503,
            detail="Supabase password verification is not configured",
        )
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                f"{supabase_url.rstrip('/')}/auth/v1/token?grant_type=password",
                headers={"apikey": anon_key, "Content-Type": "application/json"},
                json={"email": email, "password": password},
            )
    except httpx.HTTPError as error:
        logger.warning("Supabase reauthentication request failed: %s", error)
        raise HTTPException(status_code=503, detail="Unable to verify account password")
    if response.status_code in (400, 401, 403):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    if response.status_code != 200:
        logger.warning("Supabase reauthentication returned status %s", response.status_code)
        raise HTTPException(status_code=503, detail="Unable to verify account password")
    try:
        verified_user_id = response.json().get("user", {}).get("id")
    except (ValueError, AttributeError):
        verified_user_id = None
    if str(verified_user_id or "").lower() != str(expected_user_id).lower():
        raise HTTPException(status_code=401, detail="Invalid credentials")


def _is_supabase_account(user: dict) -> bool:
    return user.get("auth_provider") == "supabase" or _is_uuid(user.get("id"))


def _delete_owned_file(path: Path, root: Path):
    resolved_root = root.resolve()
    resolved_path = path.resolve()
    if resolved_root not in resolved_path.parents:
        raise ValueError(f"Refusing to delete a path outside {resolved_root}")
    if desktop_vault.is_initialized() and path.name.endswith(".fbenc"):
        desktop_vault.delete(desktop_vault.logical_path(path))
    elif desktop_vault.is_initialized():
        desktop_vault.delete(path)
    elif path.is_file() or path.is_symlink():
        path.unlink()


@app.post("/desktop/clear-workspace")
def clear_desktop_workspace(payload: dict, request: Request):
    if not _is_local_desktop_mode() or not os.environ.get("FALCONBROOM_DESKTOP_SECRET"):
        raise HTTPException(status_code=403, detail="Only available in the packaged desktop app")
    if payload.get("confirm_text") != "DELETE LOCAL WORKSPACE":
        raise HTTPException(status_code=400, detail="Confirmation text mismatch")
    roots = tuple(
        root.base if isinstance(root, WorkspaceDirectory) else root
        for root in (UPLOAD_DIR, OUTPUTS_DIR, RECIPES_DIR, HISTORY_DIR, INSPECTIONS_DIR)
    )
    data_dir = Path.cwd().resolve() / "data"
    if data_dir.resolve() != data_dir:
        raise HTTPException(status_code=409, detail="Data directory is redirected; cleanup stopped")
    paths = []
    for root in roots:
        if root.is_symlink() or root.resolve().parent != data_dir:
            raise HTTPException(status_code=409, detail="Workspace contains a symbolic link; cleanup stopped")
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if path.is_symlink():
                raise HTTPException(status_code=409, detail="Workspace contains a symbolic link; cleanup stopped")
            if path.is_file():
                if not path.resolve().is_relative_to(root.resolve()):
                    raise HTTPException(status_code=409, detail="Workspace path is outside its data directory")
                paths.append((path, root))
    try:
        for path, root in paths:
            _delete_owned_file(path, root)
        if desktop_vault.is_initialized():
            desktop_vault.cleanup_abandoned_scratch()
    except (OSError, ValueError):
        logger.exception("Desktop workspace cleanup failed")
        raise HTTPException(status_code=500, detail="Workspace cleanup incomplete; retry or contact support")
    return {"ok": True, "deleted_files": len(paths)}


@app.post("/desktop/protect-inspections")
def protect_desktop_inspections(payload: dict, request: Request):
    if not _is_local_desktop_mode() or not os.environ.get("FALCONBROOM_DESKTOP_SECRET"):
        raise HTTPException(status_code=403, detail="Only available in the packaged desktop app")
    if payload.get("confirm_text") != "PROTECT INSPECTIONS":
        raise HTTPException(status_code=400, detail="Confirmation text mismatch")
    try:
        root = INSPECTIONS_DIR.base if isinstance(INSPECTIONS_DIR, WorkspaceDirectory) else INSPECTIONS_DIR
        migrated = migrate_inspections(root)
    except (OSError, ValueError, RuntimeError) as error:
        logger.exception("Inspection migration failed")
        raise HTTPException(status_code=500, detail="Inspection migration incomplete; check your backup and retry") from error
    return {"ok": True, "migrated": migrated}


@app.post("/desktop/protect-consents")
def protect_desktop_consents(payload: dict, request: Request):
    if not _is_local_desktop_mode() or not desktop_vault.is_desktop_enabled() or not desktop_vault.is_initialized():
        raise HTTPException(status_code=403, detail="Only available with the local desktop vault")
    if payload.get("confirm_text") != "PROTECT CONSENTS":
        raise HTTPException(status_code=400, detail="Confirmation text mismatch")
    root = Path("data") / "consents"
    try:
        if root.is_symlink() or root.resolve().parent != Path("data").resolve():
            raise desktop_vault.DesktopVaultError("Consent storage is redirected")
        count = 0
        if root.exists():
            for path in sorted(root.glob("consent_*.json")):
                if path.is_symlink() or not path.is_file():
                    raise desktop_vault.DesktopVaultError("Consent record is redirected")
                record = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(record, dict) or record.get("id") != path.stem or not isinstance(record.get("consents"), dict):
                    raise ValueError("Invalid consent record")
                if not desktop_vault.encrypted_path(path).exists():
                    desktop_vault.seal_file(path, remove_source=False)
                desktop_vault.migrate_plaintext_file(path)
                count += 1
        return {"ok": True, "migrated": count}
    except (OSError, ValueError, RuntimeError) as error:
        logger.exception("Consent migration failed")
        raise HTTPException(status_code=500, detail="Consent migration incomplete; check your backup and retry") from error


@app.post("/desktop/protect-consent-jobs")
def protect_desktop_consent_jobs(payload: dict, request: Request):
    if not _is_local_desktop_mode() or not desktop_vault.is_desktop_enabled() or not desktop_vault.is_initialized():
        raise HTTPException(status_code=403, detail="Only available with the local desktop vault")
    if payload.get("confirm_text") != "PROTECT CONSENT JOBS":
        raise HTTPException(status_code=400, detail="Confirmation text mismatch")
    try:
        if JOBS_DIR.is_symlink() or JOBS_DIR.resolve().parent != Path("data").resolve():
            raise desktop_vault.DesktopVaultError("Consent job storage is redirected")
        count = 0
        for path in sorted(JOBS_DIR.glob("job_*.json")):
            if path.is_symlink() or not path.is_file() or not re.fullmatch(r"job_[0-9a-f]{8}\.json", path.name):
                raise ValueError("Consent job requires review")
            record = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(record, dict) or record.get("id") != path.stem or record.get("type") not in {"export_consents", "delete_consents"}:
                raise ValueError("Consent job requires review")
            if not desktop_vault.encrypted_path(path).exists():
                desktop_vault.seal_file(path, remove_source=False)
            desktop_vault.migrate_plaintext_file(path)
            count += 1
        return {"ok": True, "migrated": count}
    except (OSError, ValueError, RuntimeError) as error:
        logger.exception("Consent job migration failed")
        raise HTTPException(status_code=500, detail="Consent job migration incomplete; check your backup and retry") from error


@app.post("/desktop/protect-audit")
def protect_desktop_audit(payload: dict, request: Request):
    if not _is_local_desktop_mode() or not desktop_vault.is_desktop_enabled() or not desktop_vault.is_initialized():
        raise HTTPException(status_code=403, detail="Only available with the local desktop vault")
    if payload.get("confirm_text") != "PROTECT AUDIT":
        raise HTTPException(status_code=400, detail="Confirmation text mismatch")
    try:
        root = Path("data")
        files = []
        for directory in root.iterdir():
            if directory.is_symlink():
                raise desktop_vault.DesktopVaultError("Audit directory is redirected")
            if directory.is_dir():
                for name in ("audit.log", "audit.prev"):
                    path = directory / name
                    if path.exists() or path.is_symlink():
                        files.append(path)
        if PRIVACY_DIR.is_symlink():
            raise desktop_vault.DesktopVaultError("Privacy directory is redirected")
        for path in [PRIVACY_DIR / "privacy_records.json", *PRIVACY_DIR.glob("rec_*.json")]:
            if path.exists() or path.is_symlink():
                files.append(path)
        for path in sorted(files):
            if path.is_symlink() or not path.is_file():
                raise desktop_vault.DesktopVaultError("Legacy audit file is redirected")
            if path.suffix == ".json":
                json.loads(path.read_text(encoding="utf-8"))
            if not desktop_vault.encrypted_path(path).exists():
                desktop_vault.seal_file(path, remove_source=False)
            desktop_vault.migrate_plaintext_file(path)
        return {"ok": True, "migrated": len(files)}
    except (OSError, ValueError, RuntimeError) as error:
        logger.exception("Legacy audit migration failed")
        raise HTTPException(status_code=500, detail="Audit migration incomplete; check your backup and retry") from error


def _check_desktop_deletion_ownership():
    def owner_known(record):
        return (
            isinstance(record, dict)
            and isinstance(record.get("owner"), dict)
            and isinstance(record["owner"].get("user_id"), str)
            and bool(record["owner"]["user_id"].strip())
        )

    def checked_files(root, recursive):
        if not root.exists():
            return []
        if root.is_symlink():
            raise RuntimeError("Workspace ownership requires review")
        paths = root.rglob("*")
        result = []
        seen = set()
        for path in paths:
            if path.is_symlink():
                raise RuntimeError("Workspace ownership requires review")
            if not path.is_file():
                continue
            if not recursive and path.parent != root:
                if root == HISTORY_DIR and path.is_relative_to(HISTORY_DIR / "snapshots"):
                    continue
                raise RuntimeError("Workspace ownership requires review")
            logical = desktop_vault.logical_path(path)
            if logical in seen:
                raise RuntimeError("Workspace ownership requires review")
            seen.add(logical)
            result.append(logical)
        return result

    try:
        for root in (UPLOAD_DIR, OUTPUTS_DIR, HISTORY_DIR / "snapshots"):
            paths = checked_files(root, recursive=root != UPLOAD_DIR)
            for path in paths:
                if path.name.endswith(".meta.json"):
                    continue
                metadata = json.loads(desktop_vault.read_text(path.with_name(path.name + ".meta.json")))
                if not owner_known(metadata):
                    raise RuntimeError("Workspace ownership requires review")
            for path in paths:
                if path.name.endswith(".meta.json") and not owner_known(json.loads(desktop_vault.read_text(path))):
                    raise RuntimeError("Workspace ownership requires review")
        for root in (RECIPES_DIR, HISTORY_DIR, INSPECTIONS_DIR):
            for path in checked_files(root, recursive=False):
                if not path.name.endswith(".json"):
                    raise RuntimeError("Workspace ownership requires review")
                record = read_inspection(path) if root == INSPECTIONS_DIR else _read_record(path)
                if not owner_known(record):
                    raise RuntimeError("Workspace ownership requires review")
                if root == HISTORY_DIR and record.get("type") == "join":
                    for field in ("left_path", "right_path"):
                        source = record.get(field)
                        if not isinstance(source, str) or not source:
                            raise RuntimeError("Join source ownership requires review")
                        try:
                            _require_owned_file(source, {"id": record["owner"]["user_id"]})
                        except HTTPException as error:
                            raise RuntimeError("Join source ownership requires review") from error
    except (OSError, ValueError, TypeError, desktop_vault.DesktopVaultError) as error:
        raise RuntimeError("Workspace ownership requires review") from error


def _check_desktop_deletion_auxiliary_ownership(user_id: str):
    def identified(value):
        return isinstance(value, str) and bool(value.strip())

    try:
        sessions = _sessions_dir()
        if sessions.is_symlink() or JOBS_DIR.is_symlink() or PRIVACY_DIR.is_symlink():
            raise RuntimeError("Local account records require review")
        for path in sessions.glob("session_*.json"):
            if path.is_symlink():
                raise RuntimeError("Local account records require review")
            session = _read_session_file(path)
            if not isinstance(session, dict) or not identified(session.get("user_id")):
                raise RuntimeError("Local account records require review")
        for path in _job_files():
            if path.is_symlink():
                raise RuntimeError("Local account records require review")
            job = _read_job(path)
            if not isinstance(job, dict) or job.get("type") not in {"export_consents", "delete_consents"}:
                raise RuntimeError("Local account records require review")
            target, requester = job.get("user_id"), job.get("requester_user_id")
            if not identified(target) or not identified(requester):
                raise RuntimeError("Local account records require review")
            if user_id in (target, requester) and target != requester:
                raise RuntimeError("Shared local account records require review")
        optouts_path = PRIVACY_DIR / "opt_outs.json"
        if optouts_path.is_symlink():
            raise RuntimeError("Local account records require review")
        if optouts_path.exists():
            optouts = json.loads(optouts_path.read_text(encoding="utf-8"))
            if not isinstance(optouts, list) or any(
                not isinstance(item, dict)
                or not (identified(item.get("user_id")) or identified(item.get("email")))
                for item in optouts
            ):
                raise RuntimeError("Local account records require review")
    except (OSError, ValueError, TypeError, desktop_vault.DesktopVaultError) as error:
        raise RuntimeError("Local account records require review") from error


_TEST_DELETION_URL = "https://zthtkoekvxplppxanwiu.supabase.co"
_TEST_DELETION_MARKER = Path("data") / ".test-deletion-pending"
_TEST_DELETION_READY = False


def _require_test_deletion(public_key: Optional[str]):
    if (
        not _TEST_DELETION_READY
        or os.name != "nt"
        or not _is_local_desktop_mode()
        or not os.environ.get("FALCONBROOM_DESKTOP_SECRET")
        or os.environ.get("FALCONBROOM_TEST_ACCOUNT_DELETION") != "1"
        or not desktop_vault.is_initialized()
    ):
        raise HTTPException(status_code=503, detail="Test account deletion is not enabled")
    _validate_test_publishable_key(public_key)


def _validate_test_publishable_key(public_key: Optional[str]) -> str:
    if not isinstance(public_key, str) or not public_key or len(public_key) > 2048:
        raise HTTPException(status_code=400, detail="Test project publishable key is required")
    if not public_key.startswith("sb_publishable_"):
        try:
            claims = jwt.decode(public_key, options={"verify_signature": False})
        except jwt.PyJWTError as error:
            raise HTTPException(status_code=400, detail="A publishable key is required") from error
        if claims.get("role") != "anon":
            raise HTTPException(status_code=400, detail="A publishable key is required")
    return public_key


def _desktop_test_ownership_enabled():
    return (
        _is_local_desktop_mode()
        and bool(os.environ.get("FALCONBROOM_DESKTOP_SECRET"))
        and os.environ.get("FALCONBROOM_TEST_ACCOUNT_DELETION") == "1"
        and desktop_vault.is_initialized()
    )


async def _desktop_test_verified_user(request: Request):
    authorization = request.headers.get("authorization", "")
    if not authorization:
        return None
    match = re.fullmatch(r"Bearer ([^\s]+)", authorization, re.IGNORECASE)
    if not match:
        raise HTTPException(status_code=401, detail="Authentication required")
    public_key = _validate_test_publishable_key(request.headers.get("X-FalconBroom-Test-Publishable-Key"))
    identity = await _test_deletion_http("/auth/v1/user", public_key, match.group(1))
    user_id = identity.get("id")
    if not isinstance(user_id, str) or not _is_uuid(user_id):
        raise HTTPException(status_code=401, detail="Invalid test account")
    return {"id": str(UUID(user_id))}


async def _test_deletion_http(path: str, public_key: str, token: Optional[str] = None, body=None):
    headers = {"apikey": public_key}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            if body is None:
                response = await client.get(_TEST_DELETION_URL + path, headers=headers)
            else:
                response = await client.post(_TEST_DELETION_URL + path, headers=headers, json=body)
    except httpx.HTTPError as error:
        logger.warning("Test deletion service request failed: %s", type(error).__name__)
        raise HTTPException(status_code=503, detail="Test deletion service is unavailable") from error
    if response.status_code in (401, 403):
        raise HTTPException(status_code=401, detail="Account authentication or re-verification failed")
    if response.status_code != 200:
        logger.warning("Test deletion service returned HTTP %s", response.status_code)
        raise HTTPException(status_code=503, detail="Test deletion service is unavailable or requires review")
    try:
        result = response.json()
    except ValueError as error:
        raise HTTPException(status_code=503, detail="Invalid test deletion service response") from error
    if not isinstance(result, dict):
        raise HTTPException(status_code=503, detail="Invalid test deletion service response")
    return result


def _test_deletion_record_path(user_id: str):
    try:
        canonical = str(UUID(user_id))
    except (ValueError, TypeError, AttributeError) as error:
        raise HTTPException(status_code=401, detail="Invalid test account") from error
    return Path("data") / "test_account_deletions" / f"{canonical}.json"


def _save_test_deletion_record(path: Path, record: dict):
    if path.parent.is_symlink() or path.parent.resolve().parent != Path("data").resolve():
        raise RuntimeError("Deletion recovery directory is redirected")
    path.parent.mkdir(parents=True, exist_ok=True)
    desktop_vault.write_encrypted_bytes(path, json.dumps(record, ensure_ascii=False).encode("utf-8"))


def _write_test_deletion_marker(user_id: str):
    temp = _TEST_DELETION_MARKER.with_name(f".test-deletion-{uuid4().hex}.tmp")
    try:
        with temp.open("x", encoding="utf-8") as file:
            file.write(user_id)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, _TEST_DELETION_MARKER)
    finally:
        temp.unlink(missing_ok=True)


async def _start_test_desktop_deletion(spec: DeleteAccountRequest, request: Request):
    _require_test_deletion(spec.test_anon_key)
    if spec.test_anon_key is None:
        raise HTTPException(status_code=400, detail="Test project publishable key is required")
    if spec.confirm_text.strip() != "DELETE MY ACCOUNT":
        raise HTTPException(status_code=400, detail="Confirmation text mismatch")
    authorization = request.headers.get("authorization", "")
    match = re.fullmatch(r"Bearer ([^\s]+)", authorization, re.IGNORECASE)
    if not match:
        raise HTTPException(status_code=401, detail="Authentication required")
    token = match.group(1)
    public_key = spec.test_anon_key
    identity = await _test_deletion_http("/auth/v1/user", public_key, token)
    user_id = identity.get("id")
    email = identity.get("email")
    if not isinstance(user_id, str) or not _is_uuid(user_id) or not isinstance(email, str) or not email:
        raise HTTPException(status_code=401, detail="Invalid test account")
    user_id = str(UUID(user_id))
    if not isinstance(spec.test_user_id, str) or not _is_uuid(spec.test_user_id) or str(UUID(spec.test_user_id)) != user_id:
        raise HTTPException(status_code=409, detail="Test account identity changed; sign in again")
    if _TEST_DELETION_MARKER.is_symlink():
        raise HTTPException(status_code=409, detail="Local deletion state requires review")
    if _TEST_DELETION_MARKER.exists() and _TEST_DELETION_MARKER.read_text(encoding="utf-8") != user_id:
        raise HTTPException(status_code=409, detail="Another desktop deletion is pending")
    record_path = _test_deletion_record_path(user_id)
    if desktop_vault.exists(record_path):
        try:
            record = json.loads(desktop_vault.read_text(record_path))
            if record.get("user_id") != user_id or not re.fullmatch(r"[0-9a-f]{64}", record.get("recovery_token", "")):
                raise ValueError("Invalid deletion recovery record")
        except (OSError, ValueError, AttributeError, desktop_vault.DesktopVaultError) as error:
            raise HTTPException(status_code=409, detail="Deletion recovery record requires review") from error
    else:
        record = {"user_id": user_id, "recovery_token": secrets.token_hex(32), "local_status": "pending"}
        _save_test_deletion_record(record_path, record)

    start = await _test_deletion_http("/functions/v1/delete-account", public_key, token, {
        "action": "start", "password": spec.password, "confirm_text": "DELETE MY ACCOUNT",
        "recovery_token": record["recovery_token"],
    })
    status = start.get("status")
    if status in {
        "shared_data_review_required", "storage_review_required",
        "storage_writes_pending", "recovery_review_required",
    }:
        return {"ok": False, "status": status, "local_status": record["local_status"]}
    job_id = start.get("job_id")
    if start.get("user_id") != user_id or not isinstance(job_id, str) or not _is_uuid(job_id):
        raise HTTPException(status_code=503, detail="Invalid test deletion service response")
    if status not in {"awaiting_local", "ready", "processing", "needs_review", "completed"}:
        raise HTTPException(status_code=503, detail="Invalid test deletion service status")
    record["job_id"] = str(UUID(job_id))
    _save_test_deletion_record(record_path, record)
    if status != "awaiting_local":
        if record.get("local_status") != "completed":
            raise HTTPException(status_code=409, detail="Local deletion state requires review")
        return {"ok": True, "status": status, "local_status": "completed", "job_id": record["job_id"], "user_id": user_id}

    if record.get("local_status") == "completed" and not _TEST_DELETION_MARKER.exists():
        raise HTTPException(status_code=409, detail="Local deletion state requires review")
    if record.get("local_status") != "completed":
        try:
            _check_desktop_deletion_ownership()
            _check_desktop_deletion_auxiliary_ownership(user_id)
        except RuntimeError as error:
            logger.warning("Desktop deletion paused because ownership could not be verified")
            return {"ok": False, "status": "local_review_required", "local_status": "pending", "job_id": record["job_id"]}
        _write_test_deletion_marker(user_id)
        try:
            _delete_local_user_data(user_id, email)
            (_users_dir() / f"{user_id}.json").unlink(missing_ok=True)
            record["local_status"] = "completed"
            _save_test_deletion_record(record_path, record)
        except (OSError, ValueError, RuntimeError) as error:
            logger.exception("Desktop test account cleanup failed")
            raise HTTPException(status_code=503, detail="Local cleanup incomplete; retry deletion") from error
    ack = await _test_deletion_http("/functions/v1/delete-account", public_key, token, {
        "action": "local_complete", "password": spec.password, "confirm_text": "DELETE MY ACCOUNT",
        "recovery_token": record["recovery_token"], "job_id": record["job_id"],
    })
    if ack.get("status") != "accepted" or ack.get("job_id") != record["job_id"]:
        raise HTTPException(status_code=503, detail="Invalid test deletion acknowledgement")
    return {"ok": True, "status": "ready", "local_status": "completed", "job_id": record["job_id"], "user_id": user_id}


@app.post("/desktop/test-deletions")
async def test_desktop_deletion_status(payload: dict):
    public_key = payload.get("test_anon_key")
    _require_test_deletion(public_key)
    root = Path("data") / "test_account_deletions"
    if root.is_symlink() or _TEST_DELETION_MARKER.is_symlink():
        raise HTTPException(status_code=409, detail="Deletion recovery state requires review")
    records = []
    for path in desktop_vault.logical_files(root):
        if not path.name.endswith(".json"):
            continue
        try:
            record = json.loads(desktop_vault.read_text(path))
            user_id = str(UUID(record["user_id"]))
            token = record["recovery_token"]
            job_id = record.get("job_id")
            if path != _test_deletion_record_path(user_id) or not re.fullmatch(r"[0-9a-f]{64}", token):
                raise ValueError("Invalid deletion recovery record")
            if not job_id:
                records.append({"user_id": user_id, "status": "start_unconfirmed", "local_status": record.get("local_status")})
                continue
            if not isinstance(job_id, str) or not _is_uuid(job_id):
                raise ValueError("Invalid deletion job")
        except (OSError, ValueError, KeyError, TypeError, desktop_vault.DesktopVaultError) as error:
            logger.exception("Unable to read desktop deletion recovery record")
            raise HTTPException(status_code=409, detail="Deletion recovery state requires review") from error
        result = await _test_deletion_http("/functions/v1/delete-account", public_key, body={
            "action": "status", "recovery_token": token, "job_id": job_id,
        })
        status = result.get("status")
        if result.get("job_id") != job_id or status not in {
            "awaiting_local", "ready", "processing", "needs_review", "completed",
        }:
            raise HTTPException(status_code=503, detail="Invalid test deletion status response")
        if status == "completed" and record.get("local_status") == "completed" and _TEST_DELETION_MARKER.exists():
            if _TEST_DELETION_MARKER.read_text(encoding="utf-8") == user_id:
                _TEST_DELETION_MARKER.unlink()
        records.append({"job_id": job_id, "user_id": user_id, "status": status, "local_status": record.get("local_status")})
    return {"deletions": records, "local_pending": _TEST_DELETION_MARKER.exists()}


def _delete_local_user_data(user_id: str, user_email: Optional[str] = None):
    failures = []
    try:
        queued_helpers = _queue_local_helper_cleanup(user_id)
        if queued_helpers:
            logger.info("Queued best-effort cleanup for %s paired helper(s)", queued_helpers)
    except (OSError, ValueError, RuntimeError, desktop_vault.DesktopVaultError):
        logger.exception("Could not queue best-effort cleanup for paired local helpers")

    def remove(path: Path, root: Path):
        try:
            _delete_owned_file(path, root)
            return True
        except (OSError, ValueError) as error:
            failures.append(f"{path.name}: {error.__class__.__name__}")
            return False

    def read_record(path: Path):
        try:
            return read_inspection(path) if path.parent == INSPECTIONS_DIR else json.loads(desktop_vault.read_text(path))
        except (OSError, ValueError, RuntimeError) as error:
            failures.append(f"{path.name}: unreadable ownership metadata ({error.__class__.__name__})")
            return None

    upload_files = desktop_vault.logical_files(UPLOAD_DIR) if desktop_vault.is_initialized() else list(UPLOAD_DIR.iterdir())
    for meta_path in upload_files:
        if not meta_path.name.endswith(".meta.json"):
            continue
        path = meta_path.with_name(meta_path.name[:-len(".meta.json")])
        metadata = read_record(meta_path)
        if isinstance(metadata, dict) and (metadata.get("owner") or {}).get("user_id") == user_id:
            if remove(path, UPLOAD_DIR):
                remove(meta_path, UPLOAD_DIR)

    for session_path in _sessions_dir().glob("session_*.json"):
        try:
            session = _read_session_file(session_path)
        except Exception as error:
            failures.append(f"{session_path.name}: unreadable session ({error.__class__.__name__})")
            continue
        if session.get("user_id") == user_id:
            remove(session_path, _sessions_dir())

    owned_history_outputs = []
    for root in (RECIPES_DIR, HISTORY_DIR, INSPECTIONS_DIR):
        if not root.exists():
            continue
        paths = _record_files(root) if root != INSPECTIONS_DIR else list(root.glob("*.json"))
        for path in paths:
            record = read_record(path)
            if not isinstance(record, dict):
                continue
            if (record.get("owner") or {}).get("user_id") != user_id:
                continue
            if root == HISTORY_DIR:
                record_outputs = []
                output_path = record.get("output_path")
                if isinstance(output_path, str) and output_path.strip():
                    record_outputs.append(Path(output_path))
                for output in record.get("outputs") or []:
                    candidate = output.get("path") if isinstance(output, dict) else output
                    if isinstance(candidate, str) and candidate.strip():
                        record_outputs.append(Path(candidate))
                try:
                    for output in record_outputs:
                        if desktop_vault.exists(output):
                            _require_owned_file(str(output), {"id": user_id}, (OUTPUTS_DIR,))
                except HTTPException:
                    failures.append(f"{path.name}: cannot verify output ownership")
                    continue
                owned_history_outputs.extend(record_outputs)
            remove(path, root)

    for output_path in owned_history_outputs:
        remove(output_path, OUTPUTS_DIR)

    for root in (OUTPUTS_DIR, HISTORY_DIR / "snapshots"):
        if not root.exists():
            continue
        metadata_paths = root.rglob("*.meta.json*") if desktop_vault.is_initialized() else root.rglob("*.meta.json")
        for stored_path in metadata_paths:
            metadata_path = desktop_vault.logical_path(stored_path) if desktop_vault.is_initialized() else stored_path
            if not metadata_path.name.endswith(".meta.json"):
                continue
            metadata = read_record(metadata_path)
            owner = metadata.get("owner") if isinstance(metadata, dict) else None
            if not isinstance(owner, dict) or str(owner.get("user_id") or "") != str(user_id):
                continue
            artifact = metadata_path.with_name(metadata_path.name[:-len(".meta.json")])
            if remove(artifact, root):
                remove(metadata_path, root)

    consent_dir = Path("data") / "consents"
    for path in _consent_record_files(consent_dir):
        if not path.match("consent_*.json"):
            continue
        record = read_record(path)
        if isinstance(record, dict) and record.get("user_id") == user_id:
            remove(path, consent_dir)

    for path in _job_files():
        try:
            record = _read_job(path)
        except (OSError, ValueError, RuntimeError) as error:
            failures.append(f"{path.name}: unreadable job ({error.__class__.__name__})")
            continue
        if not isinstance(record, dict) or record.get("type") not in {
            "export_consents",
            "delete_consents",
        }:
            continue
        if user_id not in {record.get("user_id"), record.get("requester_user_id")}:
            continue
        export_path = (record.get("result") or {}).get("export_path")
        if isinstance(export_path, str) and export_path:
            if desktop_vault.is_initialized() and (
                desktop_vault.exists(Path(export_path)) or Path(export_path).is_symlink()
                or desktop_vault.encrypted_path(Path(export_path)).is_symlink()
            ):
                try:
                    if Path(export_path).resolve().parent != (consent_dir / "exports").resolve():
                        raise ValueError("Invalid consent export path")
                    _read_consent_record(Path(export_path))
                except (OSError, ValueError, RuntimeError) as error:
                    failures.append(f"{Path(export_path).name}: unreadable consent export ({error.__class__.__name__})")
                    continue
            if not remove(Path(export_path), consent_dir / "exports"):
                continue
        remove(path, JOBS_DIR)

    dsar_dir = Path("data") / "dsar"
    if dsar_dir.exists():
        for path in dsar_dir.glob("dsar_*.json"):
            record = read_record(path)
            if not isinstance(record, dict) or record.get("user_id") != user_id:
                continue
            export_path = record.get("export_path")
            if isinstance(export_path, str) and export_path:
                if not remove(Path(export_path), OUTPUTS_DIR):
                    continue
            remove(path, dsar_dir)

    email_dir = Path("data") / "emails"
    if user_email and email_dir.exists():
        for path in email_dir.glob("email_*.json"):
            record = read_record(path)
            if isinstance(record, dict) and str(record.get("to") or "").lower() == user_email.lower():
                remove(path, email_dir)

    try:
        _remove_account_temporary_data(user_id)
    except (OSError, ValueError) as error:
        failures.append(f"account temporary data: {error.__class__.__name__}")

    if user_email:
        optouts = _load_privacy_json("opt_outs.json", []) or []
        filtered_optouts = [
            item
            for item in optouts
            if item.get("user_id") != user_id
            and str(item.get("email") or "").lower() != user_email.lower()
        ]
        if len(filtered_optouts) != len(optouts):
            _save_privacy_json("opt_outs.json", filtered_optouts)

    if failures:
        logger.error("Account data deletion incomplete for %s (%s failures)", user_id, len(failures))
        raise RuntimeError(f"Could not verify or remove {len(failures)} local data item(s)")


def _save_account_deletion_job(job: dict):
    deletion_dir = Path("data") / "account_deletions"
    deletion_dir.mkdir(parents=True, exist_ok=True)
    path = deletion_dir / f"{job['id']}.json"
    temp_path = deletion_dir / f".{job['id']}.{uuid4().hex}.tmp"
    try:
        temp_path.write_text(json.dumps(job, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def _supabase_deletion_config():
    if os.environ.get("FALCONBROOM_ACCOUNT_DELETION_ENABLED") != "1":
        raise HTTPException(status_code=503, detail="Account deletion is not enabled")
    project_url = os.environ.get("SUPABASE_URL", "")
    storage_mode = os.environ.get("FALCONBROOM_ACCOUNT_DELETION_STORAGE_MODE")
    storage_bucket = os.environ.get("FALCONBROOM_ACCOUNT_DELETION_STORAGE_BUCKET")
    storage_configured = storage_mode == "permanently_disabled" or (
        storage_mode == "managed" and storage_bucket == "falconbroom-account-data"
    )
    if (
        not project_url
        or project_url != os.environ.get("FALCONBROOM_ACCOUNT_DELETION_PROJECT_URL")
        or not storage_configured
        or not os.environ.get("SUPABASE_ANON_KEY")
        or not os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        or not 32 <= len(os.environ.get("FALCONBROOM_DELETION_WORKER_SECRET", "")) <= 512
        or not desktop_vault.is_cloud_enabled()
        or not desktop_vault.is_initialized()
        or not desktop_vault.cloud_migration_complete(Path("data"))
    ):
        raise HTTPException(
            status_code=503,
            detail="Account deletion is not safely configured",
        )
    try:
        parsed = httpx.URL(project_url)
    except Exception as error:
        raise HTTPException(status_code=503, detail="Account deletion project is invalid") from error
    if (
        parsed.scheme != "https"
        or not parsed.host
        or parsed.username
        or parsed.password
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise HTTPException(status_code=503, detail="Account deletion project is invalid")
    return {
        "project_url": project_url.rstrip("/"),
        "publishable_key": os.environ["SUPABASE_ANON_KEY"],
    }


def _cloud_deletion_job_path(job_id: str) -> Path:
    if not re.fullmatch(r"cloud_deletion_[0-9a-f]{32}", job_id):
        raise ValueError("Invalid cloud deletion job ID")
    directory = Path("data") / "account_deletions"
    if directory.is_symlink():
        raise RuntimeError("Deletion recovery directory is redirected")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / f"{job_id}.json"
    if path.is_symlink() or desktop_vault.encrypted_path(path).is_symlink():
        raise RuntimeError("Deletion recovery record is redirected")
    return path


def _save_cloud_deletion_job(job: dict):
    if not desktop_vault.is_cloud_enabled() or not desktop_vault.is_initialized():
        raise RuntimeError("Encrypted deletion recovery is unavailable")
    path = _cloud_deletion_job_path(job["id"])
    desktop_vault.write_encrypted_bytes(
        path,
        json.dumps(job, ensure_ascii=False).encode("utf-8"),
    )


def _read_cloud_deletion_job(job_id: str) -> dict:
    path = _cloud_deletion_job_path(job_id)
    encrypted = desktop_vault.encrypted_path(path)
    if path.exists() or not encrypted.is_file():
        raise RuntimeError("Encrypted deletion recovery record is unavailable")
    try:
        job = json.loads(desktop_vault.read_text(path))
    except (OSError, ValueError, RuntimeError) as error:
        raise RuntimeError("Encrypted deletion recovery record is unreadable") from error
    if (
        not isinstance(job, dict)
        or job.get("id") != job_id
        or job.get("status") not in {
            "starting", "awaiting_local", "ready", "processing", "needs_review",
            "local_review_required", "storage_review_required", "storage_writes_pending",
            "shared_data_review_required", "recovery_review_required", "completed",
        }
        or (
            job.get("supabase_job_id") is not None
            and (
                not isinstance(job.get("supabase_job_id"), str)
                or not _is_uuid(job["supabase_job_id"])
            )
        )
    ):
        raise RuntimeError("Encrypted deletion recovery record is invalid")
    if job.get("status") == "completed":
        if (
            job.get("local_status") != "completed"
            or not isinstance(job.get("supabase_job_id"), str)
            or not _is_uuid(job["supabase_job_id"])
        ):
            raise RuntimeError("Encrypted deletion recovery record is invalid")
        return job
    if (
        not isinstance(job.get("user_id"), str)
        or not _is_uuid(job["user_id"])
        or not isinstance(job.get("recovery_token"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", job["recovery_token"])
        or not isinstance(job.get("recovery_hash"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", job["recovery_hash"])
        or job["recovery_hash"] != hashlib.sha256(job["recovery_token"].encode()).hexdigest()
        or job.get("local_status") not in {"pending", "completed", "needs_review"}
    ):
        raise RuntimeError("Encrypted deletion recovery record is invalid")
    return job


def _restore_cloud_deletion_tombstones() -> int:
    if not desktop_vault.is_cloud_enabled() or not desktop_vault.is_initialized():
        return 0
    directory = Path("data") / "account_deletions"
    if directory.is_symlink():
        raise RuntimeError("Deletion recovery directory is redirected")
    restored = 0
    for encrypted in directory.glob("cloud_deletion_*.json.fbenc"):
        logical = desktop_vault.logical_path(encrypted)
        job_id = logical.stem
        job = _read_cloud_deletion_job(job_id)
        user_id = job.get("user_id")
        if not user_id:
            continue
        state = account_deletion_gate.read_account_state(user_id)
        if state is None:
            status = "completed" if job.get("status") == "completed" else (
                "needs_review" if job.get("local_status") == "needs_review" else "pending"
            )
            account_lock = account_deletion_gate.AccountWriteLock(user_id)
            account_lock.acquire(exclusive=True, timeout=30)
            try:
                state = account_deletion_gate.read_account_state(user_id)
                if state is None:
                    account_deletion_gate.write_account_state(user_id, job_id, status)
                    restored += 1
            finally:
                account_lock.release()
            if state is not None and state["job_id"] != job_id:
                raise RuntimeError("Conflicting account deletion recovery state")
        elif state["job_id"] != job_id:
            raise RuntimeError("Conflicting account deletion recovery state")
    return restored


async def _account_deletion_edge_request(config: dict, body: dict, token: Optional[str] = None):
    headers = {
        "apikey": config["publishable_key"],
        "Content-Type": "application/json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
            response = await client.post(
                f"{config['project_url']}/functions/v1/delete-account",
                headers=headers,
                json=body,
            )
    except httpx.HTTPError as error:
        logger.warning("Account deletion service request failed: %s", type(error).__name__)
        raise HTTPException(status_code=503, detail="Account deletion service is unavailable") from error
    try:
        result = response.json()
    except ValueError as error:
        raise HTTPException(status_code=503, detail="Invalid account deletion service response") from error
    if not isinstance(result, dict):
        raise HTTPException(status_code=503, detail="Invalid account deletion service response")
    return response.status_code, result


async def _account_deletion_worker_request(config: dict, body: dict):
    headers = {
        "apikey": config["publishable_key"],
        "Authorization": f"Bearer {config['publishable_key']}",
        "x-falconbroom-worker-secret": os.environ["FALCONBROOM_DELETION_WORKER_SECRET"],
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
            response = await client.post(
                f"{config['project_url']}/functions/v1/delete-account/worker/local-complete",
                headers=headers,
                json=body,
            )
    except httpx.HTTPError as error:
        logger.warning("Account deletion acknowledgement failed: %s", type(error).__name__)
        raise HTTPException(status_code=503, detail="Account deletion acknowledgement failed") from error
    try:
        result = response.json()
    except ValueError as error:
        raise HTTPException(status_code=503, detail="Invalid account deletion acknowledgement") from error
    if response.status_code != 200 or not isinstance(result, dict) or result.get("status") != "accepted":
        raise HTTPException(status_code=503, detail="Account deletion acknowledgement failed")
    return result


async def _start_supabase_account_deletion(user: dict, request: Request, password: str):
    config = _supabase_deletion_config()
    user_id = str(user.get("id") or "")
    if not _is_uuid(user_id):
        raise HTTPException(status_code=401, detail="Invalid Supabase account ID")
    authorization = request.headers.get("authorization", "")
    match = re.fullmatch(r"Bearer ([^\s]+)", authorization, re.IGNORECASE)
    if not match:
        raise HTTPException(status_code=401, detail="Authentication required")
    token = match.group(1)

    deletion_lock = account_deletion_gate.AccountWriteLock(user_id)
    try:
        deletion_lock.acquire(exclusive=True, timeout=10)
    except TimeoutError as error:
        raise HTTPException(status_code=423, detail="Account has active requests; retry deletion") from error
    try:
        state = account_deletion_gate.read_account_state(user_id)
        if state is None:
            job_id = f"cloud_deletion_{uuid4().hex}"
            recovery_token = secrets.token_hex(32)
            job = {
                "id": job_id,
                "user_id": user_id,
                "email": user.get("email"),
                "recovery_token": recovery_token,
                "recovery_hash": hashlib.sha256(recovery_token.encode("ascii")).hexdigest(),
                "status": "starting",
                "local_status": "pending",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            try:
                _save_cloud_deletion_job(job)
                account_deletion_gate.write_account_state(user_id, job_id)
            except Exception as error:
                raise HTTPException(
                    status_code=503,
                    detail="Could not persist account deletion recovery state",
                ) from error
        else:
            job_id = state["job_id"]
            try:
                job = _read_cloud_deletion_job(job_id)
            except (OSError, ValueError, RuntimeError) as error:
                logger.exception("Account deletion recovery state requires review")
                raise HTTPException(status_code=409, detail="Account deletion recovery state requires review") from error
            if job.get("user_id") not in (None, user_id):
                raise HTTPException(status_code=409, detail="Account deletion recovery state requires review")

        if state and state["status"] == "completed":
            return {"ok": True, "job_id": job["supabase_job_id"], "status": "completed"}

        start_status, started = await _account_deletion_edge_request(
            config,
            {
                "action": "start",
                "password": password,
                "confirm_text": "DELETE MY ACCOUNT",
                "recovery_token": job["recovery_token"],
            },
            token,
        )
        if start_status == 409 and started.get("status") in {
            "mfa_review_required", "mfa_step_up_required", "mfa_method_not_supported",
        }:
            if state is None:
                account_deletion_gate.clear_pending_account_state(user_id, job_id)
                desktop_vault.delete(_cloud_deletion_job_path(job_id))
            raise HTTPException(
                status_code=409,
                detail=(
                    "A recent TOTP or WebAuthn verification is required; no new deletion was started"
                    if started.get("status") == "mfa_step_up_required"
                    else "This MFA method is not supported for automated deletion; contact support"
                ),
            )
        if start_status != 200:
            raise HTTPException(status_code=503, detail="Account deletion service is unavailable")

        remote_status = started.get("status")
        supabase_job_id = started.get("job_id")
        if remote_status == "billing_review_required" and not supabase_job_id:
            if job.get("supabase_job_id") is not None:
                raise HTTPException(status_code=409, detail="Account deletion recovery state requires review")
            desktop_vault.delete(_cloud_deletion_job_path(job_id))
            account_deletion_gate.clear_unstarted_account_state(user_id, job_id)
            return {"ok": False, "job_id": None, "status": "billing_review_required"}
        if remote_status in {
            "storage_review_required",
            "storage_writes_pending",
            "shared_data_review_required",
            "recovery_review_required",
        } and not supabase_job_id:
            job["status"] = remote_status
            job["local_status"] = "needs_review"
            _save_cloud_deletion_job(job)
            account_deletion_gate.write_account_state(user_id, job_id, "needs_review")
            return {"ok": False, "job_id": job_id, "status": remote_status}
        if (
            started.get("user_id") != user_id
            or not isinstance(supabase_job_id, str)
            or not _is_uuid(supabase_job_id)
            or remote_status not in {"awaiting_local", "ready", "processing", "needs_review", "completed"}
        ):
            raise HTTPException(status_code=503, detail="Invalid account deletion service response")
        if job.get("supabase_job_id") not in (None, supabase_job_id):
            raise HTTPException(status_code=409, detail="Account deletion recovery state requires review")
        job["supabase_job_id"] = str(UUID(supabase_job_id))
        job["status"] = remote_status
        _save_cloud_deletion_job(job)

        if remote_status == "awaiting_local":
            if job["local_status"] != "completed":
                try:
                    _check_desktop_deletion_ownership()
                    _check_desktop_deletion_auxiliary_ownership(user_id)
                    _delete_local_user_data(user_id, job.get("email"))
                    (_users_dir() / f"{user_id}.json").unlink(missing_ok=True)
                except (OSError, ValueError, RuntimeError) as error:
                    logger.exception("Local account deletion paused for review")
                    job["status"] = "local_review_required"
                    job["local_status"] = "needs_review"
                    _save_cloud_deletion_job(job)
                    account_deletion_gate.write_account_state(user_id, job_id, "needs_review")
                    return {"ok": False, "job_id": job_id, "status": "local_review_required"}
                job["local_status"] = "completed"
                _save_cloud_deletion_job(job)

            acknowledgement = await _account_deletion_worker_request(
                config,
                {
                    "user_id": user_id,
                    "job_id": job["supabase_job_id"],
                    "recovery_hash": job["recovery_hash"],
                },
            )
            job["status"] = "ready"
            _save_cloud_deletion_job(job)
            return {
                "ok": True,
                "job_id": job["supabase_job_id"],
                "status": "ready",
                "local_status": "completed",
            }

        if remote_status == "completed":
            if job["local_status"] != "completed":
                raise HTTPException(status_code=409, detail="Account deletion recovery state requires review")
            job.update(status="completed", completed_at=datetime.now(timezone.utc).isoformat())
            job.pop("recovery_token", None)
            job.pop("recovery_hash", None)
            job.pop("user_id", None)
            job.pop("email", None)
            _save_cloud_deletion_job(job)
            account_deletion_gate.write_account_state(user_id, job_id, "completed")
        return {
            "ok": remote_status != "needs_review",
            "job_id": supabase_job_id,
            "status": remote_status,
            "local_status": job["local_status"],
        }
    finally:
        deletion_lock.release()


async def _process_account_deletion_job(job: dict):
    user_id = job["user_id"]
    user_file = _users_dir() / f"{user_id}.json"
    try:
        user = json.loads(user_file.read_text(encoding="utf-8")) if user_file.exists() else {
            "id": user_id,
            "email": job.get("email"),
            "auth_provider": job.get("auth_provider"),
        }
        if _is_supabase_account(user):
            raise RuntimeError(
                "Supabase account deletion is disabled until its hosted write-fencing "
                "and recovery flow has been verified"
            )
        if user_file.is_file() and user.get("account_deletion_status") != "pending":
            user["account_deletion_status"] = "pending"
            user_file.write_text(json.dumps(user, indent=2, ensure_ascii=False), encoding="utf-8")

        if job["steps"]["local_data"] != "completed":
            _delete_local_user_data(user_id, user.get("email"))
            job["steps"]["local_data"] = "completed"
            _save_account_deletion_job(job)

        if _is_supabase_account(user):
            if job["steps"]["supabase_data"] != "completed":
                response = await _call_supabase_service_role(
                    "/rest/v1/rpc/falconbroom_delete_user_data",
                    method="POST",
                    json_body={"p_user_id": user_id},
                )
                if getattr(response, "status_code", None) != 200:
                    raise RuntimeError("Supabase user-data deletion failed")
                result = response.json()
                storage_objects = result.get("storage_objects") if isinstance(result, dict) else None
                if not isinstance(storage_objects, list):
                    raise RuntimeError("Supabase user-data deletion returned an invalid result")
                job["storage_objects"] = storage_objects
                job["steps"]["supabase_data"] = "completed"
                _save_account_deletion_job(job)

            if job["steps"]["supabase_storage"] != "completed":
                objects = job.get("storage_objects") or []
                by_bucket = {}
                for item in objects:
                    if not isinstance(item, dict):
                        raise RuntimeError("Supabase storage deletion returned an invalid object")
                    bucket = item.get("bucket_id")
                    name = item.get("name")
                    if not isinstance(bucket, str) or not bucket or not isinstance(name, str) or not name:
                        raise RuntimeError("Supabase storage deletion returned an invalid object")
                    by_bucket.setdefault(bucket, []).append(name)
                for bucket, names in by_bucket.items():
                    response = await _call_supabase_service_role(
                        f"/storage/v1/object/{quote(bucket, safe='')}",
                        method="DELETE",
                        json_body={"prefixes": names},
                    )
                    if getattr(response, "status_code", None) not in (200, 204):
                        raise RuntimeError("Supabase Storage deletion failed")
                job["steps"]["supabase_storage"] = "completed"
                _save_account_deletion_job(job)

            if job["steps"]["supabase_auth"] != "completed":
                response = await _call_supabase_service_role(
                    f"/auth/v1/admin/users/{user_id}",
                    method="DELETE",
                )
                if getattr(response, "status_code", None) not in (200, 204, 404):
                    raise RuntimeError("Supabase Auth account deletion failed")
                job["steps"]["supabase_auth"] = "completed"
        else:
            job["steps"]["supabase_data"] = "skipped"
            job["steps"]["supabase_storage"] = "skipped"
            job["steps"]["supabase_auth"] = "skipped"

        for session_path in _sessions_dir().glob("session_*.json"):
            try:
                session = _read_session_file(session_path)
            except Exception:
                continue
            if session.get("user_id") == user_id:
                session_path.unlink(missing_ok=True)
        user_file.unlink(missing_ok=True)
        job.update(status="completed", completed_at=datetime.now(timezone.utc).isoformat())
        job.pop("storage_objects", None)
        job.pop("user_id", None)
        job.pop("email", None)
        job.pop("auth_provider", None)
        _save_account_deletion_job(job)
        _consent_audit("account_deletion_completed", {"job_id": job["id"]})
        return {"ok": True, "job_id": job["id"], "status": "completed"}
    except Exception as error:
        job.update(
            status="needs_attention",
            updated_at=datetime.now(timezone.utc).isoformat(),
            last_error=error.__class__.__name__,
        )
        _save_account_deletion_job(job)
        logger.exception("Account deletion job %s needs attention", job["id"])
        return {
            "ok": False,
            "job_id": job["id"],
            "status": "needs_attention",
            "message": "Deletion is incomplete and requires a retry by an administrator.",
        }


async def _start_account_deletion(user: dict):
    if _is_supabase_account(user) and os.environ.get("FALCONBROOM_DESKTOP_SECRET"):
        raise HTTPException(status_code=503, detail="Supabase account deletion is not yet available in the desktop app; contact support")
    if _is_supabase_account(user):
        raise HTTPException(
            status_code=503,
            detail=(
                "Supabase account deletion is temporarily unavailable until the "
                "hosted write-fencing and recovery flow has been verified."
            ),
        )
    user_id = str(user.get("id") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", user_id):
        raise HTTPException(status_code=401, detail="Authenticated user required")
    if _is_supabase_account(user) and not _is_uuid(user_id):
        raise HTTPException(status_code=401, detail="Invalid Supabase account ID")
    job = {
        "id": f"deletion_{uuid4().hex}",
        "user_id": user_id,
        "email": user.get("email"),
        "auth_provider": "supabase" if _is_supabase_account(user) else "local",
        "status": "in_progress",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "steps": {
            "local_data": "pending",
            "supabase_data": "pending",
            "supabase_storage": "pending",
            "supabase_auth": "pending",
        },
    }
    _save_account_deletion_job(job)
    return await _process_account_deletion_job(job)


@app.post("/dsar/delete")
async def dsar_delete(request: Request, payload: dict):
    """Perform deletion of user data after DSAR verification. Requires password in payload."""
    try:
        user = _require_auth(request)
        pwd = payload.get("password")
        verified = _has_verified_deletion_request(user.get("id"))
        if not verified and pwd:
            if _is_supabase_account(user):
                await _verify_supabase_password(
                    user.get("email") or "",
                    pwd,
                    str(user.get("id") or ""),
                )
                verified = True
            elif user.get("pw_salt") and user.get("pw_hash"):
                verified = _verify_password(pwd, user["pw_salt"], user["pw_hash"])
        if not verified:
            raise HTTPException(status_code=401, detail="Identity verification failed")
        if _is_supabase_account(user):
            if not isinstance(pwd, str) or not pwd:
                raise HTTPException(
                    status_code=401,
                    detail="Password reauthentication is required for account deletion",
                )
            if os.environ.get("FALCONBROOM_ACCOUNT_DELETION_ENABLED") == "1":
                return await _start_supabase_account_deletion(user, request, pwd)
        return await _start_account_deletion(user)
    except HTTPException:
        raise
    except Exception as error:
        logger.exception("DSAR deletion request failed")
        raise HTTPException(status_code=503, detail="Account deletion service is unavailable") from error


@app.post("/dsar/verify")
def dsar_verify(payload: dict):
    """Verify an emailed DSAR token. payload: { token: '<jwt token>' }"""
    try:
        token = payload.get("token")
        if not token:
            raise HTTPException(status_code=400, detail="Missing token")
        try:
            data = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGO])
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid or expired token")
        if data.get("purpose") != "verify_email":
            raise HTTPException(status_code=400, detail="Invalid token purpose")
        uid = data.get("sub")
        jti = data.get("jti")
        dsar_dir = Path("data") / "dsar"
        found = None
        for p in dsar_dir.glob("dsar_*.json*"):
            try:
                r = load_sensitive_json(p) or json.loads(p.read_text(encoding="utf-8"))
                if r.get("user_id") == uid and r.get("action") == "delete" and r.get("status") == "verification_sent":
                    # match jti if present
                    if not r.get("verify_jti") or r.get("verify_jti") == jti:
                        found = (p, r)
                        break
            except Exception:
                continue
        if not found:
            raise HTTPException(status_code=404, detail="Pending DSAR not found")
        p, r = found
        r["status"] = "verified"
        r["verified_at"] = datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
        r["verification_method"] = r.get("verification_method") or "email"
        try:
            save_sensitive_json(p, r)
        except Exception:
            p.write_text(json.dumps(r, indent=2, ensure_ascii=False), encoding="utf-8")
        # audit
        try:
            _append_audit_event(dsar_dir, "dsar_verified", {"dsar_id": r.get("id"), "user_id": uid})
        except Exception:
            pass
        return {"ok": True, "dsar_id": r.get("id")}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


async def _process_propagation_file(path: Path):
    try:
        dsar_dir = path.parent
        processed_dir = dsar_dir / "processed"
        processed_dir.mkdir(parents=True, exist_ok=True)
        data = json.loads(path.read_text(encoding="utf-8"))
        # attempt third-party deletions (Google Sheets, Drive). On failure, enqueue for retry.
        results = {"processed_at": datetime.now(timezone.utc).isoformat().replace('+00:00','Z'), "actions": []}
        sheets = data.get("google_sheets") or []
        drive_ids = data.get("google_drive") or []
        try:
            # Lazy import of google client libs if available
            creds_json = os.environ.get('GOOGLE_SERVICE_ACCOUNT_JSON')
            google_available = False
            if creds_json:
                try:
                    from google.oauth2.service_account import Credentials
                    from googleapiclient.discovery import build
                    google_available = True
                except Exception:
                    google_available = False
            else:
                google_available = False
        except Exception:
            google_available = False

        def _enqueue_propagation_retry(item, reason):
            qdir = Path('data') / 'queue' / 'propagation'
            qdir.mkdir(parents=True, exist_ok=True)
            rec = {'original_file': str(path), 'item': item, 'reason': reason, 'attempts': 0, 'next_run': datetime.now(timezone.utc).isoformat().replace('+00:00','Z')}
            qfile = qdir / f"prop_retry_{uuid4().hex}.json"
            try:
                save_sensitive_json(qfile, rec)
            except Exception:
                qfile.write_text(json.dumps(rec, indent=2, ensure_ascii=False), encoding='utf-8')

        if sheets:
            for sid in sheets:
                if not google_available:
                    results['actions'].append({'service': 'google_sheets', 'id': sid, 'status': 'queued', 'reason': 'google_client_unavailable'})
                    _enqueue_propagation_retry({'service': 'google_sheets', 'id': sid}, 'google_client_unavailable')
                    continue
                try:
                    # example: delete spreadsheet file by id from Drive
                    creds = Credentials.from_service_account_file(creds_json, scopes=["https://www.googleapis.com/auth/drive"])
                    with remote_services.network_access("google_drive"):
                        drive = build('drive', 'v3', credentials=creds)
                        drive.files().delete(fileId=sid).execute()
                    results['actions'].append({'service': 'google_sheets', 'id': sid, 'status': 'deleted'})
                except Exception as e:
                    results['actions'].append({'service': 'google_sheets', 'id': sid, 'status': 'error', 'error': str(e)})
                    _enqueue_propagation_retry({'service': 'google_sheets', 'id': sid}, str(e))

        if drive_ids:
            for did in drive_ids:
                if not google_available:
                    results['actions'].append({'service': 'google_drive', 'id': did, 'status': 'queued', 'reason': 'google_client_unavailable'})
                    _enqueue_propagation_retry({'service': 'google_drive', 'id': did}, 'google_client_unavailable')
                    continue
                try:
                    creds = Credentials.from_service_account_file(creds_json, scopes=["https://www.googleapis.com/auth/drive"])
                    with remote_services.network_access("google_drive"):
                        drive = build('drive', 'v3', credentials=creds)
                        drive.files().delete(fileId=did).execute()
                    results['actions'].append({'service': 'google_drive', 'id': did, 'status': 'deleted'})
                except Exception as e:
                    results['actions'].append({'service': 'google_drive', 'id': did, 'status': 'error', 'error': str(e)})
                    _enqueue_propagation_retry({'service': 'google_drive', 'id': did}, str(e))
        # mark as processed and persist a processed artifact
        out = processed_dir / f"{path.stem}_processed.json"
        out.write_text(json.dumps({"original": str(path), "data": data, "results": results}, indent=2, ensure_ascii=False), encoding="utf-8")
        # remove original propagation request
        try:
            path.unlink()
        except Exception:
            pass
        # audit
        try:
            _append_audit_event(dsar_dir, "propagation_processed", {"file": str(out), "results": results})
        except Exception:
            pass
        return True
    except Exception:
        return False


async def _dsar_propagation_worker():
    import asyncio
    while True:
        try:
            dsar_dir = Path("data") / "dsar"
            if not dsar_dir.exists():
                await asyncio.sleep(5)
                continue
            for p in list(dsar_dir.glob("propagation_*.json")):
                try:
                    await _process_propagation_file(p)
                except Exception:
                    continue
        except Exception:
            pass
        await asyncio.sleep(15)


@app.on_event("startup")
async def _startup_event():
    """Essential non-blocking startup: perform quick writable checks then schedule background workers.
    Fail-fast on essential errors so the process won't accept traffic unsafely.
    """
    import asyncio
    logger = logging.getLogger('fbroom.startup')
    logger.info('Startup: running lightweight checks')

    def _check_dirs():
        for d in (UPLOAD_DIR, RECIPES_DIR, HISTORY_DIR, OUTPUTS_DIR, INSPECTIONS_DIR, JOBS_DIR, PRIVACY_DIR):
            d.mkdir(parents=True, exist_ok=True)
            # quick write test
            try:
                tf = d / '.startup_write_test'
                tf.write_text('', encoding='utf-8')
                tf.unlink()
            except Exception as e:
                raise

    try:
        await asyncio.to_thread(_check_dirs)
        # validate secrets and config (may raise in production)
        await asyncio.to_thread(_validate_essential_config)
        if os.environ.get("ENV", "").strip().lower() == "production" and not _is_local_desktop_mode():
            await asyncio.to_thread(desktop_vault.initialize_cloud, Path("data"))

        def _finish_startup_migrations():
            with _automatic_tick_guard(blocking=True):
                if desktop_vault.is_cloud_enabled():
                    migrated = desktop_vault.migrate_plaintext_files(
                        (
                            Path(UPLOAD_DIR),
                            Path(OUTPUTS_DIR),
                            Path(RECIPES_DIR),
                            Path(HISTORY_DIR),
                            Path(INSPECTIONS_DIR),
                            Path("data") / "account_workflows",
                        ),
                    )
                    if migrated:
                        logger.info("Encrypted %s existing cloud data files", migrated)
                _ensure_audit_initialized()
                _ensure_consents()
                _perform_data_migrations()
                if desktop_vault.is_cloud_enabled():
                    desktop_vault.mark_cloud_migration_complete()
                    restored = _restore_cloud_deletion_tombstones()
                    if restored:
                        logger.info("Restored %s pending account deletion tombstones", restored)

        await asyncio.to_thread(_finish_startup_migrations)
    except Exception as e:
        logger.exception('Essential startup checks failed')
        # Fail-fast: re-raise to stop server from being marked ready
        raise

    # schedule background workers (their blocking IO is offloaded inside the worker implementations)
    try:
        asyncio.create_task(_dsar_propagation_worker())
        asyncio.create_task(_audit_export_worker())
        asyncio.create_task(_retry_queue_worker())
    except Exception:
        logger.exception('Failed to schedule background workers')

    app.state.ready = True
    logger.info('Startup complete; app is ready')


def _collect_audit_logs():
    """Collect all audit.log JSON-lines from data subdirectories into a list of records."""
    if _is_local_desktop_mode() and desktop_vault.is_desktop_enabled():
        _require_desktop_consent_storage()
        out = [
            {"source": entry["source"], "record": entry, "integrity": "verified-desktop-chain"}
            for entry in desktop_audit.read_all()
        ]
        root = Path("data")
        if root.exists():
            for sub in root.iterdir():
                if sub.is_symlink():
                    raise desktop_vault.DesktopVaultError("Audit directory is redirected")
                if not sub.is_dir():
                    continue
                audit_file = sub / "audit.log"
                encrypted = desktop_vault.encrypted_path(audit_file)
                if audit_file.is_symlink() or encrypted.is_symlink() or (audit_file.exists() and encrypted.exists()):
                    raise desktop_vault.DesktopVaultError("Legacy audit copies require review")
                if desktop_vault.exists(audit_file):
                    for line in desktop_vault.read_text(audit_file).splitlines():
                        try:
                            record = json.loads(line)
                            out.append({"source": str(audit_file), "record": record, "integrity": "legacy-unverified"})
                        except ValueError:
                            out.append({"source": str(audit_file), "raw": line, "integrity": "legacy-unverified"})
        return out
    out = []
    try:
        data_root = Path("data")
        if not data_root.exists():
            return out
        for sub in data_root.iterdir():
            try:
                audit_file = sub / "audit.log"
                if audit_file.exists():
                    for line in audit_file.read_text(encoding='utf-8').splitlines():
                        try:
                            j = json.loads(line)
                            out.append({"source": str(audit_file), "record": j})
                        except Exception:
                            # try to treat legacy plain entries
                            try:
                                out.append({"source": str(audit_file), "record": json.loads(line)})
                            except Exception:
                                out.append({"source": str(audit_file), "raw": line})
            except Exception:
                continue
    except Exception:
        pass
    return out


def _sign_payload(payload_bytes: bytes) -> str:
    key = os.environ.get("AUDIT_HMAC_KEY")
    if not key:
        return ""
    try:
        import hmac, hashlib
        mac = hmac.new(key.encode('utf-8'), payload_bytes, hashlib.sha256).hexdigest()
        return mac
    except Exception:
        return ""


def _sync_urlopen_post(url: str, data: bytes, headers: dict = None, timeout: int = 30):
    """Synchronous helper to POST bytes to a URL and return status code.
    Intended to be called via `asyncio.to_thread` from async workers so blocking IO
    does not block the event loop.
    """
    from urllib.request import Request as URLRequest, urlopen
    req = URLRequest(url, data=data, method='POST')
    if headers:
        for k, v in (headers.items() if isinstance(headers, dict) else []):
            req.add_header(k, v)
    with remote_services.network_access("audit_export"):
        with urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, 'status', None)
            if status is None:
                try:
                    status = resp.getcode()
                except Exception:
                    status = 200
            return status


def _validate_essential_config():
    """Validate that essential secrets and configuration are present.
    In `production` mode this will raise on missing or invalid secrets.
    Returns True on success.
    """
    env = os.environ.get('ENV')
    prod = env == 'production'
    logger = logging.getLogger('fbroom.startup.validate')

    # DATA_ENC_KEY required in production if any encrypted files will be used
    enc_key = os.environ.get('DATA_ENC_KEY') or os.environ.get('DATA_ENC_KEY_FILE')
    if prod and not enc_key:
        raise Exception('Missing DATA_ENC_KEY or DATA_ENC_KEY_FILE in production')
    # if provided, ensure fernet can be constructed
    if enc_key:
        f = _get_fernet()
        if not f:
            raise Exception('DATA_ENC_KEY provided but failed to initialize Fernet')

    # AUDIT_HMAC_KEY is required in production for tamper-evident audits
    if prod and not os.environ.get('AUDIT_HMAC_KEY'):
        raise Exception('Missing AUDIT_HMAC_KEY in production')

    # JWT secret should be explicitly set in production
    if prod and not os.environ.get('JWT_SECRET'):
        raise Exception('Missing JWT_SECRET in production')

    # Key rotation hint: if old key file present, log informational note
    old_key = os.environ.get('DATA_ENC_KEY_FILE_OLD')
    if old_key:
        logger.info('Detected legacy/rotation key file: DATA_ENC_KEY_FILE_OLD present')

    return True


def _ensure_audit_initialized():
    """Ensure audit directory exists and append a startup audit record.
    Returns True on success.
    """
    try:
        ad = Path('data') / 'audit'
        ad.mkdir(parents=True, exist_ok=True)
        # append a small startup event; _append_audit_event handles HMAC fallback
        try:
            _append_audit_event(ad, 'startup', {'ts': datetime.now(timezone.utc).isoformat().replace('+00:00','Z'), 'env': os.environ.get('ENV')})
        except Exception:
            # if appending fails, make this visible
            raise
        return True
    except Exception as e:
        raise


def _ensure_consents():
    """Validate consent receipt storage without requiring prior user receipts."""
    _consent_record_files(Path('data') / 'consents')
    return True


def _perform_data_migrations():
    """Perform or validate lightweight data migrations.
    Creates a marker file `data/.migrated_v1` after checks. If heavy migrations are required,
    this function should raise so ops can run separate maintenance.
    """
    try:
        marker = Path('data') / '.migrated_v1'
        if marker.exists():
            return True
        # Ensure queue and dsar directories exist
        for d in ('queue', 'dsar', 'audit'):
            p = Path('data') / d
            p.mkdir(parents=True, exist_ok=True)
        # write marker to indicate migrations validated
        try:
            marker.write_text(datetime.now(timezone.utc).isoformat().replace('+00:00','Z'), encoding='utf-8')
        except Exception:
            pass
        return True
    except Exception:
        raise


def _export_audit_once():
    """Collect audits, sign, POST to AUDIT_EXPORT_URL and optionally write to AUDIT_EXPORT_DIR.
    Returns dict with result metadata.
    """
    try:
        audits = _collect_audit_logs()
        payload = {"host": os.environ.get("HOSTNAME") or os.uname().nodename if hasattr(os, 'uname') else os.environ.get("HOSTNAME") or "local", "ts": datetime.now(timezone.utc).isoformat().replace('+00:00','Z'), "count": len(audits), "audits": audits}
        b = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        sig = _sign_payload(b)
        export_url = os.environ.get("AUDIT_EXPORT_URL")
        export_dir = os.environ.get("AUDIT_EXPORT_DIR")
        result = {"posted": False, "written": False, "url": export_url, "dir": export_dir}
        # write to local export dir if configured
        if export_dir:
            try:
                ed = Path(export_dir)
                ed.mkdir(parents=True, exist_ok=True)
                fname = ed / f"audit_export_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json"
                try:
                    saved = save_sensitive_bytes(fname, b)
                    result["written_path"] = str(saved)
                except Exception:
                    fname.write_bytes(b)
                    result["written_path"] = str(fname)
                # write signature file next to export
                try:
                    sig = _sign_payload(b)
                    sig_path = Path(str(fname) + '.sig')
                    try:
                        save_sensitive_bytes(sig_path, (sig or '').encode('utf-8'))
                        result['sig_path'] = str(sig_path) + ('.enc' if _get_fernet() else '')
                    except Exception:
                        sig_path.write_text(sig or '', encoding='utf-8')
                        result['sig_path'] = str(sig_path)
                except Exception:
                    pass
                result["written"] = True
            except Exception:
                pass
        # post to external endpoint if configured
        if export_url:
            try:
                headers = {'Content-Type': 'application/json'}
                if sig:
                    headers['X-Audit-Signature'] = sig
                # optional API key header
                exp_key = os.environ.get('AUDIT_EXPORT_KEY')
                if exp_key:
                    headers['X-Audit-Export-Key'] = exp_key
                try:
                    status = _sync_urlopen_post(export_url, b, headers, timeout=30)
                    result['posted'] = (200 <= status < 300)
                    result['status'] = status
                except Exception as e:
                    result['error'] = str(e)
                    # enqueue audit export for retry
            except Exception as e:
                result['error'] = str(e)
                # enqueue audit export for retry
                try:
                    qdir = Path('data') / 'queue' / 'audit_exports'
                    qdir.mkdir(parents=True, exist_ok=True)
                    qfile = qdir / f"audit_export_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid4().hex}.json"
                    qrec = {"payload": json.loads(b.decode('utf-8')), "attempts": 0, "last_error": str(e), "next_run": datetime.now(timezone.utc).isoformat().replace('+00:00','Z')}
                    try:
                        save_sensitive_json(qfile, qrec)
                    except Exception:
                        qfile.write_text(json.dumps(qrec, indent=2, ensure_ascii=False), encoding='utf-8')
                    result['queued'] = str(qfile)
                except Exception:
                    pass
        return result
    except Exception as e:
        return {"error": str(e)}


async def _audit_export_worker():
    import asyncio
    interval = int(os.environ.get('AUDIT_EXPORT_INTERVAL', '300'))
    while True:
        try:
            # Offload blocking export work to a thread so the event loop is not blocked
            result = await asyncio.to_thread(_export_audit_once)
            if result.get("error"):
                logger.error("Audit export failed: %s", result["error"])
        except Exception:
            logger.exception("Audit export worker failed")
        await asyncio.sleep(interval)


async def _retry_queue_worker():
    import asyncio
    while True:
        try:
            qroot = Path('data') / 'queue'
            # process audit export retries
            adir = qroot / 'audit_exports'
            if adir.exists():
                for p in sorted(adir.iterdir()):
                    try:
                        j = load_sensitive_json(p) or json.loads(p.read_text(encoding='utf-8'))
                        # respect next_run
                        nr = j.get('next_run')
                        if nr:
                            try:
                                nr_dt = datetime.fromisoformat(nr.replace('Z', '+00:00'))
                            except Exception:
                                nr_dt = None
                            if nr_dt and nr_dt > datetime.now(timezone.utc):
                                continue
                        # attempt POST again
                        targ = os.environ.get('AUDIT_EXPORT_URL')
                        if not targ:
                            # nothing to do
                            continue
                        b = json.dumps(j.get('payload')).encode('utf-8')
                        sig = _sign_payload(b)
                        headers = {'Content-Type': 'application/json'}
                        if sig:
                            headers['X-Audit-Signature'] = sig
                        exp_key = os.environ.get('AUDIT_EXPORT_KEY')
                        if exp_key:
                            headers['X-Audit-Export-Key'] = exp_key
                        try:
                            status = await asyncio.to_thread(_sync_urlopen_post, targ, b, headers, 30)
                            if 200 <= status < 300:
                                try:
                                    p.unlink()
                                except Exception:
                                    pass
                                continue
                            else:
                                raise Exception(f'status:{status}')
                        except Exception as e:
                            # exponential backoff
                            at = j.get('attempts', 0) + 1
                            delay = min(3600, (2 ** at) * 10)
                            j['attempts'] = at
                            j['last_error'] = str(e)
                            j['next_run'] = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat().replace('+00:00','Z')
                            p.write_text(json.dumps(j, indent=2, ensure_ascii=False), encoding='utf-8')
                            continue
                    except Exception:
                        continue

            # process propagation retries
            pdir = qroot / 'propagation'
            if pdir.exists():
                for p in sorted(pdir.iterdir()):
                    try:
                        j = load_sensitive_json(p) or json.loads(p.read_text(encoding='utf-8'))
                        nr = j.get('next_run')
                        if nr:
                            try:
                                nr_dt = datetime.fromisoformat(nr.replace('Z', '+00:00'))
                            except Exception:
                                nr_dt = None
                            if nr_dt and nr_dt > datetime.now(timezone.utc):
                                continue
                        # attempt to process the item
                        item = j.get('item')
                        # create a temporary propagation file and run process
                        tmpdir = Path('data') / 'dsar' / 'retry_tmp'
                        tmpdir.mkdir(parents=True, exist_ok=True)
                        tmpf = tmpdir / f"prop_{uuid4().hex}.json"
                        tmpf.write_text(json.dumps({'google_sheets': [item.get('id')]} if item.get('service')=='google_sheets' else {'google_drive': [item.get('id')]}, ensure_ascii=False), encoding='utf-8')
                        # call processor
                        await _process_propagation_file(tmpf)
                        # on success, remove queue file and tmp file
                        try:
                            p.unlink()
                        except Exception:
                            pass
                        try:
                            tmpf.unlink()
                        except Exception:
                            pass
                    except Exception:
                        continue
        except Exception:
            pass
        await asyncio.sleep(20)



@app.get("/dsar/propagation")
def dsar_propagation_status(request: Request):
    try:
        # require admin
        user = _require_admin(request)
        try:
            _append_audit_event(Path('data') / 'dsar', 'admin_action', {'action': 'dsar_propagation_status', 'by': user.get('id') if user else None})
        except Exception:
            pass
        dsar_dir = Path("data") / "dsar"
        dsar_dir.mkdir(parents=True, exist_ok=True)
        pending = []
        for p in sorted(dsar_dir.glob("propagation_*.json*")):
            try:
                j = load_sensitive_json(p) or json.loads(p.read_text(encoding="utf-8"))
                pending.append({"file": p.name, "payload": j})
            except Exception:
                pending.append({"file": p.name, "payload": None})
        processed = []
        procdir = dsar_dir / "processed"
        if procdir.exists():
            for p in sorted(procdir.iterdir()):
                try:
                    j = load_sensitive_json(p) or json.loads(p.read_text(encoding="utf-8"))
                    processed.append({"file": p.name, "summary": j.get("results")})
                except Exception:
                    processed.append({"file": p.name, "summary": None})
        return {"pending": pending, "processed": processed}
    except HTTPException:
        # preserve explicit HTTP errors (e.g., permission denied)
        raise
    except Exception as e:
        try:
            log_dir = Path('data') / 'logs'
            log_dir.mkdir(parents=True, exist_ok=True)
            errfile = log_dir / 'dsar_propagation_error.log'
            with errfile.open('a', encoding='utf-8') as fh:
                fh.write(f"[{datetime.now(timezone.utc).isoformat()}] {repr(e)}\n")
                import traceback as _tb
                fh.write(_tb.format_exc())
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=f"Failed to list propagation status: {str(e)}")


@app.post("/audit/export")
def audit_export(request: Request):
    """Trigger an immediate audit export. Requires admin role or valid export key header."""
    try:
        user = None
        try:
            user = _require_admin(request)
        except HTTPException:
            # allow export via AUDIT_EXPORT_KEY header as fallback
            hdr = request.headers.get('X-Audit-Export-Key')
            if not hdr or hdr != os.environ.get('AUDIT_EXPORT_KEY'):
                raise
            user = {'id': 'system'}
        try:
            _append_audit_event(Path('data') / 'audit', 'admin_action', {'action': 'audit_export', 'by': user.get('id') if user else None})
        except Exception:
            pass
        res = _export_audit_once()
        return {"ok": True, "result": res}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/admin/queue")
def admin_queue_list(request: Request, page: Optional[int] = None, page_size: Optional[int] = None, filter: Optional[str] = None, service: Optional[str] = 'all'):
    """List queued retry items. Supports optional server-side pagination and filtering:
    - `page` (1-based) and `page_size` for pagination
    - `filter` substring to match name/path/meta
    - `service` one of `all`, `audit`, `prop` to filter item types
    If pagination params are omitted, returns full lists in `audit_exports` and `propagation` for compatibility.
    """
    try:
        user = _require_admin(request)
        qroot = Path('data') / 'queue'
        audit_list = []
        prop_list = []
        adir = qroot / 'audit_exports'
        if adir.exists():
            for p in sorted(adir.iterdir()):
                try:
                    j = load_sensitive_json(p) or json.loads(p.read_text(encoding='utf-8'))
                except Exception:
                    j = None
                audit_list.append({"name": p.name, "path": str(p), "meta": j, "_type": 'audit'})
        pdir = qroot / 'propagation'
        if pdir.exists():
            for p in sorted(pdir.iterdir()):
                try:
                    j = load_sensitive_json(p) or json.loads(p.read_text(encoding='utf-8'))
                except Exception:
                    j = None
                prop_list.append({"name": p.name, "path": str(p), "meta": j, "_type": 'propagation'})

        # Combined list for filtering/pagination
        combined = audit_list + prop_list
        # apply simple filter if requested
        ftxt = (filter or '').lower().strip()
        if ftxt:
            def match_item(it):
                if ftxt in (it.get('name') or '').lower():
                    return True
                if ftxt in (it.get('path') or '').lower():
                    return True
                try:
                    if ftxt in json.dumps(it.get('meta') or {}).lower():
                        return True
                except Exception:
                    pass
                return False
            combined = [it for it in combined if match_item(it)]

        # apply service filter if requested
        if service and service != 'all':
            if service == 'audit':
                combined = [it for it in combined if it.get('_type') == 'audit']
            elif service == 'prop':
                combined = [it for it in combined if it.get('_type') == 'propagation']

        # if pagination requested, slice and return a paginated response
        if page is not None and page_size is not None:
            try:
                page_i = max(1, int(page))
                psize = max(1, int(page_size))
            except Exception:
                raise HTTPException(status_code=400, detail='Invalid page or page_size')
            total = len(combined)
            pages = max(1, (total + psize - 1) // psize)
            page_i = min(page_i, pages)
            start = (page_i - 1) * psize
            end = start + psize
            slice_items = combined[start:end]
            try:
                _append_audit_event(Path('data') / 'audit', 'admin_action', {'action': 'admin_queue_list', 'by': user.get('id') if user else None, 'page': page_i, 'page_size': psize, 'filter': filter, 'service': service})
            except Exception:
                pass
            return {
                'queue': {
                    'items': slice_items,
                    'total': total,
                    'page': page_i,
                    'pages': pages,
                    'page_size': psize,
                }
            }

        # default behavior: return full lists for compatibility
        try:
            _append_audit_event(Path('data') / 'audit', 'admin_action', {'action': 'admin_queue_list', 'by': user.get('id') if user else None})
        except Exception:
            pass
        return {"audit_exports": audit_list, "propagation": prop_list}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post('/admin/queue/run')
def admin_queue_run(request: Request, payload: dict):
    try:
        user = _require_admin(request)
        path_str = payload.get('path')
        if not path_str:
            raise HTTPException(status_code=400, detail='Missing path')
        # ensure path is under data/queue
        qroot = Path('data') / 'queue'
        target = Path(path_str)
        try:
            target = target if target.is_absolute() else Path(str(target))
            # canonicalize relative to workspace
            resolved = (Path.cwd() / target).resolve()
        except Exception:
            resolved = target
        if str(resolved).find(str((Path.cwd() / qroot).resolve())) != 0:
            raise HTTPException(status_code=400, detail='Invalid path')
        if not resolved.exists():
            raise HTTPException(status_code=404, detail='Queue item not found')
        # read item (supports encrypted queue files)
        try:
            j = load_sensitive_json(resolved) or json.loads(resolved.read_text(encoding='utf-8'))
        except Exception as e:
            raise HTTPException(status_code=400, detail='Invalid queue item')
        # audit
        try:
            _append_audit_event(Path('data') / 'audit', 'admin_action', {'action': 'admin_queue_run', 'file': str(resolved), 'by': user.get('id') if user else None})
        except Exception:
            pass
        # dispatch based on content
        if j.get('payload') is not None:
            # audit export retry
            targ = os.environ.get('AUDIT_EXPORT_URL')
            if not targ:
                raise HTTPException(status_code=400, detail='No AUDIT_EXPORT_URL configured')
            b = json.dumps(j.get('payload')).encode('utf-8')
            sig = _sign_payload(b)
            headers = {'Content-Type': 'application/json'}
            if sig:
                headers['X-Audit-Signature'] = sig
            exp_key = os.environ.get('AUDIT_EXPORT_KEY')
            if exp_key:
                headers['X-Audit-Export-Key'] = exp_key
            try:
                status = _sync_urlopen_post(targ, b, headers, timeout=30)
                ok = (200 <= status < 300)
            except Exception as e:
                raise HTTPException(status_code=500, detail=f'Post failed: {e}')
            if ok:
                try:
                    resolved.unlink()
                except Exception:
                    pass
                return {'ok': True, 'status': 'posted'}
            raise HTTPException(status_code=500, detail='Failed to post')
        elif j.get('item') is not None:
            # propagation retry
            item = j.get('item')
            tmpdir = Path('data') / 'dsar' / 'retry_tmp'
            tmpdir.mkdir(parents=True, exist_ok=True)
            tmpf = tmpdir / f"prop_admin_{uuid4().hex}.json"
            try:
                if item.get('service') == 'google_sheets':
                    tmpf.write_text(json.dumps({'google_sheets': [item.get('id')]}, ensure_ascii=False), encoding='utf-8')
                else:
                    tmpf.write_text(json.dumps({'google_drive': [item.get('id')]}, ensure_ascii=False), encoding='utf-8')
                import asyncio
                ok = asyncio.run(_process_propagation_file(tmpf))
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))
            try:
                if ok:
                    resolved.unlink()
                    try:
                        tmpf.unlink()
                    except Exception:
                        pass
                    return {'ok': True, 'status': 'processed'}
            except Exception:
                pass
            raise HTTPException(status_code=500, detail='Processing failed')
        else:
            raise HTTPException(status_code=400, detail='Unknown queue item')
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.delete('/admin/queue')
def admin_queue_delete(request: Request, payload: dict):
    try:
        user = _require_admin(request)
        path_str = payload.get('path')
        if not path_str:
            raise HTTPException(status_code=400, detail='Missing path')
        target = Path(path_str)
        try:
            resolved = (Path.cwd() / target).resolve()
        except Exception:
            resolved = target
        qroot = Path('data') / 'queue'
        if str(resolved).find(str((Path.cwd() / qroot).resolve())) != 0:
            raise HTTPException(status_code=400, detail='Invalid path')
        if resolved.exists():
            try:
                resolved.unlink()
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))
        try:
            _append_audit_event(Path('data') / 'audit', 'admin_action', {'action': 'admin_queue_delete', 'file': str(resolved), 'by': user.get('id') if user else None})
        except Exception:
            pass
        return {'ok': True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/team/invite")
def team_invite(payload: dict, request: Request):
    try:
        _require_team_features()
        user = _require_auth(request)
        email = (payload.get("email") or "").strip()
        role = payload.get("role") or "member"
        if not email:
            raise HTTPException(status_code=400, detail="Missing invite email")
        if role not in TEAM_ROLES:
            raise HTTPException(status_code=400, detail="Invalid role")
        inviter = user
        team_name = inviter.get("team_name") or payload.get("team_name") or inviter.get("username") + "'s team"
        token = _make_invite_token(inviter.get("id"), email, team_name, role=role)
        # persist invite record
        invdir = Path("data") / "invites"
        invdir.mkdir(parents=True, exist_ok=True)
        invfile = invdir / f"invite_{uuid4().hex}.json"
        invfile.write_text(json.dumps({"inviter": inviter.get("id"), "email": email, "role": role, "team": team_name, "token": token, "created_at": datetime.now(timezone.utc).isoformat().replace('+00:00','Z')}, indent=2), encoding="utf-8")
        # the owner's record must carry the team name so the team can be resolved on accept
        if not inviter.get("team_name"):
            try:
                inviter["team_name"] = team_name
                inviter["team_owner"] = True
                (_users_dir() / f"{inviter.get('id')}.json").write_text(json.dumps(inviter, indent=2, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
        email_sent = False
        try:
            link = os.environ.get("APP_URL", "http://localhost:3000") + f"/accept-invite?token={token}"
            email_sent = bool(_send_email_message(email, "You are invited to FalconBroom", f"You were invited to join {team_name}. Accept: {link}\n\nOr paste this invite token in the Team tab: {token}"))
        except Exception:
            email_sent = False
        _consent_audit("team_invite", {"inviter": inviter.get("id"), "email": email, "team": team_name})
        return {"ok": True, "email_sent": email_sent, "token": None if email_sent else token}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/team/accept")
def team_accept(payload: dict, request: Request):
    """Join a team using an invite token. The caller must be signed in as the invited email."""
    try:
        _require_team_features()
        user = _require_auth(request)
        token = payload.get("token")
        if not token:
            raise HTTPException(status_code=400, detail="Missing token")
        try:
            data = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGO])
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid or expired token")
        if data.get("purpose") != "invite":
            raise HTTPException(status_code=400, detail="Invalid token purpose")
        email = (data.get("email") or "").strip()
        invited_role = data.get("role") if data.get("role") in TEAM_ROLES else "member"
        if not user.get("email") or user.get("email").strip().lower() != email.lower():
            raise HTTPException(status_code=403, detail=f"This invite was sent to {email}. Sign in with that email to accept it.")
        inviter = _get_user_by_id(data.get("inviter"))
        if not inviter:
            raise HTTPException(status_code=404, detail="Inviter not found")
        if inviter.get("id") == user.get("id"):
            raise HTTPException(status_code=400, detail="You cannot accept your own invite")
        inviter.setdefault("team_name", data.get("team"))
        members = inviter.setdefault("team_members", [])
        if email.lower() not in [str(m).lower() for m in members]:
            members.append(email)
        inviter.setdefault("team_roles", {})[email] = invited_role
        (_users_dir() / f"{inviter.get('id')}.json").write_text(json.dumps(inviter, indent=2, ensure_ascii=False), encoding="utf-8")
        _consent_audit("team_accept", {"inviter": inviter.get("id"), "added": email})
        return {"ok": True, "team_name": inviter.get("team_name"), "role": invited_role}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/uploads/{name}/share")
def share_upload(name: str, payload: dict, request: Request):
    """Mark an uploaded file as shared with the team (or unshare).
    Persists a small .meta.json file beside the upload to record sharing metadata.
    """
    try:
        _require_team_features()
        user = _require_auth(request)
        shared = bool(payload.get("shared"))
        upath = UPLOAD_DIR / name
        _require_owned_file(str(upath), user)
        if not upath.exists():
            raise HTTPException(status_code=404, detail="Upload not found")
        # enforce opt-out: do not allow sharing if user opted-out of sale/targeting
        if _is_opted_out(user.get('id'), user.get('email')) and shared:
            _privacy_audit("prevent_share_opt_out", {"user": user.get('id'), "email": user.get('email'), "file": str(upath)})
            raise HTTPException(status_code=403, detail="User has opted out of sharing/sale/targeting")

        meta = {
            "shared_with_team": shared,
            "shared_by": user.get("id"),
            "shared_at": datetime.now(timezone.utc).isoformat().replace('+00:00','Z') if shared else None,
        }
        try:
            meta_path = upath.parent / (upath.name + ".meta.json")
            existing = {}
            if meta_path.exists():
                try:
                    existing = json.loads(meta_path.read_text(encoding="utf-8"))
                except Exception:
                    existing = {}
            existing.update(meta)
            meta_path.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))
        _consent_audit("upload_share", {"user": user.get("id"), "file": str(upath), "shared": shared})
        _privacy_audit("upload_share", {"user": user.get("id"), "file": str(upath), "shared": shared})
        try:
            import asyncio
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(_broadcast_shared_update_message({"type": "shared_changed", "file": str(upath), "shared": shared}))
            except RuntimeError:
                pass
        except Exception:
            pass
        return {"ok": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _shared_uploads_for(user: dict):
    """Shared uploads visible to `user`: files they shared plus files shared by members of their team."""
    owner = _team_owner_for(user)
    team_ids = set()
    if owner:
        team_ids.add(owner.get("id"))
        for m in (owner.get("team_members") or []):
            mu = _find_user_by_email(m)
            if mu:
                team_ids.add(mu.get("id"))
    team_ids.add(user.get("id"))
    out = []
    try:
        for p in UPLOAD_DIR.iterdir():
            try:
                if not p.is_file():
                    continue
                meta = p.parent / (p.name + ".meta.json")
                if not meta.exists():
                    continue
                mj = json.loads(meta.read_text(encoding="utf-8"))
                if mj.get("shared_with_team") and mj.get("shared_by") in team_ids and _record_is_owned(mj, user):
                    st = p.stat()
                    out.append({"name": p.name, "path": str(p), "size": st.st_size, "modified_at": datetime.utcfromtimestamp(st.st_mtime).isoformat() + "Z", "shared_by": mj.get("shared_by"), "shared_at": mj.get("shared_at")})
            except Exception:
                continue
    except Exception:
        pass
    return {"uploads": sorted(out, key=lambda r: r.get("shared_at") or "", reverse=True)}


@app.get("/uploads/shared")
def list_shared_uploads(request: Request):
    _require_team_features()
    return _shared_uploads_for(_require_auth(request))


@app.post("/privacy/optout")
def privacy_optout(payload: dict, request: Request):
    try:
        # allow anonymous opt-out by email or authenticated user
        user = None
        try:
            user = _require_auth(request)
        except Exception:
            user = None
        email = payload.get("email") or (user and user.get("email"))
        user_id = payload.get("user_id") or (user and user.get("id"))
        reason = payload.get("reason") or payload.get("note")
        if not email and not user_id:
            raise HTTPException(status_code=400, detail="Provide email or user_id to opt out")
        outs = _load_privacy_json("opt_outs.json", []) or []
        rec = {"id": f"opt_{uuid4().hex[:8]}", "timestamp": datetime.now(timezone.utc).isoformat().replace('+00:00','Z'), "user_id": user_id, "email": email, "reason": reason}
        outs.insert(0, rec)
        _save_privacy_json("opt_outs.json", outs[:1000])
        _privacy_audit("opt_out", rec)
        return {"ok": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/privacy/optin")
def privacy_optin(payload: dict, request: Request):
    try:
        user = None
        try:
            user = _require_auth(request)
        except Exception:
            user = None
        email = payload.get("email") or (user and user.get("email"))
        user_id = payload.get("user_id") or (user and user.get("id"))
        if not email and not user_id:
            raise HTTPException(status_code=400, detail="Provide email or user_id to opt in")
        outs = _load_privacy_json("opt_outs.json", []) or []
        next_outs = [o for o in outs if not ((user_id and str(o.get("user_id")) == str(user_id)) or (email and o.get("email") and str(o.get("email")).lower() == str(email).lower()))]
        _save_privacy_json("opt_outs.json", next_outs[:1000])
        _privacy_audit("opt_in", {"user_id": user_id, "email": email})
        return {"ok": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/privacy/inventory")
def privacy_inventory_list():
    inv = _load_privacy_json("inventory.json", []) or []
    return {"inventory": inv}


@app.post("/privacy/inventory")
def privacy_inventory_add(payload: dict):
    try:
        inv = _load_privacy_json("inventory.json", []) or []
        entry = payload or {}
        entry.setdefault("id", f"inv_{uuid4().hex[:8]}")
        entry.setdefault("created_at", datetime.now(timezone.utc).isoformat().replace('+00:00','Z'))
        inv.insert(0, entry)
        _save_privacy_json("inventory.json", inv[:2000])
        _privacy_audit("inventory_add", entry)
        return {"ok": True, "entry": entry}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/privacy/inventory/{inv_id}")
def privacy_inventory_delete(inv_id: str):
    try:
        inv = _load_privacy_json("inventory.json", []) or []
        next_inv = [i for i in inv if str(i.get("id")) != str(inv_id)]
        _save_privacy_json("inventory.json", next_inv[:2000])
        _privacy_audit("inventory_delete", {"id": inv_id})
        return {"ok": True}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.put("/privacy/inventory/{inv_id}")
def privacy_inventory_update(inv_id: str, payload: dict):
    try:
        inv = _load_privacy_json("inventory.json", []) or []
        updated = False
        for i, it in enumerate(inv):
            if str(it.get("id")) == str(inv_id):
                new = {**it, **(payload or {})}
                new.setdefault("id", it.get("id"))
                inv[i] = new
                updated = True
                break
        if not updated:
            raise HTTPException(status_code=404, detail="Inventory item not found")
        _save_privacy_json("inventory.json", inv[:2000])
        _privacy_audit("inventory_update", {"id": inv_id, "payload": payload})
        return {"ok": True, "entry": new}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/privacy/dpias")
def privacy_dpias():
    items = _load_privacy_json("dpias.json", []) or []
    return {"dpias": items}


@app.post("/privacy/dpias")
def privacy_add_dpia(payload: dict):
    try:
        items = _load_privacy_json("dpias.json", []) or []
        item = payload or {}
        item.setdefault("id", f"dpia_{uuid4().hex[:8]}")
        item.setdefault("created_at", datetime.now(timezone.utc).isoformat().replace('+00:00','Z'))
        items.insert(0, item)
        _save_privacy_json("dpias.json", items[:500])
        _privacy_audit("dpia_add", item)
        return {"ok": True, "dpia": item}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/privacy/dpias/{dpia_id}")
def privacy_delete_dpia(dpia_id: str):
    try:
        items = _load_privacy_json("dpias.json", []) or []
        next_items = [i for i in items if str(i.get("id")) != str(dpia_id)]
        _save_privacy_json("dpias.json", next_items[:500])
        _privacy_audit("dpia_delete", {"id": dpia_id})
        return {"ok": True}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.put("/privacy/dpias/{dpia_id}")
def privacy_update_dpia(dpia_id: str, payload: dict):
    try:
        items = _load_privacy_json("dpias.json", []) or []
        updated = False
        for idx, it in enumerate(items):
            if str(it.get("id")) == str(dpia_id):
                new = {**it, **(payload or {})}
                new.setdefault("id", it.get("id"))
                items[idx] = new
                updated = True
                break
        if not updated:
            raise HTTPException(status_code=404, detail="DPIA not found")
        _save_privacy_json("dpias.json", items[:500])
        _privacy_audit("dpia_update", {"id": dpia_id, "payload": payload})
        return {"ok": True, "dpia": new}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/privacy/record")
def privacy_record(payload: dict):
    try:
        _privacy_audit("record", payload or {})
        return {"ok": True}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.websocket("/ws/shared")
async def ws_shared(websocket: WebSocket):
    if app.state.desktop_vault_missing_key or not TEAM_FEATURES_ENABLED or (
        _is_local_desktop_mode() and os.environ.get("FALCONBROOM_DESKTOP_ACCOUNT_ISOLATION") == "1"
    ):
        await websocket.close(code=1008)
        return
    token = websocket.query_params.get("token") or ""
    auth_request = Request(websocket.scope)
    user = _get_user_from_token(token, auth_request) if token else None
    if not user:
        lock = getattr(auth_request.state, "account_write_lock", None)
        if lock is not None:
            lock.release()
        await websocket.close(code=1008)
        return
    try:
        await websocket.accept()
        _connected_ws.add(websocket)
        # send initial state scoped to this user's team
        try:
            init = _shared_uploads_for(user)
            await websocket.send_text(json.dumps({"type": "init", "uploads": init.get("uploads", [])}, default=str))
        except Exception:
            pass
        while True:
            # keep connection alive; accept pings from client
            await websocket.receive_text()
    except WebSocketDisconnect:
        _connected_ws.discard(websocket)
    except Exception:
        _connected_ws.discard(websocket)
    finally:
        _connected_ws.discard(websocket)
        lock = getattr(auth_request.state, "account_write_lock", None)
        if lock is not None:
            lock.release()


@app.get("/me")
async def me(request: Request):
    try:
        if os.environ.get("FALCONBROOM_DESKTOP_SECRET") and _TEST_DELETION_MARKER.exists():
            _require_test_deletion(request.headers.get("X-FalconBroom-Test-Publishable-Key"))
            if _TEST_DELETION_MARKER.is_symlink():
                raise HTTPException(status_code=409, detail="Local deletion state requires review")
            user = await _desktop_test_verified_user(request)
            if not user:
                raise HTTPException(status_code=401, detail="Authentication required")
            if _TEST_DELETION_MARKER.read_text(encoding="utf-8") != user["id"]:
                raise HTTPException(status_code=409, detail="Another desktop deletion is pending")
            return {"id": user["id"], "username": user["id"]}
        verified = None
        if _is_local_desktop_mode() and os.environ.get("FALCONBROOM_REQUIRE_VERIFIED_ACCOUNT") == "1":
            project_url = os.environ.get("FALCONBROOM_DESKTOP_ACCOUNT_URL", "")
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
                verified = await verify_desktop_account(
                    client,
                    project_url,
                    request.headers.get("X-FalconBroom-Account-Publishable-Key", ""),
                    request.headers.get("authorization", ""),
                )
        user = _require_auth(request)
        if verified is not None and str(user.get("id")) != verified["id"]:
            raise HTTPException(status_code=401, detail="Account identity does not match")
        # don't expose password data
        safe = {k: v for k, v in user.items() if k not in ("pw_hash", "pw_salt")}
        if not TEAM_FEATURES_ENABLED:
            for key in ("team_name", "team_members", "team_roles", "team_owner"):
                safe.pop(key, None)
        return safe
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Unhandled error in /me route")
        raise HTTPException(status_code=500, detail=str(e))


def _desktop_account_workflow_path(project_url: str, user_id: str, kind: str) -> Path:
    if kind not in {"checkpoints", "drafts", "history"}:
        raise HTTPException(status_code=404, detail="Workflow data not found")
    root = Path.cwd().resolve() / "data"
    project = hashlib.sha256(project_url.rstrip("/").lower().encode("utf-8")).hexdigest()
    components = (root, root / "account_workflows", root / "account_workflows" / project,
                  root / "account_workflows" / project / str(UUID(user_id)))
    for directory in components:
        if directory.is_symlink() or directory.resolve() != directory:
            raise HTTPException(status_code=409, detail="Workflow storage is redirected")
        directory.mkdir(exist_ok=True)
    path = components[-1] / f"{kind}.json"
    if path.exists() or path.is_symlink() or desktop_vault.encrypted_path(path).is_symlink():
        raise HTTPException(status_code=409, detail="Workflow storage requires review")
    return path


async def _verified_desktop_workflow_path(request: Request, kind: str) -> Path:
    if desktop_vault.is_cloud_enabled() and not _is_local_desktop_mode():
        user = _require_auth(request)
        if request.headers.get("X-FalconBroom-Expected-Account", "") != str(user.get("id") or ""):
            raise HTTPException(status_code=409, detail="Account changed; reload workflow data")
        project_url = os.environ.get("SUPABASE_URL", "")
        if not project_url:
            raise HTTPException(status_code=503, detail="Cloud account storage is unavailable")
        try:
            return _desktop_account_workflow_path(project_url, str(user["id"]), kind)
        except ValueError as error:
            raise HTTPException(status_code=401, detail="Invalid authenticated account") from error
    if (
        not _is_local_desktop_mode()
        or not os.environ.get("FALCONBROOM_DESKTOP_SECRET")
        or os.environ.get("FALCONBROOM_REQUIRE_VERIFIED_ACCOUNT") != "1"
        or not desktop_vault.is_initialized()
    ):
        raise HTTPException(status_code=503, detail="Verified desktop workflow storage is unavailable")
    project_url = os.environ.get("FALCONBROOM_DESKTOP_ACCOUNT_URL", "")
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
        user = await verify_desktop_account(
            client,
            project_url,
            request.headers.get("X-FalconBroom-Account-Publishable-Key", ""),
            request.headers.get("authorization", ""),
        )
    expected_account = request.headers.get("X-FalconBroom-Expected-Account", "")
    if expected_account != user["id"]:
        raise HTTPException(status_code=409, detail="Desktop account changed; reload workflow data")
    return _desktop_account_workflow_path(project_url, user["id"], kind)


def _read_desktop_account_workflow(path: Path, kind: str):
    if not desktop_vault.encrypted_path(path).exists():
        return {"data": {} if kind == "drafts" else [], "revision": None}
    try:
        raw = desktop_vault.read_bytes(path)
        data = json.loads(raw)
    except (OSError, ValueError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not read encrypted account workflow data")
        raise HTTPException(status_code=500, detail="Could not read account workflow data") from error
    expected = dict if kind == "drafts" else list
    if not isinstance(data, expected):
        raise HTTPException(status_code=500, detail="Invalid account workflow data")
    return {"data": data, "revision": hashlib.sha256(raw).hexdigest()}


@app.get("/desktop/account-workflow/{kind}")
async def read_desktop_account_workflow(kind: str, request: Request):
    path = await _verified_desktop_workflow_path(request, kind)
    return _read_desktop_account_workflow(path, kind)


@app.put("/desktop/account-workflow/{kind}")
async def write_desktop_account_workflow(kind: str, request: Request, payload: dict):
    path = await _verified_desktop_workflow_path(request, kind)
    expected = dict if kind == "drafts" else list
    if set(payload) != {"data", "revision"} or not isinstance(payload["data"], expected):
        raise HTTPException(status_code=400, detail="Invalid account workflow data")
    revision = payload["revision"]
    if revision is not None and (
        not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision)
    ):
        raise HTTPException(status_code=400, detail="Invalid account workflow revision")
    raw = json.dumps(payload["data"], ensure_ascii=False).encode("utf-8")
    if len(raw) > 16 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Account workflow data is too large")
    if _read_desktop_account_workflow(path, kind)["revision"] != revision:
        raise HTTPException(status_code=409, detail="Account workflow data changed; reload before saving")
    try:
        desktop_vault.write_encrypted_bytes(path, raw)
    except (OSError, desktop_vault.DesktopVaultError) as error:
        logger.exception("Could not save encrypted account workflow data")
        raise HTTPException(status_code=500, detail="Could not save account workflow data") from error
    return {"ok": True, "revision": hashlib.sha256(raw).hexdigest()}


@app.get("/team/invites")
def list_team_invites(request: Request):
    try:
        _require_team_features()
        user = _require_auth(request)
        invdir = Path("data") / "invites"
        out = []
        if not invdir.exists():
            return {"invites": []}
        for p in invdir.iterdir():
            try:
                j = json.loads(p.read_text(encoding="utf-8"))
                # include file id so clients can act on invites
                j["id"] = p.name
                # decode token for expiry and normalize metadata
                try:
                    token = j.get("token")
                    if token and ".." not in token:
                        jwt_secret = JWT_SECRET
                        jwt_algo = JWT_ALGO
                        try:
                            tk = jwt.decode(token, jwt_secret, algorithms=[jwt_algo], options={"verify_exp": False})
                            j["token_payload"] = {"exp": tk.get("exp"), "iat": tk.get("iat"), "jti": tk.get("jti")}
                        except Exception:
                            j["token_payload"] = None
                except Exception:
                    j["token_payload"] = None

                # attach inviter info when available
                try:
                    inv = _get_user_by_id(j.get("inviter"))
                    if inv:
                        j["inviter_username"] = inv.get("username")
                        j["inviter_email"] = inv.get("email")
                except Exception:
                    pass

                # determine canonical owner for the team and whether current user can manage this invite
                owner = _find_team_owner_by_name(j.get("team"))
                can_manage = False
                if owner and owner.get("id") == user.get("id"):
                    can_manage = True
                if j.get("inviter") == user.get("id"):
                    can_manage = True

                j["can_manage"] = can_manage

                # include invites created by this user, invites for this user's team, or invites targeting this user's email
                if j.get("inviter") == user.get("id"):
                    out.append(j)
                    continue
                if user.get("team_name") and j.get("team") == user.get("team_name"):
                    out.append(j)
                    continue
                if user.get("email") and j.get("email") == user.get("email"):
                    out.append(j)
                    continue
            except Exception:
                continue
        return {"invites": sorted(out, key=lambda x: x.get("created_at") or "", reverse=True)}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/team/members")
def list_team_members(request: Request):
    try:
        _require_team_features()
        user = _require_auth(request)
        # determine owner of the team
        owner = None
        if user.get("team_name"):
            owner = user
        else:
            # find any user that lists this user's email in team_members
            try:
                udir = _users_dir()
                for p in udir.glob("*.json"):
                    try:
                        uu = json.loads(p.read_text(encoding="utf-8"))
                        members = uu.get("team_members") or []
                        if user.get("email") and user.get("email") in members:
                            owner = uu
                            break
                    except Exception:
                        continue
            except Exception:
                owner = None

        if not owner:
            # no team found
            return {"team_name": None, "members": []}

        team_name = owner.get("team_name")
        members = []
        # owner entry
        members.append({"id": owner.get("id"), "username": owner.get("username"), "email": owner.get("email"), "role": "owner"})
        # include explicit team_members (emails)
        roles = owner.get("team_roles") or {}
        for email in (owner.get("team_members") or []):
            role = roles.get(email) if roles.get(email) in TEAM_ROLES else "member"
            try:
                u = _find_user_by_email(email)
                if u:
                    members.append({"id": u.get("id"), "username": u.get("username"), "email": u.get("email"), "role": role})
                else:
                    members.append({"id": None, "username": None, "email": email, "role": role})
            except Exception:
                members.append({"id": None, "username": None, "email": email, "role": role})

        return {"team_name": team_name, "members": members}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/team/invites/{invite_id}")
def revoke_invite(invite_id: str, request: Request):
    try:
        _require_team_features()
        user = _require_auth(request)
        invdir = Path("data") / "invites"
        p = invdir / invite_id
        if not p.exists():
            raise HTTPException(status_code=404, detail="Invite not found")
        try:
            j = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            j = {}
        # allow revocation if requester is the inviter or the canonical team owner
        allowed = False
        if j.get("inviter") == user.get("id"):
            allowed = True
        owner = _find_team_owner_by_name(j.get("team"))
        if owner and owner.get("id") == user.get("id"):
            allowed = True
        if not allowed:
            raise HTTPException(status_code=403, detail="Not allowed to revoke invite")
        try:
            p.unlink()
        except Exception:
            pass
        _consent_audit("team_invite_revoked", {"by": user.get("id"), "invite": j})
        return {"ok": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/team/invite/decline")
def decline_invite(payload: dict):
    try:
        _require_team_features()
        token = payload.get("token")
        if not token:
            raise HTTPException(status_code=400, detail="Missing token")
        jwt_secret = JWT_SECRET
        jwt_algo = JWT_ALGO
        try:
            data = jwt.decode(token, jwt_secret, algorithms=[jwt_algo])
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid or expired token")
        if data.get("purpose") != "invite":
            raise HTTPException(status_code=400, detail="Invalid token purpose")
        # find matching invite file and remove it
        invdir = Path("data") / "invites"
        removed = False
        if invdir.exists():
            for p in invdir.iterdir():
                try:
                    j = json.loads(p.read_text(encoding="utf-8"))
                    if j.get("token") == token:
                        try:
                            p.unlink()
                        except Exception:
                            pass
                        _consent_audit("team_invite_declined", {"token": token, "email": data.get("email")})
                        removed = True
                        break
                except Exception:
                    continue
        if not removed:
            raise HTTPException(status_code=404, detail="Invite not found")
        return {"ok": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.patch("/team/members")
def update_team_member(payload: dict, request: Request):
    try:
        _require_team_features()
        user = _require_auth(request)
        # restrict to canonical team owner for this user's team
        if not user.get("team_name"):
            raise HTTPException(status_code=403, detail="Only team owners can modify members")
        owner = _find_team_owner_by_name(user.get("team_name"))
        if not owner or owner.get("id") != user.get("id"):
            raise HTTPException(status_code=403, detail="Only team owners can modify members")
        action = payload.get("action")
        target_email = payload.get("email")
        if not target_email:
            raise HTTPException(status_code=400, detail="Missing target email")
        owner = user
        # load owner record, modify team_members and team_roles stored on owner
        changed = False
        if action == "remove":
            members = owner.setdefault("team_members", [])
            if target_email in members:
                members.remove(target_email)
                changed = True
            # also remove any stored role
            roles = owner.setdefault("team_roles", {})
            if roles.pop(target_email, None) is not None:
                changed = True
            if changed:
                p = _users_dir() / f"{owner.get('id')}.json"
                p.write_text(json.dumps(owner, indent=2, ensure_ascii=False), encoding="utf-8")
                _consent_audit("team_member_removed", {"by": owner.get("id"), "removed": target_email})
            return {"ok": True}
        elif action == "update_role":
            role = payload.get("role")
            if role not in TEAM_ROLES:
                raise HTTPException(status_code=400, detail="Invalid role")
            roles = owner.setdefault("team_roles", {})
            roles[target_email] = role
            p = _users_dir() / f"{owner.get('id')}.json"
            p.write_text(json.dumps(owner, indent=2, ensure_ascii=False), encoding="utf-8")
            _consent_audit("team_member_role_updated", {"by": owner.get('id'), "email": target_email, "role": role})
            return {"ok": True}
        else:
            raise HTTPException(status_code=400, detail="Unknown action")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/team/owners")
def manage_team_owner(payload: dict, request: Request):
    try:
        _require_team_features()
        user = _require_auth(request)
        # only canonical owner may manage owners
        if not user.get("team_name"):
            raise HTTPException(status_code=403, detail="Only team owners can manage owners")
        owner = _find_team_owner_by_name(user.get("team_name"))
        if not owner or owner.get("id") != user.get("id"):
            raise HTTPException(status_code=403, detail="Only team owners can manage owners")

        action = (payload.get("action") or "").lower()
        email = payload.get("email")
        if not action or not email:
            raise HTTPException(status_code=400, detail="Missing action or email")

        target = _find_user_by_email(email)
        if not target:
            raise HTTPException(status_code=404, detail="Target user not found")

        # Promote: mark target as team_owner and ensure team_name set
        if action == "promote":
            target["team_name"] = owner.get("team_name")
            target["team_owner"] = True
            p = _users_dir() / f"{target.get('id')}.json"
            p.write_text(json.dumps(target, indent=2, ensure_ascii=False), encoding="utf-8")
            # ensure target is listed in owner's team_members
            members = owner.setdefault("team_members", [])
            if target.get("email") and target.get("email") not in members:
                members.append(target.get("email"))
                po = _users_dir() / f"{owner.get('id')}.json"
                po.write_text(json.dumps(owner, indent=2, ensure_ascii=False), encoding="utf-8")
            _consent_audit("team_owner_promoted", {"by": owner.get("id"), "promoted": target.get("email")})
            return {"ok": True}

        # Demote: unset team_owner flag (cannot demote self)
        if action == "demote":
            if target.get("id") == owner.get("id"):
                raise HTTPException(status_code=400, detail="Owner cannot demote themselves")
            # ensure at least one owner remains for the team
            owners = []
            try:
                udir = _users_dir()
                for pth in udir.glob("*.json"):
                    try:
                        uu = json.loads(pth.read_text(encoding="utf-8"))
                        if uu.get("team_name") == owner.get("team_name") and uu.get("team_owner"):
                            owners.append(uu)
                    except Exception:
                        continue
            except Exception:
                owners = [owner]
            if len(owners) <= 1:
                raise HTTPException(status_code=400, detail="Cannot demote the last owner; transfer ownership first")
            target["team_owner"] = False
            p = _users_dir() / f"{target.get('id')}.json"
            p.write_text(json.dumps(target, indent=2, ensure_ascii=False), encoding="utf-8")
            try:
                _send_email_message(target.get("email"), "Your owner role was removed", f"{owner.get('username')} has removed your owner role for team {owner.get('team_name')}")
            except Exception:
                pass
            _consent_audit("team_owner_demoted", {"by": owner.get("id"), "demoted": target.get("email")})
            return {"ok": True}

        # Transfer ownership: atomic swap owner -> target
        if action == "transfer":
            if target.get("id") == owner.get("id"):
                raise HTTPException(status_code=400, detail="Cannot transfer ownership to yourself")
            # set target as owner and unset current owner atomically
            try:
                # assign team_name and owner flag to target
                target["team_name"] = owner.get("team_name")
                target["team_owner"] = True
                p_target = _users_dir() / f"{target.get('id')}.json"
                p_target.write_text(json.dumps(target, indent=2, ensure_ascii=False), encoding="utf-8")
                # unset owner flag on current owner
                owner["team_owner"] = False
                p_owner = _users_dir() / f"{owner.get('id')}.json"
                p_owner.write_text(json.dumps(owner, indent=2, ensure_ascii=False), encoding="utf-8")
                # notify both parties
                try:
                    _send_email_message(target.get("email"), "You are now a team owner", f"You have been made an owner of team {owner.get('team_name')} by {owner.get('username')}")
                except Exception:
                    pass
                try:
                    _send_email_message(owner.get("email"), "Ownership transferred", f"You transferred ownership of team {owner.get('team_name')} to {target.get('username')}")
                except Exception:
                    pass
                _consent_audit("team_owner_transferred", {"from": owner.get("id"), "to": target.get("id")})
                return {"ok": True}
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

        raise HTTPException(status_code=400, detail="Unknown action")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/admin/users/{user_id}/role")
def admin_set_user_role(user_id: str, payload: dict, request: Request):
    """Admin-only endpoint to set a user's role or is_admin flag.

    Body: { role: 'member'|'admin' }
    """
    try:
        _require_admin(request)
        role = (payload.get('role') or '').strip() if payload else ''
        if not role:
            raise HTTPException(status_code=400, detail='Missing role')
        if role not in ('member', 'admin'):
            raise HTTPException(status_code=400, detail='Invalid role')
        user = _get_user_by_id(user_id)
        if not user:
            raise HTTPException(status_code=404, detail='User not found')
        user['role'] = role
        user['is_admin'] = True if role == 'admin' else False
        p = _users_dir() / f"{user_id}.json"
        p.write_text(json.dumps(user, indent=2, ensure_ascii=False), encoding='utf-8')
        _consent_audit('admin_set_user_role', {'by': (request and getattr(request, 'client', None) and getattr(request.client, 'host', None)) or None, 'user_id': user_id, 'role': role})
        safe = {k: v for k, v in user.items() if k not in ('pw_hash', 'pw_salt')}
        return {'ok': True, 'user': safe}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


async def _call_supabase_service_role(path: str, method: str = 'GET', json_body: dict = None):
    """Internal helper: call Supabase REST API endpoints with the service_role key.
    Returns httpx.Response-like dict with status_code and json() result when possible.
    """
    supabase_url = os.environ.get('SUPABASE_URL')
    service_key = os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
    if not supabase_url or not service_key:
        raise RuntimeError('SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set')
    url = supabase_url.rstrip('/') + path
    headers = {
        'Content-Type': 'application/json',
        'apikey': service_key,
        'Authorization': f'Bearer {service_key}'
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        if method.upper() == 'GET':
            r = await client.get(url, headers=headers)
        elif method.upper() == 'POST':
            r = await client.post(url, headers=headers, json=json_body)
        elif method.upper() == 'PATCH':
            r = await client.patch(url, headers=headers, json=json_body)
        elif method.upper() == 'DELETE':
            r = await client.request('DELETE', url, headers=headers, json=json_body)
        else:
            r = await client.request(method, url, headers=headers, json=json_body)
    return r


# Admin precheck utilities: IP allowlist and simple rate limiting
ADMIN_RATE_LIMIT_PER_MIN = int(os.environ.get('ADMIN_RATE_LIMIT_PER_MIN', '60'))
# Redis-backed rate limiting: uses key per IP per-minute
_admin_rate_counters = None
_admin_rate_lock = None


def _get_redis_client():
    """Return a Redis client or None if not configured/available."""
    try:
        if getattr(app.state, '_redis_client', None):
            return app.state._redis_client
        url = os.environ.get('REDIS_URL')
        if not url:
            host = os.environ.get('REDIS_HOST')
            port = os.environ.get('REDIS_PORT', '6379')
            if host:
                url = f"redis://{host}:{port}/0"
        if not url or _redis_lib is None:
            return None
        client = _redis_lib.from_url(url, decode_responses=True)
        app.state._redis_client = client
        return client
    except Exception:
        return None


def _get_client_ip(request: Request):
    # Prefer X-Forwarded-For or X-Real-Ip headers (support proxies), fall back to request.client
    try:
        hdr = request.headers.get('x-forwarded-for') or request.headers.get('x-real-ip')
        if hdr:
            # may be comma-separated
            return hdr.split(',')[0].strip()
        if getattr(request, 'client', None) and getattr(request.client, 'host', None):
            return request.client.host
    except Exception:
        pass
    return None


def _require_admin_with_ip_check(request: Request):
    # first ensure user is admin according to existing logic
    user = _require_admin(request)
    # if an allowlist is configured, enforce it
    allow = os.environ.get('SUPABASE_ADMIN_IP_ALLOWLIST')
    if allow:
        ip = _get_client_ip(request) or ''
        allowed = [a.strip() for a in allow.split(',') if a.strip()]
        ok = False
        for a in allowed:
            try:
                if '/' in a:
                    net = ipaddress.ip_network(a, strict=False)
                    if ip and ipaddress.ip_address(ip) in net:
                        ok = True
                        break
                else:
                    if ip == a:
                        ok = True
                        break
            except Exception:
                # ignore malformed entries
                continue
        if not ok:
            raise HTTPException(status_code=403, detail='Admin access from this IP is not allowed')
    return user


def _admin_rate_limit_check(request: Request):
    try:
        ip = _get_client_ip(request) or 'unknown'
        limit = int(os.environ.get('ADMIN_RATE_LIMIT_PER_MIN', ADMIN_RATE_LIMIT_PER_MIN))
        # use minute window key
        window_key = int(time.time() // 60)
        key = f"admin_rate:{ip}:{window_key}"
        r = _get_redis_client()
        if r is not None:
            val = r.incr(key)
            if int(val) == 1:
                # set TTL slightly longer than a minute
                try:
                    r.expire(key, 65)
                except Exception:
                    pass
            if int(val) > int(limit):
                raise HTTPException(status_code=429, detail='Too many admin requests')
        else:
            # No redis configured; fail-open to avoid locking out admins.
            return
    except HTTPException:
        raise
    except Exception:
        # on any internal error, do not block admin (fail-open)
        return


def _admin_precheck(request: Request):
    _require_admin_with_ip_check(request)
    _admin_rate_limit_check(request)


@app.post('/admin/supabase/users')
async def admin_list_supabase_users(request: Request):
    """Admin-only endpoint that lists Supabase auth users using service-role key.
    Audits each call via `_consent_audit` and returns limited user info.
    """
    try:
        _admin_precheck(request)
        # call Supabase REST endpoint for users via service-role helper
        r = await _call_supabase_service_role('/auth/v1/admin/users', method='GET')
        _consent_audit('admin_supabase_list_users', {'by': _get_request_audit_context(request), 'status': getattr(r, 'status_code', None)})
        status = getattr(r, 'status_code', None)
        if status != 200:
            raise HTTPException(status_code=502, detail=f"Supabase auth admin error: {status}")
        try:
            data = r.json()
        except Exception:
            data = None
        users = []
        if isinstance(data, dict):
            items = data.get('users') or []
        elif isinstance(data, list):
            items = data
        else:
            items = []
        for u in items:
            if isinstance(u, dict):
                users.append({'id': u.get('id'), 'email': u.get('email'), 'aud': u.get('aud'), 'created_at': u.get('created_at')})
        return {'ok': True, 'users': users}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post('/admin/supabase/user/delete')
async def admin_delete_supabase_user(request: Request):
    """Keep direct Auth deletion disabled to prevent orphaning account data."""
    try:
        _admin_precheck(request)
        raise HTTPException(
            status_code=503,
            detail=(
                "Direct Supabase Auth deletion is disabled until the complete "
                "account-data deletion flow has been verified."
            ),
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post('/admin/supabase/rpc')
async def admin_supabase_rpc(payload: dict, request: Request):
    """Admin-only: call a Supabase Postgres function (RPC) with service-role key.

    Body: {
      "function": "my_function",
      "params": { ... }   # optional object or list
    }
    """
    try:
        _admin_precheck(request)
        fn = (payload.get('function') or '').strip() if payload else ''
        if not fn:
            raise HTTPException(status_code=400, detail='Missing function name')
        normalized_function = fn.lower()
        if normalized_function.startswith("falconbroom_") and any(
            action in normalized_function for action in ("delete", "deletion", "reserve", "claim")
        ):
            raise HTTPException(
                status_code=403,
                detail="Account-deletion RPCs are unavailable through the admin endpoint.",
            )
        params = payload.get('params') if payload and 'params' in payload else None
        # call the Supabase REST RPC endpoint
        path = f"/rest/v1/rpc/{fn}"
        r = await _call_supabase_service_role(path, method='POST', json_body=params)
        _consent_audit('admin_supabase_rpc', {'by': _get_request_audit_context(request), 'function': fn, 'status': getattr(r, 'status_code', None)})
        status = getattr(r, 'status_code', None)
        if status is None:
            raise HTTPException(status_code=502, detail='Supabase RPC no response')
        try:
            body = r.json()
        except Exception:
            body = None
        return {'ok': True, 'status': status, 'result': body}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _get_request_audit_context(request: Request):
    try:
        return {'ip': request.client.host if getattr(request, 'client', None) else None, 'path': str(request.url)}
    except Exception:
        return {'ip': None, 'path': None}


@app.get("/admin/users")
def admin_list_users(q: Optional[str] = None, limit: int = 100, request: Request = None):
    """Admin-only: list users.

    Query params:
    - q: optional substring to search in id, username, or email
    - limit: max number of users to return
    """
    try:
        _require_admin(request)
        users = []
        udir = _users_dir()
        for p in sorted(udir.glob('*.json'), reverse=True):
            try:
                u = json.loads(p.read_text(encoding='utf-8'))
            except Exception:
                continue
            if q:
                qq = q.lower()
                if not (qq in (u.get('id') or '').lower() or qq in (u.get('username') or '').lower() or qq in (u.get('email') or '').lower()):
                    continue
            safe = {k: v for k, v in u.items() if k not in ('pw_hash', 'pw_salt')}
            users.append(safe)
            if len(users) >= int(limit or 100):
                break
        return {'ok': True, 'users': users}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/account/export")
def account_export(request: Request):
    try:
        user = _require_auth(request)
        # enqueue export job scoped to this user
        user_id = user.get("id")
        if not user_id:
            raise HTTPException(status_code=401, detail="Authenticated user required")
        return _enqueue_consent_job("export_consents", user_id, user_id)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/account/delete")
async def account_delete(spec: DeleteAccountRequest, request: Request):
    try:
        if os.environ.get("FALCONBROOM_DESKTOP_SECRET") and spec.test_anon_key:
            return await _start_test_desktop_deletion(spec, request)
        if os.environ.get("FALCONBROOM_DESKTOP_SECRET") and _TEST_DELETION_MARKER.exists():
            raise HTTPException(status_code=423, detail="A test account deletion is pending")
        user = _require_auth(request)
        if spec.confirm_text.strip() != "DELETE MY ACCOUNT":
            raise HTTPException(status_code=400, detail="Confirmation text mismatch; type exactly: DELETE MY ACCOUNT")
        if _is_supabase_account(user) and os.environ.get("FALCONBROOM_DESKTOP_SECRET"):
            raise HTTPException(status_code=503, detail="Supabase account deletion is not yet available in the desktop app; contact support")
        if _is_supabase_account(user):
            await _verify_supabase_password(
                user.get("email") or "",
                spec.password,
                str(user.get("id") or ""),
            )
            if os.environ.get("FALCONBROOM_ACCOUNT_DELETION_ENABLED") == "1":
                return await _start_supabase_account_deletion(user, request, spec.password)
        elif not (
            user.get("pw_salt")
            and user.get("pw_hash")
            and _verify_password(spec.password, user["pw_salt"], user["pw_hash"])
        ):
            raise HTTPException(status_code=401, detail="Invalid password")
        return await _start_account_deletion(user)
    except HTTPException:
        raise
    except Exception as error:
        logger.exception("Account deletion request failed")
        raise HTTPException(status_code=503, detail="Account deletion service is unavailable") from error


@app.get("/admin/account-deletion/{job_id}")
async def get_account_deletion_status(job_id: str, request: Request):
    try:
        _require_admin(request)
        if re.fullmatch(r"cloud_deletion_[0-9a-f]{32}", job_id):
            job = _read_cloud_deletion_job(job_id)
            return {
                "job_id": job_id,
                "status": job.get("status"),
                "local_status": job.get("local_status"),
                "supabase_job_id": job.get("supabase_job_id"),
                "created_at": job.get("created_at"),
                "completed_at": job.get("completed_at"),
            }
        if not re.fullmatch(r"deletion_[0-9a-f]{32}", job_id):
            raise HTTPException(status_code=404, detail="Deletion job not found")
        job_path = Path("data") / "account_deletions" / f"{job_id}.json"
        if not job_path.is_file() or job_path.is_symlink():
            raise HTTPException(status_code=404, detail="Deletion job not found")
        job = json.loads(job_path.read_text(encoding="utf-8"))
        if not isinstance(job, dict) or job.get("id") != job_id:
            raise HTTPException(status_code=409, detail="Deletion job requires review")
        return {
            "job_id": job_id,
            "status": job.get("status"),
            "steps": {
                key: value
                for key, value in (job.get("steps") or {}).items()
                if key in {"local_data", "supabase_data", "supabase_storage", "supabase_auth"}
                and value in {"pending", "completed", "skipped"}
            } if isinstance(job.get("steps"), dict) else {},
            "created_at": job.get("created_at"),
            "completed_at": job.get("completed_at"),
        }
    except HTTPException:
        raise
    except Exception as error:
        logger.exception("Unable to read account deletion status")
        raise HTTPException(status_code=503, detail="Deletion status is unavailable") from error


@app.post("/admin/account-deletion/{job_id}/resolve-local-review")
async def resolve_account_deletion_local_review(job_id: str, request: Request):
    try:
        admin = _require_admin(request)
        if not re.fullmatch(r"cloud_deletion_[0-9a-f]{32}", job_id):
            raise HTTPException(status_code=404, detail="Deletion job not found")
        try:
            confirmation = await request.json()
        except (ValueError, UnicodeDecodeError) as error:
            raise HTTPException(status_code=400, detail="Explicit review confirmation is required") from error
        if confirmation != {"confirmation": "REVIEWED LOCAL OWNERSHIP"}:
            raise HTTPException(status_code=400, detail="Explicit review confirmation is required")

        _supabase_deletion_config()
        job = _read_cloud_deletion_job(job_id)
        if (
            job.get("status") not in {"local_review_required", "awaiting_local"}
            or job.get("local_status") != "needs_review"
        ):
            raise HTTPException(status_code=409, detail="Local deletion does not require review resolution")
        user_id = job["user_id"]
        if not isinstance(job.get("supabase_job_id"), str) or not _is_uuid(job["supabase_job_id"]):
            raise HTTPException(status_code=409, detail="Deletion recovery state requires review")

        account_lock = account_deletion_gate.AccountWriteLock(user_id)
        try:
            account_lock.acquire(exclusive=True, timeout=10)
        except TimeoutError as error:
            raise HTTPException(status_code=423, detail="Account has active requests; retry review resolution") from error
        try:
            state = account_deletion_gate.read_account_state(user_id)
            if state is None or state["job_id"] != job_id or state["status"] != "needs_review":
                raise HTTPException(status_code=409, detail="Deletion recovery state requires review")
            _append_audit_event(
                Path("data") / "account_deletions" / "audit",
                "local_review_resolution_started",
                {"job_id": job_id, "admin_id": admin.get("id")},
            )
            try:
                _check_desktop_deletion_ownership()
                _check_desktop_deletion_auxiliary_ownership(user_id)
                _delete_local_user_data(user_id, job.get("email"))
                (_users_dir() / f"{user_id}.json").unlink(missing_ok=True)
            except (OSError, ValueError, RuntimeError) as error:
                logger.warning("Local account deletion still requires review for job %s", job_id)
                raise HTTPException(
                    status_code=409,
                    detail="Local ownership checks still require review; no remote deletion was authorized",
                ) from error
            job["local_status"] = "completed"
            job["status"] = "awaiting_local"
            _save_cloud_deletion_job(job)
            account_deletion_gate.write_account_state(user_id, job_id, "pending")
            return {"ok": True, "job_id": job_id, "status": "awaiting_remote_ack"}
        finally:
            account_lock.release()
    except HTTPException:
        raise
    except Exception as error:
        logger.exception("Unable to resolve account deletion local review")
        raise HTTPException(status_code=503, detail="Deletion review resolution is unavailable") from error


@app.post("/admin/account-deletion/{job_id}/retry")
async def retry_account_deletion(job_id: str, request: Request):
    try:
        _require_admin(request)
        if re.fullmatch(r"cloud_deletion_[0-9a-f]{32}", job_id):
            _supabase_deletion_config()
            job = _read_cloud_deletion_job(job_id)
            if job.get("status") == "completed":
                return {"ok": True, "job_id": job_id, "status": "completed"}
            if (
                job.get("local_status") != "completed"
                or not isinstance(job.get("supabase_job_id"), str)
                or not _is_uuid(job["supabase_job_id"])
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Local deletion is incomplete or requires review",
                )
            response = await _call_supabase_service_role(
                "/rest/v1/rpc/falconbroom_resume_deletion_job_guarded",
                method="POST",
                json_body={
                    "p_job_id": job["supabase_job_id"],
                    "p_recovery_hash": job["recovery_hash"],
                },
            )
            if getattr(response, "status_code", None) != 200:
                raise HTTPException(status_code=503, detail="Deletion retry service is unavailable")
            try:
                status = response.json()
            except (ValueError, AttributeError) as error:
                raise HTTPException(status_code=503, detail="Invalid deletion retry response") from error
            if status == "ready":
                job["status"] = "ready"
                _save_cloud_deletion_job(job)
                account_deletion_gate.write_account_state(job["user_id"], job_id, "pending")
            elif status not in {
                "needs_review", "storage_review_required", "shared_data_review_required",
                "storage_writes_pending", "auth_review_required", "not_found",
                "awaiting_local", "processing", "completed", "billing_review_required",
            }:
                raise HTTPException(status_code=503, detail="Invalid deletion retry response")
            if status == "completed":
                user_id = job["user_id"]
                job.update(status="completed", completed_at=datetime.now(timezone.utc).isoformat())
                job.pop("recovery_token", None)
                job.pop("recovery_hash", None)
                job.pop("user_id", None)
                job.pop("email", None)
                _save_cloud_deletion_job(job)
                account_deletion_gate.write_account_state(user_id, job_id, "completed")
            return {"ok": status in {"ready", "completed"}, "job_id": job_id, "status": status}
        if not re.fullmatch(r"deletion_[0-9a-f]{32}", job_id):
            raise HTTPException(status_code=404, detail="Deletion job not found")
        job_path = Path("data") / "account_deletions" / f"{job_id}.json"
        if not job_path.is_file():
            raise HTTPException(status_code=404, detail="Deletion job not found")
        job = json.loads(job_path.read_text(encoding="utf-8"))
        if job.get("status") == "completed":
            return {"ok": True, "job_id": job_id, "status": "completed"}
        if not job.get("user_id") or not isinstance(job.get("steps"), dict):
            raise HTTPException(status_code=409, detail="Deletion job cannot be retried")
        job["status"] = "in_progress"
        job.pop("last_error", None)
        _save_account_deletion_job(job)
        return await _process_account_deletion_job(job)
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Unable to retry account deletion %s", job_id)
        raise HTTPException(status_code=500, detail="Unable to retry account deletion")


@app.patch("/account")
def account_update(payload: dict, request: Request):
    try:
        user = _require_auth(request)
        # allow updating email and team info
        allowed = {"email"}
        if TEAM_FEATURES_ENABLED:
            allowed.update({"team_name", "team_members"})
        changed = False
        for k, v in payload.items():
            if k in allowed:
                user[k] = v
                changed = True
        if changed:
            p = _users_dir() / f"{user.get('id')}.json"
            p.write_text(json.dumps(user, indent=2, ensure_ascii=False), encoding="utf-8")
            _consent_audit("account_update", {"user_id": user.get("id"), "changes": {k: payload.get(k) for k in payload if k in allowed}})
        safe = {kk: vv for kk, vv in user.items() if kk not in ("pw_hash", "pw_salt")}
        if not TEAM_FEATURES_ENABLED:
            for key in ("team_name", "team_members", "team_roles", "team_owner"):
                safe.pop(key, None)
        return safe
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))



@app.post("/preview")
def preview_recipe(recipe: Recipe, request: Request, recipe_id: Optional[str] = None, n: Optional[int] = None):
    try:
        user = _recipe_auth_user(request)
        if recipe_id:
            _, stored_recipe, _ = _load_recipe_for_request(recipe_id, request)
            _require_recipe_sources_owned(stored_recipe.get("recipe") or {}, user)
        _require_recipe_sources_owned(
            recipe.model_dump() if hasattr(recipe, "model_dump") else recipe.dict(),
            user,
        )
        # Debug: log incoming recipe payload (truncated) and recipe_id
        try:
            raw = recipe.json() if hasattr(recipe, 'json') else str(recipe)
            logger.debug("INCOMING /preview payload (recipe_id=%s): %s", recipe_id, raw)
        except Exception:
            logger.debug("INCOMING /preview payload (recipe_id=%s): <unserializable recipe>", recipe_id)
        # validate source path early to provide clearer errors to the UI
        src = recipe.sources[0]["path"] if recipe.sources else None
        if not src:
            raise HTTPException(status_code=400, detail="Recipe missing source path")
        if not desktop_vault.exists(Path(src)):
            raise HTTPException(status_code=400, detail=f"Source path not found: {src}")
        # if UI sent empty cleaning_steps, attempt to fallback to last generated recipe for this source
        try:
            cs = None
            try:
                cs = recipe.cleaning_steps
            except Exception:
                try:
                    cs = recipe.get('cleaning_steps')
                except Exception:
                    cs = None
            if (cs is None) or (isinstance(cs, (list, tuple)) and len(cs) == 0):
                cached = app.state.generated_recipes_cache.get(src)
                if cached and isinstance(cached, dict) and cached.get('cleaning_steps'):
                    # convert cached dict to Recipe model if needed
                    try:
                        new_recipe = Recipe.model_validate(cached)
                    except Exception:
                        try:
                            new_recipe = Recipe.parse_obj(cached)
                        except Exception:
                            new_recipe = None
                    if new_recipe is not None:
                        recipe = new_recipe
        except Exception:
            pass
        _require_recipe_sources_owned(recipe, user)
        out = cleaner.preview_recipe(recipe, n=(n if n is not None else 5))
        # schema drift: compare expected columns from saved recipe (if provided)
        schema_warnings = []
        if recipe_id:
            stored = RECIPES_DIR / f"{recipe_id}.json"
            if desktop_vault.exists(stored):
                try:
                    data = _read_record(stored)
                    expected = set(data.get("expected_columns", []))
                    # profile current source
                    src = recipe.sources[0]["path"] if recipe.sources else None
                    if src:
                        profile = cleaner.profile(src)
                        current = set(profile.keys())
                        missing = expected - current
                        added = current - expected
                        if missing:
                            schema_warnings.append({"type": "missing_columns", "columns": list(missing)})
                        if added:
                            schema_warnings.append({"type": "new_columns", "columns": list(added)})
                except Exception:
                    pass
        return {"preview": out, "schema_warnings": schema_warnings}
    except Exception as e:
        traceback.print_exc()
        if isinstance(e, RuntimeError) and "Polars not installed" in str(e):
            raise HTTPException(status_code=500, detail=str(e))
        if isinstance(e, HTTPException):
            raise
        raise HTTPException(status_code=500, detail=str(e))
