# Building and packaging FalconBroom

See [Development](development.md) for prerequisites. The following packaging instructions are retained from the previous README for reference. The named prepare/package scripts were not found in the current tracked tree; verify the build script locations and commands before using them. Do not treat these historical commands as tested build steps.


The repository includes helper scripts that prepare a bundled Python virtual environment and copy the Python app into `src-tauri` resources so the generated installer can run without a system Python.

Steps (recommended):

1. Prepare the bundled Python environment (creates `src-tauri/py` and `src-tauri/python_app`):

Windows (PowerShell):

```powershell
cd src-tauri/scripts
./prepare_python_env.ps1
```

macOS / Linux:

```bash
cd src-tauri/scripts
./prepare_python_env.sh
```

2. Build the Tauri installer (this will include the prepared `py` venv and `python_app` directory in the app bundle):

Windows:

```powershell
cd scripts
./package_windows.ps1
```

macOS / Linux:

```bash
cd scripts
./package_unix.sh
```

3. The built artifacts and installers appear under `src-tauri/target` (platform-specific subfolders).

Notes and caveats:
 - The packaging scripts create a virtualenv and install Python dependencies into it. The resulting installer includes that venv and the `fbroom` Python package directory so the app can run without a system Python.
 - This approach increases installer size (bundling a Python venv). Test installers on target platforms to ensure paths and file permissions are correct.
 - For maximum portability you can consider shipping a small native runtime (reimplementing the runtime in Rust) instead of bundling Python.
