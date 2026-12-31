"""Build the optional Windows local-folder helper executable."""

import shutil
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT / "build" / "local-folder-helper"


def main() -> int:
    if sys.platform != "win32":
        raise SystemExit("The local folder helper build currently supports Windows only.")
    command = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", "falconbroom-local-helper",
        "--distpath", str(BUILD_DIR / "dist"),
        "--workpath", str(BUILD_DIR / "work"),
        "--specpath", str(BUILD_DIR),
        "--paths", str(ROOT),
        "--collect-all", "keyring",
        "--collect-submodules", "keyring.backends",
        "--hidden-import", "keyring.backends.Windows",
        "--hidden-import", "tkinter",
        "--hidden-import", "tkinter.filedialog",
        str(ROOT / "scripts" / "local_folder_helper_entry.py"),
    ]
    subprocess.check_call(command, cwd=ROOT)
    output = ROOT / "dist" / "local-helper"
    output.mkdir(parents=True, exist_ok=True)
    built = BUILD_DIR / "dist" / "falconbroom-local-helper.exe"
    target = output / "falconbroom-local-helper.exe"
    shutil.copy2(built, target)
    print(f"Wrote {target} ({target.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
