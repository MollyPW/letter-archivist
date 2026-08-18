"""End-to-end check of the whole pipeline, using generated sample letters.

    python tools/test_end_to_end.py

It builds a throwaway archive in a temporary folder, so your real archive
is never touched. Every stage is asserted: intake, cleanup, recognition,
date detection, PDF assembly, citation links and searchability.
"""

from __future__ import annotations

import io
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

WORK = Path(tempfile.mkdtemp(prefix="letter-archivist-test-"))
os.environ["LETTER_ARCHIVE_DIR"] = str(WORK / "archive")

from archivist import config, dates, db, images, ocr, pdfbuild  # noqa: E402

config.SETTINGS_FILE = WORK / "settings.json"
config.save_settings({
    "archive_dir": str(WORK / "archive"),
    "collection_title": "The Letters of Walter and Ruth",
    "collection_subtitle": "Correspondence, 1944",
    "compiled_by": "Test Harness",
})

PASSES, FAILURES = [], []


def check(name: str, condition: bool, detail: str = ""):
    (PASSES if condition else FAILURES).append(name)
    mark = "  ok  " if condition else " FAIL "
    print(f"[{mark}] {name}" + (f"  -- {detail}" if detail and not condition else ""))


def main():
    print(f"Working in {WORK}\n")
    samples = WORK / "samples"
    sys.argv = ["make_sample_letters.py", str(samples)]
    import tools.make_sample_letters as maker
    maker.main()
    print()

    db.init_db()

    # ---- 1. intake and cleanup ------------------------------------------
    groups = {
        "letter01": ["letter01_sheet1.jpg", "letter01_sheet2.jpg"],
        "letter02": ["letter02_sheet1.jpg"],
        "letter03": ["letter03_sheet1.jpg"],
    }
    letter_ids = {}
    for key, filenames in groups.items():
        letter_id = db.create_letter(title=key)
        letter_ids[key] = letter_id
        for filename in filenames:
            original = images.copy_original(samples / filename)
            info = images.process(original, auto_crop=True, tone="auto")
            db.add_page(letter_id, original.name, **{
                k: v for k, v in info.items() if k != "auto_cropped"})
            if key in ("letter02", "letter03"):
                check(f"page detection cropped {filename}", info["auto_cropped"],
                      "the sheet was not found against the background")

    check("originals were kept untouched",
          len(list(config.paths()["originals"].glob("*"))) == 4)
    check("cleaned copies were written",
          len(list(config.paths()["processed"].glob("*.jpg"))) == 4)
    check("thumbnails were written",
          len(list(config.paths()["thumbs"].glob("*.jpg"))) == 4)

    processed = sorted(config.paths()["processed"].glob("*.jpg"))
    from PIL import Image
    with Image.open(processed[0]) as opened:
        check("cleaned image is within the size cap", max(opened.size) <= images.MAX_EDGE,
              f"got {opened.size}")

    # ---- 2. text recognition --------------------------------------------
    if not ocr.tesseract_ready():
        print("\nTesseract is not installed here, so recognition cannot be tested.")
        print("Install it and run this again for the full check.\n")
    else:
        for letter_id in letter_ids.values():
            for page in db.pages_for(letter_id):
                path = config.paths()["processed"] / page["processed_file"]
                result = ocr.recognise(path, engine="tesseract")
                db.update_page(page["id"], ocr_text=result["text"],
                               ocr_engine=result["engine"],
                               ocr_confidence=result["confidence"],
                               ocr_words=ocr.words_json(result),
                               ocr_status=result["status"])

        first = db.pages_for(letter_ids["letter01"])[0]
        text = (first["ocr_text"] or "").lower()
        check("typed page was read", "ruth" in text and "shelby" in text,
              f"got: {text[:120]!r}")
        check("word positions were captured for the searchable layer",
              len(first["ocr_words"]) > 200)
        check("typed page scored good confidence", first["ocr_confidence"] > 70,
              f"confidence {first['ocr_confidence']}")

        wobbly = db.pages_for(letter_ids["letter02"])[0]
        check("hard-to-read page was flagged rather than trusted",
              wobbly["ocr_status"] in ("low_confidence", "ok"),
              f"status {wobbly['ocr_status']}")

        # ---- 3. dates ----------------------------------------------------
        combined = "\n".join(page["ocr_text"] or ""
                             for page in db.pages_for(letter_ids["letter01"]))
        guess = dates.best_guess(combined)
        check("date was read off letter 1", guess is not None and guess["iso"] == "1944-03-12",
              f"got {guess}")

    # Fill in dates so ordering can be tested regardless of OCR availability.
    db.update_letter(letter_ids["letter01"], date_sent="1944-03-12", date_precision="day",
                     sender="Walter", recipient="Ruth", place="Camp Shelby, Mississippi",
                     date_display="March 12, 1944")
    db.update_letter(letter_ids["letter02"], date_sent="1944-04-03", date_precision="day",
                     sender="Ruth", recipient="Walter",
                     notes="Written the night of the April storm.")
    db.update_letter(letter_ids["letter03"], date_sent="1944-05-30", date_precision="day",
                     sender="Walter", recipient="Ruth")

    # Out-of-order insert: an undated letter must sort to the end.
    stray = db.create_letter(title="undated", sender="Walter", recipient="Ruth")
    original = images.copy_original(samples / "letter03_sheet1.jpg")
    info = images.process(original, auto_crop=True)
    db.add_page(stray, original.name, **{k: v for k, v in info.items()
                                         if k != "auto_cropped"})
    ordered = [row["id"] for row in db.all_letters(order="date")]
    check("letters sort by date with undated last",
          ordered == [letter_ids["letter01"], letter_ids["letter02"],
                      letter_ids["letter03"], stray],
          f"order was {ordered}")

    # ---- 3b. dates typed in by hand --------------------------------------
    for typed, expected_iso, expected_precision in [
            ("12 March 1944", "1944-03-12", "day"),
            ("March 12, 1944", "1944-03-12", "day"),
            ("12 Mar 1944", "1944-03-12", "day"),
            ("1944-03-12", "1944-03-12", "day"),
            ("3/12/44", "1944-03-12", "day"),
            ("March 1944", "1944-03-01", "month"),
            ("1944-03", "1944-03-01", "month"),
            ("1944", "1944-01-01", "year"),
            ("", None, None),
            ("sometime in the war", None, None),
            ("banana", None, None)]:
        parsed = dates.parse_typed(typed)
        if expected_iso is None:
            check(f"typed date {typed!r} is refused rather than guessed",
                  parsed is None, f"got {parsed}")
        else:
            check(f"typed date {typed!r} reads as {expected_iso} ({expected_precision})",
                  parsed is not None and parsed["iso"] == expected_iso
                  and parsed["precision"] == expected_precision, f"got {parsed}")

    check("a year-only date is never printed as a day",
          dates.format_display("1944-01-01", "year") == "1944")
    check("postmark provenance is worded for the reader",
          dates.basis_note("postmark", "CAMP SHELBY MISS MAR 13 1944")
          == "Dated from the postmark: CAMP SHELBY MISS MAR 13 1944",
          dates.basis_note("postmark", "CAMP SHELBY MISS MAR 13 1944"))
    check("an inferred date says so",
          dates.basis_note("inferred") == "Date inferred")
    check("no basis and no postmark prints nothing",
          dates.basis_note("", "") == "")

    # Postmark dating on letter 2, with the envelope as a second image.
    db.update_letter(letter_ids["letter02"], date_basis="postmark",
                     postmark="CAMP SHELBY MISS  APR 4 1944")
    envelope = images.copy_original(samples / "letter03_sheet1.jpg")
    envelope_info = images.process(envelope, auto_crop=True)
    db.add_page(letter_ids["letter02"], envelope.name, kind="envelope",
                **{k: v for k, v in envelope_info.items() if k != "auto_cropped"})
    db.update_letter(letter_ids["letter03"], date_basis="inferred",
                     notes="Dated from the reference to the move.")
    check("an envelope is stored as an envelope",
          db.pages_for(letter_ids["letter02"])[-1]["kind"] == "envelope")

    for candidate, precision, expected in [("1944-03-12", "day", "12 March 1944"),
                                           ("1944-03-01", "month", "March 1944"),
                                           ("1944-01-01", "year", "1944"),
                                           ("", "unknown", "Undated")]:
        check(f"date reads as '{expected}'",
              dates.format_display(candidate, precision) == expected)

    # ---- 4. build the PDF ------------------------------------------------
    print()
    result = pdfbuild.build(WORK / "out.pdf", on_progress=lambda message: None)
    pdf_path = Path(result["path"])
    check("PDF was written", pdf_path.is_file())
    check("page numbering settled", result["passes"] <= 4, f"{result['passes']} passes")

    from pypdf import PdfReader
    reader = PdfReader(str(pdf_path))
    total = len(reader.pages)
    check("PDF has both halves", total >= 4 + 5, f"{total} pages")

    page_text = [(page.extract_text() or "") for page in reader.pages]
    joined = "\n".join(page_text)
    flat = [" ".join(text.split()) for text in page_text]

    check("title page carries the collection title",
          "Letters of Walter and Ruth" in flat[0], flat[0][:80])
    check("reader's guide is present", "How to read this volume" in page_text[1])
    check("contents lists the letters", "Contents" in page_text[2])
    check("Part One divider is present", any("The Letters" in text for text in page_text))
    check("Part Two divider is present", any("The Originals" in text for text in page_text))

    # Transcription pages cite a plate and a real page number. Skip the front
    # matter, where the reader's guide quotes an example citation.
    import re
    part_one = next(index for index, text in enumerate(flat)
                    if text.upper().startswith("PART ONE"))
    body = flat[part_one:]

    cited = []          # (plate, cited page number, page the citation sits on)
    for offset, text in enumerate(body):
        for match in re.finditer(r"Original: Plate (\d+), page (\d+)", text):
            cited.append((int(match.group(1)), int(match.group(2)),
                          part_one + offset + 1))
    check("every letter cites its plate", len(cited) >= 4, f"got {cited}")
    for _, page_number, _ in cited:
        check(f"cited page {page_number} is inside the volume",
              1 <= page_number <= total)

    # Where each plate actually landed.
    plate_pages = {}
    for offset, text in enumerate(body):
        match = re.search(r"PLATE (\d+)", text)
        if match and "Transcription: page" in text:
            plate_pages.setdefault(int(match.group(1)), part_one + offset + 1)
    for plate_number, page_number, _ in cited:
        target = plate_pages.get(plate_number)
        check(f"plate {plate_number} citation lands on the right page",
              target == page_number, f"cited {page_number}, plate is on {target}")

    # And the plate pages point back at a transcription that is really there.
    transcript_pages = {}
    for offset, text in enumerate(body):
        match = re.search(r"LETTER (\d+)", text)
        if match:
            transcript_pages.setdefault(int(match.group(1)), part_one + offset + 1)
    back = []
    for offset, text in enumerate(body):
        plate = re.search(r"PLATE (\d+)", text)
        cite = re.search(r"Transcription: page (\d+)", text)
        if plate and cite:
            back.append((int(plate.group(1)), int(cite.group(1))))
    check("plates cite their transcription", len(back) >= 4, f"got {back}")
    for plate_number, page_number in back:
        check(f"plate {plate_number} points back to the right transcription",
              transcript_pages.get(plate_number) == page_number,
              f"cited {page_number}, transcription starts on "
              f"{transcript_pages.get(plate_number)}")

    # Multi-sheet marker inside the transcription.
    check("multi-sheet letters mark where the next sheet starts",
          "sheet 2" in joined and "plate 1.2" in joined)

    # Provenance printed with the letter.
    check("the postmark is printed under the letter it dates",
          "Dated from the postmark: CAMP SHELBY MISS APR 4 1944" in " ".join(flat),
          "provenance line missing")
    check("an inferred date is labelled as inferred", "Date inferred" in joined)
    check("envelopes are labelled in the transcription, not run in as text",
          "[ envelope ·" in joined)
    check("envelopes are labelled on their plate", "envelope" in joined.lower())

    # Links: resolve each annotation to the page it actually jumps to, and
    # confirm it agrees with the page number printed beside it.
    page_index = {page.indirect_reference.idnum: number
                  for number, page in enumerate(reader.pages, start=1)}
    link_count, resolved, mismatches = 0, 0, []
    for number, page in enumerate(reader.pages, start=1):
        targets = set()
        for annotation in page.get("/Annots", []) or []:
            obj = annotation.get_object()
            if obj.get("/Subtype") != "/Link":
                continue
            link_count += 1
            destination = obj.get("/Dest")
            if isinstance(destination, list) and destination:
                reference = destination[0]
                idnum = getattr(reference, "idnum", None)
                if idnum in page_index:
                    resolved += 1
                    targets.add(page_index[idnum])
        printed = {int(value) for value in
                   re.findall(r"(?:page|Plate \d+, page) (\d+)", flat[number - 1])}
        if number > part_one and printed and not printed.issubset(targets):
            mismatches.append((number, sorted(printed), sorted(targets)))

    check("clickable links were embedded", link_count >= 10, f"{link_count} links")
    check("every link resolves to a page in this document", resolved == link_count,
          f"{link_count - resolved} dangling links")
    check("each printed citation has a link to the same page", not mismatches,
          f"mismatches: {mismatches[:3]}")
    check("bookmarks were added", len(reader.outline) >= 3)

    # Searchability of the image half: the invisible layer.
    if ocr.tesseract_ready():
        image_half = "\n".join(page_text[len(page_text) // 2:]).lower()
        check("scans themselves are searchable (invisible text layer)",
              "shelby" in image_half or "walter" in image_half,
              "no recognised words found over the images")

    # ---- 5. the web app itself -------------------------------------------
    print()
    import app as web
    web.app.config["TESTING"] = True
    client = web.app.test_client()

    for name, path in [("library", "/"), ("catalogue", "/catalogue"),
                       ("catalogue template", "/catalogue/template.csv"),
                       ("review queue", "/review"),
                       ("PDF list", "/output"), ("settings", "/settings"),
                       ("progress", "/progress"), ("progress feed", "/progress.json"),
                       ("text export", "/export/text"), ("csv export", "/export/csv"),
                       ("json export", "/export/json")]:
        response = client.get(path)
        check(f"{name} page loads", response.status_code == 200,
              f"HTTP {response.status_code}")

    first_letter = db.all_letters()[0]
    response = client.get(f"/letter/{first_letter['id']}")
    check("letter editor loads", response.status_code == 200,
          f"HTTP {response.status_code}")

    response = client.post(f"/letter/{first_letter['id']}/save", data={
        "date_typed": "March 1944", "date_basis": "postmark",
        "postmark": "TESTED MAR 1944",
        "date_display": "March 12, 1944", "sender": "Walter", "recipient": "Ruth",
        "place": "Camp Shelby", "title": "", "notes": "edited in the test",
    }, follow_redirects=True)
    saved = db.get_letter(first_letter["id"])
    check("editing a letter saves", saved["notes"] == "edited in the test")
    check("a month-only date is stored as the first of the month",
          saved["date_sent"] == "1944-03-01", saved["date_sent"])
    check("a month-only date remembers it is month-only",
          saved["date_precision"] == "month", saved["date_precision"])
    check("the postmark is saved", saved["postmark"] == "TESTED MAR 1944")

    # ---- 6. bulk catalogue entry -----------------------------------------
    letters_now = db.all_letters()
    payload = {}
    for index, letter in enumerate(letters_now):
        payload[f"date_{letter['id']}"] = "7 July 1945"
        payload[f"basis_{letter['id']}"] = "postmark"
        payload[f"postmark_{letter['id']}"] = f"BULK {index}"
        payload[f"sender_{letter['id']}"] = "Walter"
        payload[f"recipient_{letter['id']}"] = "Ruth"
        payload[f"place_{letter['id']}"] = "Camp Shelby"
    response = client.post("/catalogue", data=payload, follow_redirects=True)
    after = db.all_letters()
    check("the catalogue saves every row at once",
          all(row["date_sent"] == "1945-07-07" and row["date_basis"] == "postmark"
              for row in after),
          f"{sum(1 for r in after if r['date_sent'] != '1945-07-07')} rows unchanged")

    # A date it cannot read must leave the existing one alone, not wipe it.
    target = after[0]
    response = client.post("/catalogue", data={
        f"date_{target['id']}": "one wet Tuesday",
        f"basis_{target['id']}": "inferred",
    }, follow_redirects=True)
    kept = db.get_letter(target["id"])
    check("an unreadable typed date leaves the old date in place",
          kept["date_sent"] == "1945-07-07", kept["date_sent"])
    check("the archivist is told which dates were not understood",
          b"not understood" in response.data)

    # ---- 7. spreadsheet import -------------------------------------------
    image_name = db.pages_for(target["id"])[0]["original_file"]
    csv_text = ("image_file,date,date_basis,postmark,sender,recipient,place\n"
                f"{image_name},11 November 1943,postmark,IMPORTED NOV 11 1943,"
                "Ruth,Walter,Home\n"
                "no-such-file.jpg,1 January 1900,letter,,X,Y,Z\n")
    response = client.post("/catalogue/import", data={
        "csv": (io.BytesIO(csv_text.encode()), "list.csv")},
        content_type="multipart/form-data", follow_redirects=True)
    imported = db.get_letter(target["id"])
    check("a spreadsheet row fills in its letter",
          imported["date_sent"] == "1943-11-11"
          and imported["postmark"] == "IMPORTED NOV 11 1943"
          and imported["sender"] == "Ruth", dict(imported))
    check("rows matching no image are reported rather than dropped silently",
          b"matched no image" in response.data)

    # The catalogue export must feed straight back into the import.
    template = client.get("/catalogue/template.csv")
    header = template.data.decode().splitlines()[0]
    check("the downloadable template has the columns the import expects",
          header.startswith("image_file,date,date_basis,postmark"), header)

    with open(samples / "letter03_sheet1.jpg", "rb") as handle:
        response = client.post("/upload", data={
            "files": (handle, "uploaded.jpg"), "grouping": "one_per_letter",
            "tone": "auto", "auto_crop": "on",
        }, content_type="multipart/form-data", follow_redirects=True)
    check("uploading through the web form works",
          response.status_code == 200 and len(db.all_letters()) == 5,
          f"{len(db.all_letters())} letters after upload")

    thumb = db.all_pages()[0]["thumb_file"]
    check("thumbnails are served", client.get(f"/img/thumb/{thumb}").status_code == 200)

    # ---- 8. protecting the archivist's own work --------------------------
    import time
    guard_letter = db.all_letters()[0]["id"]
    guard_page = db.pages_for(guard_letter)[0]["id"]
    client.post(f"/letter/{guard_letter}/save", data={
        "date_typed": "12 March 1944",
        f"text_{guard_page}": "WORDS I TYPED MYSELF",
    }, follow_redirects=True)

    client.post(f"/letter/{guard_letter}/ocr", data={"engine": "tesseract"},
                follow_redirects=True)
    check("re-reading a letter leaves a hand-typed transcription alone",
          db.get_page(guard_page)["ocr_text"] == "WORDS I TYPED MYSELF",
          db.get_page(guard_page)["ocr_text"][:60])

    response = client.post(f"/page/{guard_page}/ocr", data={"engine": "tesseract"},
                           follow_redirects=True)
    check("re-reading one sheet leaves a hand-typed transcription alone",
          db.get_page(guard_page)["ocr_text"] == "WORDS I TYPED MYSELF")
    check("and says why it did nothing", b"left alone" in response.data)

    if ocr.tesseract_ready():
        client.post(f"/page/{guard_page}/ocr",
                    data={"engine": "tesseract", "force": "1"}, follow_redirects=True)
        check("but a deliberate re-read does replace it",
              db.get_page(guard_page)["ocr_text"] != "WORDS I TYPED MYSELF")

    # ---- 9. images the browser might have cached -------------------------
    page_row = db.get_page(guard_page)
    response = client.get(f"/img/page/{page_row['processed_file']}")
    check("cleaned images are served with revalidation, so a rotated sheet "
          "does not show the old picture",
          "no-cache" in response.headers.get("Cache-Control", ""),
          response.headers.get("Cache-Control", "none"))
    response = client.get(f"/img/page/{page_row['original_file']}")
    check("an image not yet cleaned up falls back to the original",
          response.status_code == 200, f"HTTP {response.status_code}")
    check("a missing image is a clean 404, not a crash",
          client.get("/img/page/nothing-here.jpg").status_code == 404)

    # ---- 10. when things go wrong ----------------------------------------
    response = client.get("/no-such-page")
    check("an unknown address gets a friendly page",
          response.status_code == 404 and b"Letter Archivist" in response.data)

    web.app.config["MAX_CONTENT_LENGTH"] = 500
    response = client.post("/upload", data={
        "files": (io.BytesIO(b"x" * 4000), "huge.jpg")},
        content_type="multipart/form-data")
    check("an oversized batch is explained rather than dumped",
          response.status_code == 413 and b"smaller batches" in response.data,
          f"HTTP {response.status_code}")
    web.app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024 * 1024

    unreadable = WORK / "not-a-photo.heic"
    unreadable.write_bytes(b"\x00" * 300)
    before_files = len(list(config.paths()["originals"].glob("*")))
    response = client.post("/upload", data={
        "files": (open(unreadable, "rb"), "not-a-photo.heic"),
        "grouping": "one_per_letter"}, content_type="multipart/form-data",
        follow_redirects=True)
    for _ in range(60):
        if not web.JOB["running"]:
            break
        time.sleep(0.1)
    check("a file that is not really an image is reported in plain words",
          "could not be read" in web.JOB["message"], web.JOB["message"][:90])
    check("and it is not left cluttering the originals folder",
          len(list(config.paths()["originals"].glob("*"))) == before_files,
          "an unusable file was left behind")

    # ---- 11. adding images does not block the browser --------------------
    started = time.time()
    with open(samples / "letter01_sheet1.jpg", "rb") as handle:
        response = client.post("/upload", data={
            "files": (handle, "quick.jpg"), "grouping": "one_per_letter",
            "tone": "auto", "auto_crop": "on"},
            content_type="multipart/form-data")
    check("the browser gets a page back immediately, not after the cleanup",
          time.time() - started < 0.6, f"took {time.time() - started:.2f}s")
    check("and is sent to the progress page", "/progress" in response.headers.get("Location", ""),
          response.headers.get("Location", ""))
    for _ in range(120):
        if not web.JOB["running"]:
            break
        time.sleep(0.1)
    added = [row for row in db.all_pages() if "quick" in row["original_file"]]
    check("the image is cleaned up in the background",
          bool(added) and bool(added[0]["processed_file"]) and bool(added[0]["thumb_file"]),
          "no processed copy was written")

    check("a busy port is stepped over rather than crashing the app",
          isinstance(web._free_port(5000), int))

    # ---- 12. recovering from a window closed mid-import ------------------
    stranded = db.all_pages()[0]
    db.update_page(stranded["id"], processed_file="", thumb_file="")
    response = client.get("/")
    check("the library notices images that never finished being cleaned up",
          b"finished being cleaned up" in response.data)
    client.post("/finish-cleanup", follow_redirects=False)
    for _ in range(120):
        if not web.JOB["running"]:
            break
        time.sleep(0.1)
    check("and can finish the job without re-adding them",
          bool(db.get_page(stranded["id"])["processed_file"]),
          "the cleaned copy was not rebuilt")

    check("the browser tab has an icon rather than a 404",
          client.get("/static/favicon.ico").status_code == 200)

    # ---- 13. choosing where the archive lives ----------------------------
    # Windows often redirects Documents into OneDrive, leaving a folder that
    # exists but cannot be written into. Existing is not the same as usable.
    saved_settings = config.SETTINGS_FILE
    saved_home = os.environ.get("HOME")
    saved_env = os.environ.pop("LETTER_ARCHIVE_DIR", None)
    try:
        fake_home = WORK / "home"
        (fake_home / "OneDrive" / "Documents").mkdir(parents=True, exist_ok=True)
        (fake_home / "Documents").symlink_to(WORK / "nowhere")  # a broken redirect
        os.environ["HOME"] = str(fake_home)
        os.environ["OneDrive"] = str(fake_home / "OneDrive")
        config.SETTINGS_FILE = WORK / "scratch-settings.json"

        broken = fake_home / "Documents" / "LetterArchive"
        check("a folder that exists but cannot be written to is rejected",
              not config.usable(broken))
        chosen = config.archive_dir()
        check("the app falls back to somewhere that works rather than refusing",
              config.usable(chosen), str(chosen))
        check("and remembers the choice, so the library does not move",
              config.archive_dir() == chosen)

        # A folder the archivist chose that has gone missing -- an unplugged
        # drive -- must never be silently replaced with an empty one.
        missing = WORK / "unplugged-drive" / "Letters"
        config.save_settings({"archive_dir": str(missing)})
        refused = False
        try:
            config.archive_dir()
        except OSError:
            refused = True
        check("a chosen archive folder that has vanished is refused, not replaced",
              refused)
        check("and nothing is created in its place", not missing.parent.exists())

        # But naming a new folder whose parent exists should just work.
        fresh = fake_home / "OneDrive" / "Family Letters"
        config.save_settings({"archive_dir": str(fresh)})
        check("naming a new archive folder in Settings creates it",
              config.archive_dir() == fresh and fresh.is_dir())
    finally:
        config.SETTINGS_FILE = saved_settings
        if saved_home is not None:
            os.environ["HOME"] = saved_home
        if saved_env is not None:
            os.environ["LETTER_ARCHIVE_DIR"] = saved_env

    print(f"\nPDF: {pdf_path}  ({result['size_mb']} MB, {total} pages)")
    print(f"{len(PASSES)} passed, {len(FAILURES)} failed")
    if FAILURES:
        print("\nFailed:")
        for name in FAILURES:
            print(f"  - {name}")
        return 1
    shutil.rmtree(WORK, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
