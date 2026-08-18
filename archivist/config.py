"""Configuration and paths for Letter Archivist.

Everything the archive contains -- original images, cleaned images, the
metadata database and the generated PDFs -- lives inside one folder so the
whole archive can be copied to a backup drive as a single unit.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
SETTINGS_FILE = APP_DIR / "settings.json"

DEFAULT_SETTINGS = {
    # Where the archive lives. Empty string means "use the default location".
    "archive_dir": "",
    # Full path to tesseract.exe. Empty means "find it automatically".
    "tesseract_path": "",
    # Optional Anthropic API key, used only for handwriting recognition.
    "anthropic_api_key": "",
    "anthropic_model": "claude-sonnet-4-5",
    # Shown on the title page of the generated PDF.
    "collection_title": "Family Letters",
    "collection_subtitle": "",
    "compiled_by": "",
    # Confidence below this (0-100) means Tesseract probably could not read it,
    # which usually means the page is handwritten.
    "handwriting_confidence_threshold": 70,
}


def usable(path: Path) -> bool:
    """Can the archive actually live here?

    Existing is not enough. On Windows, Documents is often redirected into
    OneDrive, which leaves a folder that answers yes to "are you there?"
    and then refuses to have anything written inside it. The only honest
    test is to create the folder and write a file.
    """
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def candidate_archive_dirs() -> list:
    """Where the archive could go, best first.

    The ordering is deliberate. A plain local folder is preferred over
    anything inside OneDrive, because whether OneDrive is switched on,
    paused, or unlinked changes from one week to the next, and an archive
    of irreplaceable letters should not depend on that. Someone who wants
    their archive synced can say so in Settings, which is a decision worth
    making on purpose rather than inheriting by accident.
    """
    home = Path.home()
    candidates = [
        home / "Documents" / "LetterArchive",
        home / "LetterArchive",
    ]

    # Only if nothing plain works -- which happens when Documents has been
    # moved into OneDrive and the ordinary path is left pointing at nothing.
    onedrive = (os.environ.get("OneDrive")
                or os.environ.get("OneDriveConsumer")
                or os.environ.get("OneDriveCommercial"))
    if onedrive:
        candidates.append(Path(onedrive) / "Documents" / "LetterArchive")
        candidates.append(Path(onedrive) / "LetterArchive")

    candidates.append(APP_DIR / "LetterArchive")
    return candidates


def default_archive_dir() -> Path:
    """Pick somewhere that works, and remember the choice.

    Remembering matters: a folder that is picked afresh each time could
    move the day a drive is plugged in, and the archivist would find an
    empty library and think the letters had gone.
    """
    env = os.environ.get("LETTER_ARCHIVE_DIR")
    if env:
        return Path(env).expanduser()

    for candidate in candidate_archive_dirs():
        if usable(candidate):
            settings = load_settings()
            if not settings.get("archive_dir", "").strip():
                try:
                    save_settings({"archive_dir": str(candidate)})
                except OSError:
                    pass  # not fatal; it will be chosen the same way next time
            return candidate

    # Nothing worked, which should be impossible -- report the first choice
    # so the message names a path the person recognises.
    return candidate_archive_dirs()[0]


def load_settings() -> dict:
    settings = dict(DEFAULT_SETTINGS)
    if SETTINGS_FILE.is_file():
        try:
            settings.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            pass
    return settings


def save_settings(settings: dict) -> None:
    current = load_settings()
    current.update(settings)
    SETTINGS_FILE.write_text(
        json.dumps(current, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def archive_dir() -> Path:
    configured = load_settings().get("archive_dir", "").strip()
    if not configured:
        return default_archive_dir()

    path = Path(configured).expanduser()
    # An archive folder that is already there, and works, is the normal case.
    if path.is_dir() and usable(path):
        return path
    # Not there yet, but its parent is: the archivist has just named a new
    # folder in Settings, so make it.
    if path.parent.is_dir() and usable(path):
        return path

    # A folder the archivist chose deliberately, that is not there. Do NOT
    # quietly start a new archive somewhere else -- an empty library would
    # read as "my letters are gone" when the truth is a drive is unplugged.
    raise OSError(
        f"The archive folder is set to {path}, and it cannot be opened.\n"
        "If it is on a USB or network drive, plug it in and start the app "
        "again.\nTo choose a different folder, edit settings.json next to "
        "the app: set \"archive_dir\" to \"\" to go back to the default."
    )


def paths() -> dict:
    """Return every folder the app uses, creating them if needed."""
    root = archive_dir()
    tree = {
        "root": root,
        "originals": root / "originals",
        "processed": root / "processed",
        "thumbs": root / "thumbnails",
        "output": root / "output",
        "db": root / "archive.db",
    }
    for key, value in tree.items():
        if key != "db":
            value.mkdir(parents=True, exist_ok=True)
    return tree
