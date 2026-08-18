"""Builds the finished archive PDF.

Layout
------
    Title page
    How to read this volume
    Contents (every letter, chronological, with links)
    PART ONE  -- transcriptions, plain readable text
    PART TWO  -- the photographed originals, one sheet per page

Every transcription carries a citation to the plate and page where its
images sit, and every image page carries a citation back to its
transcription. Both directions are clickable, so a reader who doubts a
word can jump straight to the original and back.

The image pages also get an invisible text layer positioned over the
handwriting, so Ctrl+F finds words in the scans themselves, not only in
the transcription section.

Page numbers are assigned by laying the document out repeatedly until the
numbers stop moving -- a citation that says "page 88" changes nothing
about where page 88 falls, so this settles in two or three passes.
"""

from __future__ import annotations

import json
from pathlib import Path

from reportlab.lib.colors import Color, HexColor
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as pdfcanvas

from . import config, dates, db

PAGE_WIDTH, PAGE_HEIGHT = LETTER
MARGIN = 58
CONTENT_WIDTH = PAGE_WIDTH - 2 * MARGIN

INK = HexColor("#1a1a1a")
MUTED = HexColor("#6b6560")
RULE = HexColor("#c9c2b8")
LINK = HexColor("#4a5f7a")

BODY_SIZE = 11.0
BODY_LEADING = 15.5

FONT_CANDIDATES = {
    "serif": [
        ("ArchiveSerif", [r"C:\Windows\Fonts\georgia.ttf", r"C:\Windows\Fonts\times.ttf",
                          "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
                          "/Library/Fonts/Georgia.ttf", "/System/Library/Fonts/Supplemental/Times New Roman.ttf"]),
    ],
    "serif_bold": [
        ("ArchiveSerif-Bold", [r"C:\Windows\Fonts\georgiab.ttf", r"C:\Windows\Fonts\timesbd.ttf",
                               "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
                               "/Library/Fonts/Georgia Bold.ttf",
                               "/System/Library/Fonts/Supplemental/Times New Roman Bold.ttf"]),
    ],
    "serif_italic": [
        ("ArchiveSerif-Italic", [r"C:\Windows\Fonts\georgiai.ttf", r"C:\Windows\Fonts\timesi.ttf",
                                 "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Italic.ttf",
                                 "/Library/Fonts/Georgia Italic.ttf",
                                 "/System/Library/Fonts/Supplemental/Times New Roman Italic.ttf"]),
    ],
    "sans": [
        ("ArchiveSans", [r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf",
                         "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                         "/Library/Fonts/Arial.ttf",
                         "/System/Library/Fonts/Supplemental/Arial.ttf"]),
    ],
}
FALLBACK = {"serif": "Times-Roman", "serif_bold": "Times-Bold",
            "serif_italic": "Times-Italic", "sans": "Helvetica"}


_UNICODE_OK = False


def _register_fonts() -> dict:
    """Use a real system font where one exists; fall back to the PDF built-ins."""
    global _UNICODE_OK
    resolved = {}
    for role, options in FONT_CANDIDATES.items():
        resolved[role] = FALLBACK[role]
        for name, candidate_paths in options:
            for candidate in candidate_paths:
                try:
                    if Path(candidate).is_file():
                        pdfmetrics.registerFont(TTFont(name, candidate))
                        resolved[role] = name
                        break
                except Exception:
                    continue
            if resolved[role] != FALLBACK[role]:
                break
    # Embedded TrueType fonts carry the whole alphabet the letters might need.
    # The PDF built-ins only reach as far as Latin-1, so accents and arrows
    # have to be transliterated in that case.
    _UNICODE_OK = all(resolved[role] != FALLBACK[role] for role in resolved)
    return resolved


