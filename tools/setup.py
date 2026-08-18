"""Set the app up, and explain itself when it cannot.

Called by setup-windows.bat, which only has to find a working Python. All
the decisions live here, where they can be read and tested.

The one rule: never stop at a step that is optional. A private environment
is tidier, but the app runs perfectly well without one, so a machine that
cannot make one gets the libraries installed for the user account instead.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IS_WINDOWS = os.name == "nt"
VENV_DIR = ROOT / ".venv"
RECORD = ROOT / "python-command.txt"


def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")


def rule(text: str = "") -> None:
    print(f"  {'-' * 58}" if not text else f"  {text}")


def run(command: list, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(command, cwd=ROOT, text=True,
                          capture_output=capture)


def looks_like_onedrive(path: Path) -> bool:
    lowered = str(path).lower()
    if "onedrive" in lowered:
        return True
    synced = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer")
    if synced:
        try:
            path.relative_to(Path(synced))
            return True
        except ValueError:
            pass
    return False


def make_venv() -> Path | None:
    """Try for a private environment. Returns its Python, or None."""
    if venv_python(VENV_DIR).is_file():
        print("  A private Python environment is already here.")
        return venv_python(VENV_DIR)

    print("  Creating a private Python environment...")
    result = run([sys.executable, "-m", "venv", str(VENV_DIR)], capture=True)
    if venv_python(VENV_DIR).is_file():
        print("  Done.")
        return venv_python(VENV_DIR)

    print()
    rule()
    print("   A private environment could not be created in this folder.")
    print("   This is not fatal. The libraries will be installed for your")
    print("   user account instead, which works just as well.")
    print()
    print("   What Python said:")
    for line in ((result.stderr or "") + (result.stdout or "")).strip().splitlines():
        print(f"     {line}")
    print()
    if looks_like_onedrive(ROOT):
        print("   This folder is inside OneDrive, which is the usual cause.")
        print("   If anything else misbehaves later, move the whole")
        print("   letter-archivist folder to C:\\letter-archivist and run")
        print("   this setup again.")
    elif "WindowsApps" in sys.executable:
        print("   Your Python came from the Microsoft Store, which is the")
        print("   usual cause. Installing Python from python.org instead")
        print("   would clear it up, but is not required.")
    rule()
    print()
    shutil.rmtree(VENV_DIR, ignore_errors=True)
    return None


def pip_install(python: Path | str, arguments: list, user: bool) -> bool:
    """Install, retrying without --user if this machine refuses it."""
    attempts = [["--user"] + arguments, arguments] if user else [arguments]
    for index, attempt in enumerate(attempts):
        result = run([str(python), "-m", "pip", "install"] + attempt)
        if result.returncode == 0:
            return True
        if index + 1 < len(attempts):
            print("  That did not work; trying without --user...")
    return False


def ensure_pip(python: Path | str) -> None:
    if run([str(python), "-m", "pip", "--version"], capture=True).returncode != 0:
        print("  pip is missing; installing it...")
        run([str(python), "-m", "ensurepip", "--default-pip"], capture=True)


def find_tesseract() -> str | None:
    found = shutil.which("tesseract")
    if found:
        return found
    for guess in (r"C:\Program Files\Tesseract-OCR\tesseract.exe",
                  r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"):
        if Path(guess).is_file():
            return guess
    return None


def main() -> int:
    print()
    print("  " + "=" * 58)
    print("    Letter Archivist - one-time setup")
    print("  " + "=" * 58)
    print()
    print(f"  Python  {sys.version.split()[0]}")
    print(f"  at      {sys.executable}")
    print(f"  Folder  {ROOT}")
    print()

    interpreter = make_venv()
    user_install = interpreter is None
    if interpreter is None:
        interpreter = sys.executable

    ensure_pip(interpreter)

    print("  Installing the libraries the app needs.")
    print("  This takes a few minutes the first time...")
    print()
    pip_install(interpreter, ["--upgrade", "pip", "--quiet"], user_install)
    if not pip_install(interpreter, ["-r", str(ROOT / "requirements.txt")],
                       user_install):
        print()
        rule()
        print("   The libraries could not be installed. The messages above")
        print("   say why. The usual causes:")
        print()
        print("     * no internet connection, or a firewall blocking pip")
        print("     * this folder is inside OneDrive -- move the whole")
        print("       letter-archivist folder to C:\\letter-archivist and")
        print("       run this setup again")
        print()
        print("   diagnose.bat writes a report that says which.")
        rule()
        return 1

    # Extras. Each is genuinely optional, so a failure here is reported
    # and then stepped over -- it must never stop setup.
    print()
    print("  Adding optional extras...")
    missing = []
    if not pip_install(interpreter, ["pillow-heif"], user_install):
        missing.append("reading iPhone .HEIC photos directly "
                       "(set your phone to Most Compatible instead)")
    if missing:
        print()
        for item in missing:
            print(f"  Could not install: {item}")
        print("  Everything else works. Carrying on.")

    RECORD.write_text(f'"{interpreter}"\n' if " " in str(interpreter)
                      else f"{interpreter}\n", encoding="utf-8")

    print()
    answer = input("  Install handwriting recognition support "
                   "(needs an Anthropic API key later)? [y/N] ").strip().lower()
    if answer.startswith("y"):
        if not pip_install(interpreter, ["anthropic"], user_install):
            print("  That did not install. The rest of the app is unaffected;")
            print("  you can type handwritten letters in yourself, or try")
            print("  again later by running setup again.")

    print()
    tesseract = find_tesseract()
    if tesseract:
        print(f"  Tesseract found at {tesseract} - typed pages can be read.")
    else:
        rule()
        print("   Tesseract is NOT installed yet.")
        print("   Typed pages cannot be read until you install it.")
        print()
        print("   Get the Windows installer from:")
        print("     https://github.com/UB-Mannheim/tesseract/wiki")
        print("   Accept the default install folder, then run setup again.")
        rule()

    # Prove the app can actually start before saying setup worked.
    print()
    print("  Checking that everything imports...")
    check = run([str(interpreter), "-c",
                 "import flask, PIL, cv2, pytesseract, reportlab; print('ok')"],
                capture=True)
    if check.returncode != 0:
        rule()
        print("   The libraries installed but could not be loaded:")
        for line in (check.stderr or "").strip().splitlines()[-4:]:
            print(f"     {line}")
        print("   Run diagnose.bat and send the report.")
        rule()
        return 1
    print("  Everything is in place.")

    print()
    print("  " + "=" * 58)
    print("   Setup finished.")
    print("   Start the app with Start-Letter-Archivist.bat")
    if user_install:
        print()
        print("   (Installed for your user account rather than a private")
        print("    environment. Nothing else changes.)")
    print("  " + "=" * 58)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
