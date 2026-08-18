"""Reading dates off the letters themselves.

The dateline on a letter is usually in the first few lines, so the parser
weights early lines heavily. It returns candidates rather than picking one,
because the archivist should always confirm -- a letter that quotes another
date in the body would otherwise be filed wrongly.
"""

from __future__ import annotations

import re
from datetime import date

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "febuary": 2,
    "mar": 3, "march": 3, "apr": 4, "april": 4, "may": 5,
    "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9, "oct": 10, "october": 10,
    "nov": 11, "november": 11, "dec": 12, "december": 12,
}
MONTH_NAMES = ["", "January", "February", "March", "April", "May", "June",
               "July", "August", "September", "October", "November", "December"]

MONTH_PATTERN = "|".join(sorted(MONTHS, key=len, reverse=True))
ORDINAL = r"(?:st|nd|rd|th)?"

PATTERNS = [
    # 12 March 1944  /  12th Mar. 1944
    (re.compile(rf"\b(\d{{1,2}}){ORDINAL}\s+({MONTH_PATTERN})\.?,?\s+(\d{{4}})\b", re.I),
     ("day", "month", "year"), "day"),
    # March 12, 1944  /  Mar 12 1944
    (re.compile(rf"\b({MONTH_PATTERN})\.?\s+(\d{{1,2}}){ORDINAL},?\s+(\d{{4}})\b", re.I),
     ("month", "day", "year"), "day"),
    # 3/12/44  /  3-12-1944   (assumed month/day/year, US convention)
    (re.compile(r"\b(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})\b"),
     ("month", "day", "year"), "day"),
    # March 1944
    (re.compile(rf"\b({MONTH_PATTERN})\.?,?\s+(\d{{4}})\b", re.I),
     ("month", "year"), "month"),
]

YEAR_ONLY = re.compile(r"\b(1[6-9]\d{2}|20[0-2]\d)\b")


def _expand_year(raw: str) -> int | None:
    value = int(raw)
    if value >= 1000:
        return value if 1600 <= value <= date.today().year else None
    # Two-digit year: family letters are overwhelmingly 20th century.
    return 1900 + value if value >= 20 else 2000 + value


def _build(parts: dict, precision: str):
    year = parts.get("year")
    if year is None:
        return None
    month = parts.get("month", 1)
    day = parts.get("day", 1)
    if not 1 <= month <= 12:
        return None
    if not 1 <= day <= 31:
        return None
    try:
        date(year, month, day)
    except ValueError:
        return None
    return {
        "iso": f"{year:04d}-{month:02d}-{day:02d}",
        "precision": precision,
        "year": year, "month": month, "day": day,
    }


def find_candidates(text: str, max_results: int = 6) -> list[dict]:
    """Return date candidates, best first."""
    lines = [line for line in (text or "").splitlines()]
    found: list[dict] = []
    seen: set[str] = set()

    for line_number, line in enumerate(lines[:60]):
        for pattern, order, precision in PATTERNS:
            for match in pattern.finditer(line):
                parts: dict = {}
                ok = True
                for field, raw in zip(order, match.groups()):
                    if field == "year":
                        year = _expand_year(raw)
                        if year is None:
                            ok = False
                            break
                        parts["year"] = year
                    elif field == "month":
                        parts["month"] = (MONTHS.get(raw.lower().rstrip("."))
                                          if not raw.isdigit() else int(raw))
                        if not parts["month"]:
                            ok = False
                            break
                    else:
                        parts["day"] = int(raw)
                if not ok:
                    continue
                built = _build(parts, precision)
                if not built or built["iso"] in seen:
                    continue
                seen.add(built["iso"])
                built["text"] = match.group(0).strip()
                # Datelines sit at the top of the page; later matches are more
                # likely to be a date mentioned inside the letter's body.
                built["score"] = 100 - line_number * 3 - (0 if precision == "day" else 10)
                found.append(built)

    if not found:
        for line_number, line in enumerate(lines[:20]):
            match = YEAR_ONLY.search(line)
            if match:
                built = _build({"year": int(match.group(1))}, "year")
                if built:
                    built["text"] = match.group(0)
                    built["score"] = 40 - line_number
                    found.append(built)
                    break

    found.sort(key=lambda candidate: -candidate["score"])
    return found[:max_results]


def best_guess(text: str):
    candidates = find_candidates(text)
    return candidates[0] if candidates else None


ISO_DAY = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
ISO_MONTH = re.compile(r"^(\d{4})[-/](\d{1,2})$")
ISO_YEAR = re.compile(r"^(\d{4})$")


def parse_typed(text: str):
    """Read a date a person typed, in whatever form came naturally.

    Accepts '1944-03-12', '12 March 1944', 'Mar 12 1944', '3/12/44',
    'March 1944', '1944'. Returns None if nothing sensible is in there,
    so the caller can leave the letter undated rather than invent a date.
    """
    text = (text or "").strip()
    if not text:
        return None

    match = ISO_DAY.match(text)
    if match:
        return _build({"year": int(match.group(1)), "month": int(match.group(2)),
                       "day": int(match.group(3))}, "day")
    match = ISO_MONTH.match(text)
    if match:
        return _build({"year": int(match.group(1)), "month": int(match.group(2))},
                      "month")
    match = ISO_YEAR.match(text)
    if match:
        year = int(match.group(1))
        if 1600 <= year <= date.today().year:
            return _build({"year": year}, "year")
        return None

    candidates = find_candidates(text, max_results=1)
    return candidates[0] if candidates else None


# Where a date came from. This is provenance, and it gets printed in the
# finished volume, because "we know" and "we worked it out" are different
# claims and a future reader deserves to be told which one they are reading.
BASIS_CHOICES = [
    ("letter", "Written on the letter"),
    ("postmark", "Postmark on the envelope"),
    ("envelope", "Written on the envelope"),
    ("inferred", "Worked out from the contents"),
    ("other", "Another source (see the note)"),
]
BASIS_LABELS = dict(BASIS_CHOICES)

# Short forms, for the badge on the library list where space is tight.
BASIS_SHORT = {"letter": "from the letter", "postmark": "postmark",
               "envelope": "envelope", "inferred": "inferred",
               "other": "other source"}

BASIS_PRINTED = {
    "letter": "Dated from the letter",
    "postmark": "Dated from the postmark",
    "envelope": "Dated from the envelope",
    "inferred": "Date inferred",
    "other": "Date from another source",
}


def basis_note(basis: str, postmark: str = "") -> str:
    """The provenance line printed under a letter's heading."""
    basis = (basis or "").strip()
    postmark = (postmark or "").strip()
    if not basis and not postmark:
        return ""
    note = BASIS_PRINTED.get(basis, "")
    if postmark:
        note = f"{note or 'Postmark'}: {postmark}" if basis in ("postmark", "") \
            else f"{note}. Postmark: {postmark}"
    return note


def format_display(iso: str, precision: str) -> str:
    """'1944-03-12','day' -> '12 March 1944'."""
    if not iso:
        return "Undated"
    try:
        year, month, day = (int(part) for part in iso.split("-"))
    except ValueError:
        return iso
    if precision == "year":
        return str(year)
    if precision == "month":
        return f"{MONTH_NAMES[month]} {year}"
    return f"{day} {MONTH_NAMES[month]} {year}"


def sort_label(iso: str, precision: str) -> str:
    return format_display(iso, precision) if iso else "Undated"