def _clean(text: str) -> str:
    """Make text safe for whichever font we ended up with."""
    if not text:
        return ""
    text = text.replace("\u00a0", " ").replace("\u00ad", "")
    if _UNICODE_OK:
        return "".join(character for character in text
                       if character == "\n" or character >= " ")
    swaps = {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
             "\u2013": "-", "\u2014": "--", "\u2026": "...", "\u2192": "->",
             "\ufb01": "fi", "\ufb02": "fl", "\u2032": "'", "\u00b7": "-"}
    for bad, good in swaps.items():
        text = text.replace(bad, good)
    return text.encode("latin-1", "replace").decode("latin-1")


class Builder:
    def __init__(self, letters, pages_by_letter, settings, fonts):
        self.letters = letters
        self.pages_by_letter = pages_by_letter
        self.settings = settings
        self.fonts = fonts
        self.folders = config.paths()

    # -- low level ---------------------------------------------------------

    def _start(self, path: Path):
        self.canvas = pdfcanvas.Canvas(str(path), pagesize=LETTER)
        self.canvas.setTitle(self.settings.get("collection_title") or "Family Letters")
        author = self.settings.get("compiled_by", "")
        if author:
            self.canvas.setAuthor(author)
        self.canvas.setSubject("Digitised family correspondence with transcriptions")
        self.canvas.setCreator("Letter Archivist")
        self.page_no = 1
        self.found = {"transcript": {}, "plate_start": {}, "plate_pages": {},
                      "contents_page": 1, "part_one": 1, "part_two": 1}

    def _new_page(self):
        self._footer()
        self.canvas.showPage()
        self.page_no += 1

    def _footer(self, show_number: bool = True):
        if not show_number or self.page_no == 1:
            return
        self.canvas.setFont(self.fonts["sans"], 8.5)
        self.canvas.setFillColor(MUTED)
        self.canvas.drawCentredString(PAGE_WIDTH / 2, MARGIN - 26, str(self.page_no))

    def _link(self, x, y, width, height, destination):
        self.canvas.linkAbsolute("", destination, (x, y - 2, x + width, y + height),
                                 Border="[0 0 0]")

    def _cite(self, x, y, text, destination, size=9.5, font=None):
        """Draw a small clickable citation and return its width."""
        font = font or self.fonts["sans"]
        self.canvas.setFont(font, size)
        self.canvas.setFillColor(LINK)
        self.canvas.drawString(x, y, _clean(text))
        width = self.canvas.stringWidth(_clean(text), font, size)
        self.canvas.setStrokeColor(LINK)
        self.canvas.setLineWidth(0.4)
        self.canvas.line(x, y - 1.6, x + width, y - 1.6)
        self._link(x, y, width, size, destination)
        self.canvas.setFillColor(INK)
        return width

    def _rule(self, y, width=None, colour=RULE):
        self.canvas.setStrokeColor(colour)
        self.canvas.setLineWidth(0.6)
        self.canvas.line(MARGIN, y, MARGIN + (width or CONTENT_WIDTH), y)

    # -- reference helpers -------------------------------------------------

    def ref_page(self, kind: str, letter_id: int) -> int:
        return self.refs.get(kind, {}).get(letter_id, 0)

    @staticmethod
    def _page_label(number: int) -> str:
        return f"page {number}" if number else "page \u2014"

    @staticmethod
    def _value(row, column: str, default: str = "") -> str:
        """Read a column that may be missing from an older archive."""
        try:
            value = row[column]
        except (KeyError, IndexError):
            return default
        return default if value is None else value

    @classmethod
    def _kind_label(cls, page, sheet_number: int, total: int) -> str:
        kind = cls._value(page, "kind", "sheet")
        if kind == "envelope":
            return "envelope"
        if kind == "enclosure":
            return "enclosure"
        return f"sheet {sheet_number} of {total}" if total > 1 else "sheet"

    # -- sections ----------------------------------------------------------

    def _title_page(self):
        title = _clean(self.settings.get("collection_title") or "Family Letters")
        subtitle = _clean(self.settings.get("collection_subtitle", ""))
        compiled = _clean(self.settings.get("compiled_by", ""))

        self.canvas.setFillColor(INK)
        size = 30 if len(title) < 34 else 23
        lines = simpleSplit(title, self.fonts["serif"], size, CONTENT_WIDTH - 40)
        y = PAGE_HEIGHT - 250
        for line in lines:
            self.canvas.setFont(self.fonts["serif"], size)
            self.canvas.drawCentredString(PAGE_WIDTH / 2, y, line)
            y -= size + 8

        y -= 10
        self.canvas.setStrokeColor(RULE)
        self.canvas.setLineWidth(0.8)
        self.canvas.line(PAGE_WIDTH / 2 - 70, y, PAGE_WIDTH / 2 + 70, y)
        y -= 34

        if subtitle:
            self.canvas.setFont(self.fonts["serif_italic"], 13)
            self.canvas.setFillColor(MUTED)
            for line in simpleSplit(subtitle, self.fonts["serif_italic"], 13, CONTENT_WIDTH - 60):
                self.canvas.drawCentredString(PAGE_WIDTH / 2, y, line)
                y -= 18
            y -= 14

        letter_count = len(self.letters)
        sheet_count = sum(len(self.pages_by_letter[row["id"]]) for row in self.letters)
        span = self._date_span()
        self.canvas.setFont(self.fonts["sans"], 10.5)
        self.canvas.setFillColor(MUTED)
        summary = f"{letter_count} letters \u00b7 {sheet_count} sheets"
        if span:
            summary += f" \u00b7 {span}"
        self.canvas.drawCentredString(PAGE_WIDTH / 2, y, _clean(summary))
        y -= 18
        if compiled:
            self.canvas.drawCentredString(PAGE_WIDTH / 2, y, _clean(f"Compiled by {compiled}"))

        self.canvas.setFont(self.fonts["sans"], 8.5)
        self.canvas.drawCentredString(PAGE_WIDTH / 2, MARGIN + 6,
                                      "Transcriptions in Part One \u00b7 original images in Part Two")
        self._new_page()

    def _date_span(self) -> str:
        dated = [row["date_sent"] for row in self.letters if row["date_sent"]]
        if not dated:
            return ""
        first, last = min(dated)[:4], max(dated)[:4]
        return first if first == last else f"{first}\u2013{last}"

    def _how_to_page(self):
        self.canvas.setFont(self.fonts["serif_bold"], 16)
        self.canvas.setFillColor(INK)
        self.canvas.drawString(MARGIN, PAGE_HEIGHT - MARGIN - 10, "How to read this volume")
        y = PAGE_HEIGHT - MARGIN - 26
        self._rule(y)
        y -= 26

        paragraphs = [
            ("This volume has two halves. Part One holds the transcriptions -- the "
             "letters set in type so they can be read easily and searched. Part Two "
             "holds photographs of the letters themselves, in the same order."),
            ("Every letter is given a plate number. Under the heading of each "
             "transcription you will find a line such as \"Original: Plate 12, page 143\". "
             "That is a link -- click it and you will land on the photograph of the "
             "sheet. Where a letter runs to more than one sheet, a small marker sits in "
             "the transcription at each turn of the page, citing the exact page the "
             "next sheet appears on."),
            ("Each photograph carries a matching line pointing back to its "
             "transcription, so you can move between the two halves freely."),
            ("Page numbers printed at the foot of each page are the same numbers your "
             "PDF reader shows, so a citation can be typed straight into the page box."),
            ("The whole volume is searchable, including the photographs: an invisible "
             "layer of recognised text sits over each image. Machine reading of old "
             "handwriting is imperfect, so treat a search of Part Two as a helpful net "
             "rather than a complete one -- the transcriptions in Part One are the "
             "reliable text."),
            ("Where a word could not be made out it is marked [illegible]; an uncertain "
             "reading is marked with a question mark, as in [Tuesday?]."),
        ]
        for text in paragraphs:
            self.canvas.setFont(self.fonts["serif"], BODY_SIZE)
            self.canvas.setFillColor(INK)
            for line in simpleSplit(_clean(text), self.fonts["serif"], BODY_SIZE, CONTENT_WIDTH):
                self.canvas.drawString(MARGIN, y, line)
                y -= BODY_LEADING
            y -= 8
        self._new_page()

    def _contents(self):
        self.found["contents_page"] = self.page_no
        heading_drawn = False
        y = 0

        def heading(continued=False):
            nonlocal y, heading_drawn
            self.canvas.setFont(self.fonts["serif_bold"], 16)
            self.canvas.setFillColor(INK)
            label = "Contents (continued)" if continued else "Contents"
            self.canvas.drawString(MARGIN, PAGE_HEIGHT - MARGIN - 10, label)
            y = PAGE_HEIGHT - MARGIN - 26
            self._rule(y)
            y -= 12
            self.canvas.setFont(self.fonts["sans"], 8)
            self.canvas.setFillColor(MUTED)
            self.canvas.drawString(MARGIN, y, "DATE")
            self.canvas.drawString(MARGIN + 210, y, "CORRESPONDENTS")
            self.canvas.drawRightString(PAGE_WIDTH - MARGIN - 74, y, "TEXT")
            self.canvas.drawRightString(PAGE_WIDTH - MARGIN, y, "IMAGES")
            y -= 16
            heading_drawn = True

        heading()
        for index, letter in enumerate(self.letters, start=1):
            if y < MARGIN + 40:
                self._new_page()
                heading(continued=True)

            label = dates.format_display(letter["date_sent"], letter["date_precision"])
            people = self._people(letter)
            transcript = self.ref_page("transcript", letter["id"])
            plate = self.ref_page("plate_start", letter["id"])

            self.canvas.setFont(self.fonts["serif"], 10)
            self.canvas.setFillColor(INK)
            self.canvas.drawString(MARGIN, y, _clean(f"{index}. {label}"))
            self.canvas.setFont(self.fonts["serif"], 9.5)
            self.canvas.setFillColor(MUTED)
            people_text = _clean(people)
            while (self.canvas.stringWidth(people_text, self.fonts["serif"], 9.5) > 230
                   and len(people_text) > 4):
                people_text = people_text[:-2]
            self.canvas.drawString(MARGIN + 210, y, people_text)

            for value, right_edge, destination in (
                (transcript, PAGE_WIDTH - MARGIN - 74, f"letter_{letter['id']}"),
                (plate, PAGE_WIDTH - MARGIN, f"plate_{letter['id']}"),
            ):
                text = str(value) if value else "\u2014"
                self.canvas.setFont(self.fonts["sans"], 9.5)
                self.canvas.setFillColor(LINK)
                self.canvas.drawRightString(right_edge, y, text)
                width = self.canvas.stringWidth(text, self.fonts["sans"], 9.5)
                self._link(right_edge - width, y, width, 10, destination)

            y -= 15.5
        self._new_page()

    @staticmethod
    def _people(letter) -> str:
        sender = (letter["sender"] or "").strip()
        recipient = (letter["recipient"] or "").strip()
        if sender and recipient:
            return f"{sender} \u2192 {recipient}"
        return sender or recipient or (letter["title"] or "")

    def _divider(self, part: str, title: str, blurb: str):
        y = PAGE_HEIGHT / 2 + 40
        self.canvas.setFont(self.fonts["sans"], 10)
        self.canvas.setFillColor(MUTED)
        self.canvas.drawCentredString(PAGE_WIDTH / 2, y, part.upper())
        y -= 34
        self.canvas.setFont(self.fonts["serif"], 24)
        self.canvas.setFillColor(INK)
        self.canvas.drawCentredString(PAGE_WIDTH / 2, y, _clean(title))
        y -= 26
        self.canvas.setStrokeColor(RULE)
        self.canvas.line(PAGE_WIDTH / 2 - 60, y, PAGE_WIDTH / 2 + 60, y)
        y -= 26
        self.canvas.setFont(self.fonts["serif_italic"], 10.5)
        self.canvas.setFillColor(MUTED)
        for line in simpleSplit(_clean(blurb), self.fonts["serif_italic"], 10.5, 340):
            self.canvas.drawCentredString(PAGE_WIDTH / 2, y, line)
            y -= 15
        self._new_page()

    # -- Part One ----------------------------------------------------------

    def _transcript_header(self, letter, index, continued=False):
        y = PAGE_HEIGHT - MARGIN - 6
        label = dates.format_display(letter["date_sent"], letter["date_precision"])
        self.canvas.setFont(self.fonts["sans"], 9)
        self.canvas.setFillColor(MUTED)
        self.canvas.drawString(MARGIN, y, _clean(f"LETTER {index}"))
        if continued:
            self.canvas.drawRightString(PAGE_WIDTH - MARGIN, y, "continued")
        y -= 20

        self.canvas.setFont(self.fonts["serif_bold"], 15)
        self.canvas.setFillColor(INK)
        self.canvas.drawString(MARGIN, y, _clean(label))
        y -= 17

        people = self._people(letter)
        place = (letter["place"] or "").strip()
        strap = " \u00b7 ".join(part for part in (people, place) if part)
        if strap:
            self.canvas.setFont(self.fonts["serif_italic"], 10.5)
            self.canvas.setFillColor(MUTED)
            self.canvas.drawString(MARGIN, y, _clean(strap))
            y -= 15

        written = (letter["date_display"] or "").strip()
        if written and written.lower() != label.lower():
            self.canvas.setFont(self.fonts["sans"], 9)
            self.canvas.setFillColor(MUTED)
            self.canvas.drawString(MARGIN, y, _clean(f"Dated on the letter: {written}"))
            y -= 14

        # Where the date came from. A reader is entitled to know whether the
        # date is copied from the page, read off a postmark, or worked out.
        provenance = dates.basis_note(self._value(letter, "date_basis"),
                                      self._value(letter, "postmark"))
        if provenance:
            self.canvas.setFont(self.fonts["sans"], 9)
            self.canvas.setFillColor(MUTED)
            for line in simpleSplit(_clean(provenance), self.fonts["sans"], 9,
                                    CONTENT_WIDTH):
                self.canvas.drawString(MARGIN, y, line)
                y -= 12
            y -= 2

        pages = self.pages_by_letter[letter["id"]]
        mixed = any(self._value(page, "kind", "sheet") != "sheet" for page in pages)
        count = f" ({len(pages)} {'images' if mixed else 'sheets'})" if len(pages) > 1 else ""
        plate_page = self.ref_page("plate_start", letter["id"])
        citation = (f"Original: Plate {index}, "
                    f"{self._page_label(plate_page)}{count}")
        y -= 2
        self._cite(MARGIN, y, citation, f"plate_{letter['id']}")
        y -= 12
        self._rule(y)
        return y - 20

    def _sheet_marker(self, y, letter, index, sheet_number, label):
        """The small in-text marker at each turn of the original sheet."""
        plate_pages = self.refs.get("plate_pages", {}).get(letter["id"], [])
        page_number = plate_pages[sheet_number - 1] if len(plate_pages) >= sheet_number else 0
        text = f"[ {label} \u00b7 plate {index}.{sheet_number} \u00b7 {self._page_label(page_number)} ]"
        self.canvas.setFont(self.fonts["sans"], 8.5)
        width = self.canvas.stringWidth(_clean(text), self.fonts["sans"], 8.5)
        x = MARGIN + (CONTENT_WIDTH - width) / 2
        self.canvas.setFillColor(MUTED)
        self.canvas.drawString(x, y, _clean(text))
        self._link(x, y, width, 9, f"sheet_{letter['id']}_{sheet_number}")
        self.canvas.setFillColor(INK)
        return y - 20

    def _part_one(self):
        self.found["part_one"] = self.page_no
        self._divider("Part One", "The Letters",
                      "Transcribed text, in order of date. Each letter cites the page "
                      "on which its photographed original may be found.")

        for index, letter in enumerate(self.letters, start=1):
            self.found["transcript"][letter["id"]] = self.page_no
            self.canvas.bookmarkPage(f"letter_{letter['id']}")
            label = dates.format_display(letter["date_sent"], letter["date_precision"])
            self.canvas.addOutlineEntry(_clean(f"{index}. {label}"),
                                        f"letter_{letter['id']}", level=1)
            y = self._transcript_header(letter, index)

            sheets = self.pages_by_letter[letter["id"]]
            for sheet_number, page in enumerate(sheets, start=1):
                kind = self._value(page, "kind", "sheet")
                if sheet_number > 1 or kind != "sheet":
                    if y < MARGIN + 60:
                        self._new_page()
                        y = self._transcript_header(letter, index, continued=True)
                    y = self._sheet_marker(y, letter, index, sheet_number,
                                           "envelope" if kind == "envelope"
                                           else "enclosure" if kind == "enclosure"
                                           else f"sheet {sheet_number}")

                text = (page["ocr_text"] or "").strip()
                if not text:
                    text = ("[ no transcription recorded ]" if kind == "sheet"
                            else f"[ {kind}, not transcribed ]")
                # An envelope or an enclosure is set smaller and indented, so
                # the address does not read as though it were the letter.
                if kind == "sheet":
                    face, size, leading, indent = (self.fonts["serif"], BODY_SIZE,
                                                   BODY_LEADING, 0)
                else:
                    face, size, leading, indent = (self.fonts["serif_italic"], 9.5,
                                                   12.5, 24)

                for paragraph in text.split("\n"):
                    if not paragraph.strip():
                        y -= leading * 0.55
                        continue
                    wrapped = simpleSplit(_clean(paragraph), face, size,
                                          CONTENT_WIDTH - indent)
                    for line in wrapped:
                        if y < MARGIN + 24:
                            self._new_page()
                            y = self._transcript_header(letter, index, continued=True)
                        self.canvas.setFont(face, size)
                        self.canvas.setFillColor(INK if kind == "sheet" else MUTED)
                        self.canvas.drawString(MARGIN + indent, y, line)
                        y -= leading

            notes = (letter["notes"] or "").strip()
            if notes:
                y -= 8
                if y < MARGIN + 50:
                    self._new_page()
                    y = self._transcript_header(letter, index, continued=True)
                self._rule(y + 6, width=150)
                self.canvas.setFont(self.fonts["sans"], 8.5)
                self.canvas.setFillColor(MUTED)
                self.canvas.drawString(MARGIN, y - 6, "ARCHIVIST'S NOTE")
                y -= 20
                for line in simpleSplit(_clean(notes), self.fonts["serif_italic"], 9.5,
                                        CONTENT_WIDTH):
                    if y < MARGIN + 24:
                        self._new_page()
                        y = self._transcript_header(letter, index, continued=True)
                    self.canvas.setFont(self.fonts["serif_italic"], 9.5)
                    self.canvas.drawString(MARGIN, y, line)
                    y -= 13
            self._new_page()

    # -- Part Two ----------------------------------------------------------

    def _invisible_layer(self, page, box):
        """Lay recognised words over the image so the scan itself is searchable."""
        raw = page["ocr_words"]
        text_object = self.canvas.beginText()
        text_object.setTextRenderMode(3)  # invisible
        x0, y0, width, height = box

        payload = None
        if raw:
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                payload = None

        words = (payload or {}).get("words") or []
        image_width = (payload or {}).get("image_width") or page["width"]
        image_height = (payload or {}).get("image_height") or page["height"]

        if words and image_width and image_height:
            scale = width / float(image_width)
            for word in words:
                text = _clean(word.get("text", "")).strip()
                if not text:
                    continue
                word_height = max(float(word.get("height", 10)) * scale, 1.0)
                size = max(word_height * 0.86, 1.0)
                x = x0 + float(word.get("left", 0)) * scale
                baseline = y0 + height - (float(word.get("top", 0)) * scale) - word_height
                target = max(float(word.get("width", 0)) * scale, 1.0)
                actual = self.canvas.stringWidth(text, self.fonts["sans"], size)
                text_object.setFont(self.fonts["sans"], size)
                text_object.setHorizScale(
                    max(min(target / actual * 100.0, 400.0), 25.0) if actual else 100.0)
                text_object.setTextOrigin(x, baseline)
                text_object.textOut(text)
            text_object.setHorizScale(100)
        else:
            # No word positions (handwriting read by Claude, or a manual
            # transcription). Stack the text invisibly down the page instead --
            # searchable, just not aligned to the ink.
            plain = (page["ocr_text"] or "").strip()
            if not plain:
                return
            text_object.setFont(self.fonts["sans"], 8)
            text_object.setTextOrigin(x0 + 2, y0 + height - 10)
            text_object.setLeading(9)
            for line in plain.splitlines():
                cleaned = _clean(line)
                if cleaned.strip():
                    text_object.textLine(cleaned)
                else:
                    text_object.textLine(" ")
        self.canvas.drawText(text_object)

    def _part_two(self):
        self.found["part_two"] = self.page_no
        self._divider("Part Two", "The Originals",
                      "Photographs of every sheet, in the same order as the "
                      "transcriptions. Each plate cites the page its transcription "
                      "begins on.")

        for index, letter in enumerate(self.letters, start=1):
            sheets = self.pages_by_letter[letter["id"]]
            self.found["plate_start"][letter["id"]] = self.page_no
            self.found["plate_pages"][letter["id"]] = []
            label = dates.format_display(letter["date_sent"], letter["date_precision"])

            for sheet_number, page in enumerate(sheets, start=1):
                self.found["plate_pages"][letter["id"]].append(self.page_no)
                if sheet_number == 1:
                    self.canvas.bookmarkPage(f"plate_{letter['id']}")
                    self.canvas.addOutlineEntry(
                        _clean(f"Plate {index}. {label}"), f"plate_{letter['id']}", level=1)
                self.canvas.bookmarkPage(f"sheet_{letter['id']}_{sheet_number}")

                top = PAGE_HEIGHT - MARGIN - 6
                self.canvas.setFont(self.fonts["sans"], 9)
                self.canvas.setFillColor(MUTED)
                plate_label = f"PLATE {index}"
                if len(sheets) > 1:
                    plate_label += f".{sheet_number}  \u00b7  " + self._kind_label(
                        page, sheet_number, len(sheets))
                elif self._value(page, "kind", "sheet") != "sheet":
                    plate_label += "  \u00b7  " + self._kind_label(page, 1, 1)
                self.canvas.drawString(MARGIN, top, _clean(plate_label))

                transcript_page = self.ref_page("transcript", letter["id"])
                citation = f"Transcription: {self._page_label(transcript_page)}"
                width = self.canvas.stringWidth(_clean(citation), self.fonts["sans"], 9)
                self._cite(PAGE_WIDTH - MARGIN - width, top, citation,
                           f"letter_{letter['id']}", size=9)

                second = top - 13
                self.canvas.setFont(self.fonts["serif_italic"], 9.5)
                self.canvas.setFillColor(MUTED)
                strap = _clean(" \u00b7 ".join(
                    part for part in (label, self._people(letter)) if part))
                self.canvas.drawString(MARGIN, second, strap)
                self._rule(second - 8)

                # Fit the image into what is left of the page.
                area_top = second - 18
                area_bottom = MARGIN - 10
                area_height = area_top - area_bottom
                image_path = self.folders["processed"] / page["processed_file"]
                if not image_path.is_file():
                    image_path = self.folders["originals"] / page["original_file"]
                try:
                    from PIL import Image as PILImage
                    with PILImage.open(image_path) as opened:
                        pixel_width, pixel_height = opened.size
                except Exception:
                    pixel_width = page["width"] or 1000
                    pixel_height = page["height"] or 1400

                scale = min(CONTENT_WIDTH / pixel_width, area_height / pixel_height)
                draw_width = pixel_width * scale
                draw_height = pixel_height * scale
                x = MARGIN + (CONTENT_WIDTH - draw_width) / 2
                y = area_bottom + (area_height - draw_height) / 2

                try:
                    self.canvas.drawImage(str(image_path), x, y, draw_width, draw_height,
                                          preserveAspectRatio=True, anchor="c", mask=None)
                except Exception:
                    self.canvas.setFont(self.fonts["sans"], 10)
                    self.canvas.setFillColor(MUTED)
                    self.canvas.drawCentredString(PAGE_WIDTH / 2, PAGE_HEIGHT / 2,
                                                  "[ image file could not be read ]")
                self.canvas.setStrokeColor(Color(0, 0, 0, alpha=0.18))
                self.canvas.setLineWidth(0.5)
                self.canvas.rect(x, y, draw_width, draw_height, stroke=1, fill=0)

                self._invisible_layer(page, (x, y, draw_width, draw_height))
                self._new_page()

    # -- driver ------------------------------------------------------------

    def render(self, path: Path, refs: dict) -> dict:
        self.refs = refs
        self._start(path)
        self.canvas.addOutlineEntry("Contents", "contents", level=0)
        self.canvas.bookmarkPage("contents")
        self._title_page()
        self._how_to_page()
        self._contents()
        self.canvas.addOutlineEntry("Part One: The Letters", "part_one", level=0)
        self.canvas.bookmarkPage("part_one")
        self._part_one()
        self.canvas.addOutlineEntry("Part Two: The Originals", "part_two", level=0)
        self.canvas.bookmarkPage("part_two")
        self._part_two()
        self._footer()
        self.canvas.showPage()
        self.canvas.showOutline()
        self.canvas.save()
        return self.found


