# FalconBroom development

These instructions concern development from source, not installation of the released Windows beta. Run shell commands from the repository root unless a command changes directories.

## Architecture

- Backend API: `fbroom/main.py` (FastAPI)
- Core engine: `fbroom/engine.py`
- Recipe models: `fbroom/recipe_schema.py`
- CLI: `fbroom/cli.py`
- Design notes: `design.md`
- Dependencies: `requirements.txt`

## Local development

Development notes for Tauri:

- The backend listens on a HTTP port. For Tauri development use a dedicated dev port (3005) to avoid conflicts with other apps. The backend can be started with:

```bash
python -m uvicorn fbroom.main:app --reload --port 3005
```

- The Tauri frontend should be configured during dev to call `http://127.0.0.1:3005` for API requests.

## Quick test and helper scripts

Example quick test:
1. Start backend:

```bash
python -m uvicorn fbroom.main:app --reload --port 3009
```

Alternative runner and helper scripts

If running via the `uvicorn` CLI fails to bind on your machine, use the programmatic entrypoint added for development (it respects the `PORT` environment variable). The repo also includes two helper PowerShell scripts under `scripts/`:

- `scripts/run_dev.ps1` — runs the backend in development mode (hot reload) on port `3009` (dev-only features).
- `scripts/run_prod.ps1` — runs the backend in production-like mode (programmatic runner) on port `3010`.

Usage (PowerShell):

```powershell
# Development (dev-only features, hot reload)
.\scripts\run_dev.ps1

# Production-like (no reload, programmatic runner)
.\scripts\run_prod.ps1
```

If the default dev port `3009` is already in use on your system, change the `PORT` env var in the script or pass a different port explicitly (for example `3010`).

Running the packaged Tauri app against a specific backend port

When launching the packaged native app you can point it at a backend running on a non-default port by setting the `FALCONBROOM_BACKEND_URL` environment variable before starting the native executable. Example (PowerShell):

```powershell
$env:FALCONBROOM_BACKEND_URL='http://127.0.0.1:3010'
$env:RUST_LOG='debug'
.\src-tauri\target\release\falconbroom-tauri.exe 2>&1 | Tee-Object tauri_run.log
```

This is useful when `3009` is unavailable or you prefer to run the backend on a different port for testing.

2. Start frontend (in another terminal):

```bash
cd frontend
npm install
npm run dev
```

3. Open the Vite UI at `http://127.0.0.1:5174` (or run the Tauri app which points to that dev path). Use the file picker or enter `samples/demo/customers.csv`, click `Suggest` to populate the recipe editor, then `Preview` and `Apply`.

## Tauri development and prerequisites

Prerequisites:
- Rust toolchain (`rustup` + `cargo`) installed
- Node.js + npm installed
- Python 3.11 recommended (install from https://python.org). Newer Python versions such as 3.14 may not yet have prebuilt wheels for some native dependencies used by this project (e.g., `duckdb`, `polars`). The build and packaging scripts assume Python 3.11 or a compatible system Python is available in PATH.

Note: if you already have Python 3.11 installed you can create a venv and install dependencies:

Windows (PowerShell):

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip setuptools wheel
python -m pip install -r requirements.txt
```

macOS / Linux:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip setuptools wheel
python -m pip install -r requirements.txt
```

To run the Tauri app in dev mode (it will spawn the Python backend automatically):

```powershell
# from repo root
cd frontend
npm install
npm run build   # build the frontend assets

# run the Tauri app from the correct project folder
cd ..\src-tauri
cargo tauri dev
```

Or from `frontend`, use the helper script:

```powershell
npm run tauri:dev
```

For desktop security and release notes, see [Security](security.md). For packaging, see [Building](building.md).
