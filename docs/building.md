# Building the Windows desktop app

These are source-build steps, not instructions for installing the published
beta. The [release workflow](../.github/workflows/release.yml) is the
reference for its build environment. Install Rust, the Tauri 2 CLI, Node.js
and Python build dependencies first; the release workflow uses Python 3.12
and Node.js 20. Configure the intended public Supabase project settings without
putting service-role credentials in the client.

From the repository root in PowerShell:

```powershell
python -m pip install -r requirements.txt -r requirements-build.txt
python scripts\build_sidecar.py
Set-Location frontend
npm ci
Set-Location ..\src-tauri
cargo tauri build --bundles nsis
```

The sidecar script builds a one-file PyInstaller backend and copies it to
`src-tauri/binaries` with the target triple. The Tauri configuration bundles
that sidecar and runs the frontend build. The NSIS installer is written under
`src-tauri/target/release/bundle/nsis`. Rebuild the sidecar after backend
changes; changing source files alone does not update an existing installer.
The installer also embeds the current frontend and privacy notice; rebuild it
after changes to either. The build alone does not create a checksum file.

After building, generate a fresh checksum for the exact installer being
distributed (change the filename if the version differs):

```powershell
Set-Location target\release\bundle\nsis
$installer = 'FalconBroom_0.1.2_x64-setup.exe'
$hash = (Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash.ToLowerInvariant()
"$hash  $installer" | Set-Content -Encoding ascii SHA256SUMS.txt
```

This assumes the current directory is `src-tauri` after the build command.
Regenerate the checksum whenever the installer is rebuilt.

These commands have not been verified as a complete installer build on every
machine. Test installation, account isolation, vault recovery, workflows,
notifications and uninstall on a clean Windows system before distribution.
For browser builds and browser/helper parity checks, follow the
[browser testing guide](browser-testing.md) and test with a separate
non-production account. The Windows local-folder helper is packaged and
released separately from the desktop installer; helper changes require testing
and a matching helper release.
Review the [release checklist](../RELEASE_CHECKLIST.md) and
[security notes](security.md). A checksum does not authenticate the publisher;
the release workflow described here does not configure installer code signing.
