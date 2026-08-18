"""SQLite metadata store.

Two tables:
  letters -- one row per letter (the thing that has a date and a sender)
  pages   -- one row per physical sheet/image belonging to a letter
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Iterator

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS letters (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    title           TEXT    NOT NULL DEFAULT '',
    date_sent       TEXT    NOT NULL DEFAULT '',   -- ISO 'YYYY-MM-DD', may be partial
    date_precision  TEXT    NOT NULL DEFAULT 'unknown', -- day|month|year|unknown
    date_display    TEXT    NOT NULL DEFAULT '',   -- what is written on the letter
    date_source     TEXT    NOT NULL DEFAULT '',   -- manual|detected
    date_basis      TEXT    NOT NULL DEFAULT '',   -- letter|postmark|envelope|inferred|other
    postmark        TEXT    NOT NULL DEFAULT '',   -- postmark as read off the envelope
    sender          TEXT    NOT NULL DEFAULT '',
    recipient       TEXT    NOT NULL DEFAULT '',
    place           TEXT    NOT NULL DEFAULT '',
    notes           TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS pages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    letter_id       INTEGER NOT NULL REFERENCES letters(id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL DEFAULT 1,
    original_file   TEXT    NOT NULL,
    processed_file  TEXT    NOT NULL DEFAULT '',
    thumb_file      TEXT    NOT NULL DEFAULT '',
    width           INTEGER NOT NULL DEFAULT 0,
    height          INTEGER NOT NULL DEFAULT 0,
    ocr_text        TEXT    NOT NULL DEFAULT '',
    ocr_engine      TEXT    NOT NULL DEFAULT '',
    ocr_confidence  REAL    NOT NULL DEFAULT 0,
    ocr_words       TEXT    NOT NULL DEFAULT '',   -- JSON word boxes, for the searchable layer
    ocr_status      TEXT    NOT NULL DEFAULT 'pending', -- pending|ok|low_confidence|failed|manual
    kind            TEXT    NOT NULL DEFAULT 'sheet',   -- sheet|envelope|enclosure
    reviewed        INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_pages_letter ON pages(letter_id, seq);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    db_path = config.paths()["db"]
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def cursor() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# Columns added after the first release. Archives made with an earlier
# version are upgraded in place the next time the app starts.
LATER_COLUMNS = {
    "letters": [("date_basis", "TEXT NOT NULL DEFAULT ''"),
                ("postmark", "TEXT NOT NULL DEFAULT ''")],
    "pages": [("kind", "TEXT NOT NULL DEFAULT 'sheet'")],
}


def init_db() -> None:
    with cursor() as conn:
        conn.executescript(SCHEMA)
        for table, columns in LATER_COLUMNS.items():
            existing = {row["name"] for row in
                        conn.execute(f"PRAGMA table_info({table})").fetchall()}
            for name, definition in columns:
                if name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


# --------------------------------------------------------------------------
# Letters
# --------------------------------------------------------------------------

def create_letter(**fields) -> int:
    stamp = now()
    fields.setdefault("title", "")
    with cursor() as conn:
        cur = conn.execute(
            """INSERT INTO letters
               (title, date_sent, date_precision, date_display, date_source,
                date_basis, postmark, sender, recipient, place, notes,
                created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                fields.get("title", ""),
                fields.get("date_sent", ""),
                fields.get("date_precision", "unknown"),
                fields.get("date_display", ""),
                fields.get("date_source", ""),
                fields.get("date_basis", ""),
                fields.get("postmark", ""),
                fields.get("sender", ""),
                fields.get("recipient", ""),
                fields.get("place", ""),
                fields.get("notes", ""),
                stamp,
                stamp,
            ),
        )
        return int(cur.lastrowid)


def update_letter(letter_id: int, **fields) -> None:
    allowed = {
        "title", "date_sent", "date_precision", "date_display", "date_source",
        "date_basis", "postmark", "sender", "recipient", "place", "notes",
    }
    sets, values = [], []
    for key, value in fields.items():
        if key in allowed:
            sets.append(f"{key} = ?")
            values.append(value)
    if not sets:
        return
    sets.append("updated_at = ?")
    values.extend([now(), letter_id])
    with cursor() as conn:
        conn.execute(f"UPDATE letters SET {', '.join(sets)} WHERE id = ?", values)


