"""Write a report of what is and is not working on this computer.

Run diagnose.bat. It writes diagnostic-report.txt next to the app; send
that file to whoever is helping you and it will usually say outright what
is wrong.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORT = ROOT / "diagnostic-report.txt"

lines: list = []


def say(text: str = "") -> None:
    lines.append(text)
    print(text)


def heading(text: str) -> None:
    say("")
    say(f"[{text}]")


def main() -> int:
    say("=" * 62)
    say("  Letter Archivist - diagnostic report")
    say("=" * 62)

    heading("this computer")
    say(f"  {platform.platform()}")
    say(f"  Python {sys.version.split()[0]} at {sys.executable}")
    say(f"  from the Microsoft Store: "
        f"{'yes' if 'WindowsApps' in sys.executable else 'no'}")

    heading("the app folder")
    say(f"  {ROOT}")
    onedrive = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer") or ""
    say(f"  OneDrive folder: {onedrive or '(none set)'}")
    inside = "onedrive" in str(ROOT).lower() or (
        onedrive and str(ROOT).lower().startswith(onedrive.lower()))
    say(f"  app is inside OneDrive: {'YES - this is a common cause' if inside else 'no'}")

    heading("can the app write here?")
    try:
        probe = ROOT / "write-test.tmp"
        probe.write_text("test", encoding="utf-8")
        probe.unlink()
        say("  writing a file: yes")
    except Exception as exc:
        say(f"  writing a file: NO -- {exc}")
    try:
        folder = ROOT / "folder-test.tmp"
        folder.mkdir(exist_ok=True)
        folder.rmdir()
        say("  creating a folder: yes")
    except Exception as exc:
        say(f"  creating a folder: NO -- {exc}")

    heading("can a private environment be made here?")
    target = ROOT / "venv-test.tmp"
    shutil.rmtree(target, ignore_errors=True)
    result = subprocess.run([sys.executable, "-m", "venv", str(target)],
                            capture_output=True, text=True)
    made = (target / ("Scripts/python.exe" if os.name == "nt" else "bin/python")).is_file()
    say(f"  in the app folder: {'yes' if made else 'NO'}")
    if not made:
        for line in ((result.stderr or "") + (result.stdout or "")).strip().splitlines():
            say(f"    {line}")
    shutil.rmtree(target, ignore_errors=True)

    # If it failed here, does it fail everywhere, or only in this folder?
    if not made:
        elsewhere = Path(tempfile.mkdtemp()) / "venv-test"
        result = subprocess.run([sys.executable, "-m", "venv", str(elsewhere)],
                                capture_output=True, text=True)
        ok = (elsewhere / ("Scripts/python.exe" if os.name == "nt" else "bin/python")).is_file()
        verdict = ("yes -- so it is this folder that is the problem, not Python"
                   if ok else "NO -- so it is Python itself, not the folder")
        say(f"  in a temporary folder: {verdict}")
        shutil.rmtree(elsewhere.parent, ignore_errors=True)

    heading("what setup recorded")
    record = ROOT / "python-command.txt"
    say(f"  python-command.txt: {record.read_text().strip() if record.is_file() else '(not written yet)'}")
    venv = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    say(f"  private environment: {'present' if venv.is_file() else 'none'}")

    heading("libraries the app needs")
    for module, label in [("flask", "Flask"), ("PIL", "Pillow"),
                          ("cv2", "OpenCV"), ("pytesseract", "pytesseract"),
                          ("reportlab", "ReportLab"), ("pillow_heif", "HEIC reader (optional)"),
                          ("anthropic", "handwriting support (optional)")]:
        probe = subprocess.run([sys.executable, "-c", f"import {module}"],
                               capture_output=True, text=True)
        say(f"  {label:28} {'installed' if probe.returncode == 0 else 'MISSING'}")

    heading("tesseract")
    found = shutil.which("tesseract")
    for guess in (r"C:\Program Files\Tesseract-OCR\tesseract.exe",
                  r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"):
        if not found and Path(guess).is_file():
            found = guess
    say(f"  {found or 'NOT FOUND -- typed pages cannot be read until it is installed'}")

    heading("what to do")
    say("  Send diagnostic-report.txt to whoever is helping you.")
    say("  If 'app is inside OneDrive' says YES, try moving the whole")
    say("  letter-archivist folder to C:\\letter-archivist first -- that")
    say("  alone fixes most setup problems.")
    say("")
    say("=" * 62)

    REPORT.write_text("\n".join(lines), encoding="utf-8")
    print()
    print(f"  Written to {REPORT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