def build(output_path: Path | None = None, on_progress=None) -> dict:
    settings = config.load_settings()
    fonts = _register_fonts()
    letters = db.all_letters(order="date")
    pages_by_letter = {row["id"]: db.pages_for(row["id"]) for row in letters}
    letters = [row for row in letters if pages_by_letter[row["id"]]]
    if not letters:
        raise ValueError("There are no letters with images to build yet.")

    folders = config.paths()
    output_path = Path(output_path) if output_path else folders["output"] / "family-letters.pdf"
    output_path.parent.mkdir(parents=True, exist_ok=True)

    builder = Builder(letters, pages_by_letter, settings, fonts)
    refs = {"transcript": {}, "plate_start": {}, "plate_pages": {}}
    result = {}
    for attempt in range(1, 7):
        if on_progress:
            on_progress(f"Laying out the volume (pass {attempt})\u2026")
        result = builder.render(output_path, refs)
        settled = (result["transcript"] == refs.get("transcript")
                   and result["plate_start"] == refs.get("plate_start")
                   and result["plate_pages"] == refs.get("plate_pages"))
        refs = {"transcript": dict(result["transcript"]),
                "plate_start": dict(result["plate_start"]),
                "plate_pages": {key: list(value)
                                for key, value in result["plate_pages"].items()}}
        if settled:
            break

    return {
        "path": str(output_path),
        "letters": len(letters),
        "sheets": sum(len(pages) for pages in pages_by_letter.values()),
        "passes": attempt,
        "size_mb": round(output_path.stat().st_size / (1024 * 1024), 1),
    }