def delete_letter(letter_id: int) -> None:
    with cursor() as conn:
        conn.execute("DELETE FROM pages WHERE letter_id = ?", (letter_id,))
        conn.execute("DELETE FROM letters WHERE id = ?", (letter_id,))


def get_letter(letter_id: int):
    with cursor() as conn:
        return conn.execute("SELECT * FROM letters WHERE id = ?", (letter_id,)).fetchone()


def sort_key(row) -> tuple:
    """Chronological order; undated letters fall to the end, in id order."""
    date_sent = (row["date_sent"] or "").strip()
    if not date_sent:
        return (1, "9999-99-99", row["id"])
    return (0, date_sent.ljust(10, "0"), row["id"])


def all_letters(order: str = "date") -> list:
    with cursor() as conn:
        rows = conn.execute("SELECT * FROM letters").fetchall()
    rows = list(rows)
    if order == "date":
        rows.sort(key=sort_key)
    else:
        rows.sort(key=lambda r: r["id"])
    return rows


# --------------------------------------------------------------------------
# Pages
# --------------------------------------------------------------------------

def add_page(letter_id: int, original_file: str, **fields) -> int:
    stamp = now()
    with cursor() as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) AS m FROM pages WHERE letter_id = ?",
            (letter_id,),
        ).fetchone()
        seq = fields.get("seq") or (row["m"] + 1)
        cur = conn.execute(
            """INSERT INTO pages
               (letter_id, seq, original_file, processed_file, thumb_file,
                width, height, kind, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                letter_id, seq, original_file,
                fields.get("processed_file", ""),
                fields.get("thumb_file", ""),
                fields.get("width", 0),
                fields.get("height", 0),
                fields.get("kind", "sheet"),
                stamp, stamp,
            ),
        )
        return int(cur.lastrowid)


def update_page(page_id: int, **fields) -> None:
    allowed = {
        "seq", "processed_file", "thumb_file", "width", "height", "ocr_text",
        "ocr_engine", "ocr_confidence", "ocr_words", "ocr_status", "reviewed",
        "letter_id", "kind",
    }
    sets, values = [], []
    for key, value in fields.items():
        if key in allowed:
            sets.append(f"{key} = ?")
            values.append(value)
    if not sets:
        return
    sets.append("updated_at = ?")
    values.extend([now(), page_id])
    with cursor() as conn:
        conn.execute(f"UPDATE pages SET {', '.join(sets)} WHERE id = ?", values)


def delete_page(page_id: int) -> None:
    with cursor() as conn:
        conn.execute("DELETE FROM pages WHERE id = ?", (page_id,))


def get_page(page_id: int):
    with cursor() as conn:
        return conn.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone()


def pages_for(letter_id: int) -> list:
    with cursor() as conn:
        return list(conn.execute(
            "SELECT * FROM pages WHERE letter_id = ? ORDER BY seq, id", (letter_id,)
        ).fetchall())


def all_pages() -> list:
    with cursor() as conn:
        return list(conn.execute("SELECT * FROM pages ORDER BY letter_id, seq").fetchall())


def resequence(letter_id: int, ordered_page_ids: list) -> None:
    with cursor() as conn:
        for index, page_id in enumerate(ordered_page_ids, start=1):
            conn.execute(
                "UPDATE pages SET seq = ?, updated_at = ? WHERE id = ? AND letter_id = ?",
                (index, now(), page_id, letter_id),
            )


def stats() -> dict:
    with cursor() as conn:
        letters = conn.execute("SELECT COUNT(*) AS c FROM letters").fetchone()["c"]
        pages = conn.execute("SELECT COUNT(*) AS c FROM pages").fetchone()["c"]
        pending = conn.execute(
            "SELECT COUNT(*) AS c FROM pages WHERE ocr_status IN ('pending','failed')"
        ).fetchone()["c"]
        low = conn.execute(
            "SELECT COUNT(*) AS c FROM pages WHERE ocr_status = 'low_confidence' AND reviewed = 0"
        ).fetchone()["c"]
        undated = conn.execute(
            "SELECT COUNT(*) AS c FROM letters WHERE date_sent = ''"
        ).fetchone()["c"]
    return {
        "letters": letters, "pages": pages,
        "ocr_pending": pending, "needs_review": low, "undated": undated,
    }
