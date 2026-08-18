"""Letter Archivist -- a local web app for preserving family correspondence.

Run it with:   python app.py
Then open:     http://127.0.0.1:5000

Nothing leaves your computer unless you switch on the optional handwriting
recognition, which sends single page images to the Anthropic API.
"""

from __future__ import annotations

import csv
import io
import json
import re
import threading
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path

from flask import (Flask, Response, abort, flash, has_request_context, jsonify,
                   redirect, render_template, request, send_from_directory, url_for)

from archivist import config, dates, db, images, ocr, pdfbuild

app = Flask(__name__)
app.secret_key = "letter-archivist-local"
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024 * 1024  # 2 GB per upload batch

# A single background job at a time -- this is a one-person tool.
JOB = {"running": False, "kind": "", "message": "", "done": 0, "total": 0, "result": None}


def set_job(**fields):
    JOB.update(fields)


# --------------------------------------------------------------------------
# Library
# --------------------------------------------------------------------------

@app.route("/")
def index():
    letters = db.all_letters(order=request.args.get("order", "date"))
    rows = []
    for letter in letters:
        pages = db.pages_for(letter["id"])
        rows.append({
            "letter": letter,
            "pages": pages,
            "date_label": dates.format_display(letter["date_sent"], letter["date_precision"]),
            "basis_label": dates.BASIS_SHORT.get(letter["date_basis"], ""),
            "needs_review": sum(1 for page in pages
                                if page["ocr_status"] in ("low_confidence", "failed")
                                and not page["reviewed"]),
            "no_text": sum(1 for page in pages if not (page["ocr_text"] or "").strip()),
        })
    unfinished = sum(1 for page in db.all_pages() if not page["processed_file"])
    return render_template("index.html", rows=rows, stats=db.stats(),
                           unfinished=unfinished,
                           settings=config.load_settings(),
                           tesseract=ocr.tesseract_ready(), claude=ocr.claude_ready(),
                           archive_dir=str(config.paths()["root"]), job=JOB)


def _import_job(page_ids: list, auto_crop: bool, tone: str, then_ocr: bool):
    """Clean up the images that were just taken in.

    Saving the files is quick; straightening and de-noising them is not --
    about a second each for a phone photo. Doing that in the background means
    a two-hundred-photo batch shows a progress bar instead of a frozen tab.
    """
    try:
        set_job(running=True, kind="import", total=len(page_ids), done=0,
                message="Cleaning up the images…", result=None)
        failures = []
        for index, page_id in enumerate(page_ids, start=1):
            set_job(done=index - 1,
                    message=f"Cleaning up image {index} of {len(page_ids)}…")
            page = db.get_page(page_id)
            if not page:
                continue
            original = config.paths()["originals"] / page["original_file"]
            try:
                info = images.process(original, auto_crop=auto_crop, tone=tone)
                db.update_page(page_id, processed_file=info["processed_file"],
                               thumb_file=info["thumb_file"],
                               width=info["width"], height=info["height"])
            except Exception as exc:
                # Do not leave a broken entry in the catalogue, or an
                # unusable file cluttering originals/.
                failures.append(f"{page['original_file']}: {exc}")
                letter_id = page["letter_id"]
                db.delete_page(page_id)
                original.unlink(missing_ok=True)
                if not db.pages_for(letter_id):
                    db.delete_letter(letter_id)

        done = len(page_ids) - len(failures)
        message = f"Added {done} image{'' if done == 1 else 's'}."
        if failures:
            message += (f" {len(failures)} could not be read: "
                        + "; ".join(failures[:3]))

        if then_ocr:
            # Stay "running" straight through into recognition, so the
            # progress page does not blink to Done and stop polling.
            set_job(done=len(page_ids), message=message + " Now reading the text…")
            _bulk_ocr("auto", only_pending=True)
        else:
            set_job(running=False, done=len(page_ids), message=message,
                    result={"images": done, "failures": failures})
    except Exception as exc:
        traceback.print_exc()
        set_job(running=False, message=f"Adding images stopped: {exc}")


@app.route("/upload", methods=["POST"])
def upload():
    if JOB["running"]:
        flash("Something is already running — wait for it to finish, "
              "then add these.", "warn")
        return redirect(url_for("index"))

    files = [item for item in request.files.getlist("files") if item and item.filename]
    if not files:
        flash("No images were selected.", "warn")
        return redirect(url_for("index"))

    grouping = request.form.get("grouping", "one_per_letter")
    auto_crop = request.form.get("auto_crop") == "on"
    tone = request.form.get("tone", "auto")

    files.sort(key=lambda item: images.natural_key(item.filename))
    accepted = [item for item in files if images.is_supported(item.filename)]
    skipped = [item.filename for item in files if not images.is_supported(item.filename)]
    if not accepted:
        flash("None of those files were images the app can read. It takes "
              "JPEG, PNG, TIFF, BMP, WEBP and iPhone HEIC.", "warn")
        return redirect(url_for("index"))

    # Saving the bytes is fast, so it happens here and the browser gets a
    # page back straight away. The slow part is handed to the background.
    page_ids, letter_id, created = [], None, 0
    for item in accepted:
        original = images.store_original(item)
        if grouping == "all_one_letter":
            if letter_id is None:
                letter_id = db.create_letter(title="Untitled letter")
                created += 1
        else:
            letter_id = db.create_letter(title="Untitled letter")
            created += 1
        page_ids.append(db.add_page(letter_id, original.name))

    if skipped:
        flash(f"Skipped {len(skipped)} file(s) that are not images: "
              + ", ".join(skipped[:4]), "warn")

    threading.Thread(target=_import_job,
                     args=(page_ids, auto_crop, tone,
                           request.form.get("then") == "ocr"),
                     daemon=True).start()
    return redirect(url_for("progress_page"))


@app.route("/finish-cleanup", methods=["POST"])
def finish_cleanup():
    """Pick up images left half-processed by a closed window or a power cut.

    Their originals are safely on disk; they just never got their cleaned
    copy, so this finishes the job rather than making you add them again.
    """
    if JOB["running"]:
        flash("Something is already running.", "warn")
        return redirect(url_for("index"))
    pending = [page["id"] for page in db.all_pages() if not page["processed_file"]]
    if not pending:
        flash("Every image has already been cleaned up.", "ok")
        return redirect(url_for("index"))
    threading.Thread(target=_import_job, args=(pending, True, "auto", False),
                     daemon=True).start()
    return redirect(url_for("progress_page"))


@app.route("/letters/merge", methods=["POST"])
def merge_letters():
    ids = [int(value) for value in request.form.getlist("letter_ids")]
    if len(ids) < 2:
        flash("Pick at least two letters to join.", "warn")
        return redirect(url_for("index"))
    ids.sort()
    keeper = ids[0]
    for other in ids[1:]:
        for page in db.pages_for(other):
            db.update_page(page["id"], letter_id=keeper)
        db.delete_letter(other)
    db.resequence(keeper, [page["id"] for page in db.pages_for(keeper)])
    flash(f"Joined {len(ids)} entries into one letter.", "ok")
    return redirect(url_for("letter_view", letter_id=keeper))


# --------------------------------------------------------------------------
# One letter
# --------------------------------------------------------------------------

@app.route("/letter/<int:letter_id>")
def letter_view(letter_id):
    letter = db.get_letter(letter_id)
    if not letter:
        abort(404)
    pages = db.pages_for(letter_id)
    combined = "\n".join((page["ocr_text"] or "") for page in pages)
    ordered = db.all_letters(order="date")
    position = next((index for index, row in enumerate(ordered)
                     if row["id"] == letter_id), 0)
    label = dates.format_display(letter["date_sent"], letter["date_precision"])
    return render_template(
        "letter.html", letter=letter, pages=pages,
        candidates=dates.find_candidates(combined),
        date_label=label,
        date_typed="" if not letter["date_sent"] else label,
        basis_choices=dates.BASIS_CHOICES,
        previous_id=ordered[position - 1]["id"] if position > 0 else None,
        next_id=ordered[position + 1]["id"] if position + 1 < len(ordered) else None,
        all_letters=ordered, claude=ocr.claude_ready(), tesseract=ocr.tesseract_ready(),
    )


def _date_fields(typed: str) -> dict:
    """Turn whatever the archivist typed into stored date fields.

    A partial date is stored as a full ISO date so it sorts correctly, and
    the precision remembers how much of it is real -- so 'March 1944' is
    never printed as though the day were known.
    """
    parsed = dates.parse_typed(typed)
    if not parsed:
        return {"date_sent": "", "date_precision": "unknown"}
    return {"date_sent": parsed["iso"], "date_precision": parsed["precision"]}


@app.route("/letter/<int:letter_id>/save", methods=["POST"])
def letter_save(letter_id):
    form = request.form
    typed = form.get("date_typed", "").strip()
    fields = _date_fields(typed)
    if typed and not fields["date_sent"]:
        flash(f"'{typed}' was not recognised as a date, so the letter is still "
              "undated. Try 12 March 1944, March 1944, or 1944.", "warn")

    db.update_letter(
        letter_id,
        title=form.get("title", "").strip(),
        date_display=form.get("date_display", "").strip(),
        date_source=form.get("date_source", "manual"),
        date_basis=form.get("date_basis", "").strip(),
        postmark=form.get("postmark", "").strip(),
        sender=form.get("sender", "").strip(),
        recipient=form.get("recipient", "").strip(),
        place=form.get("place", "").strip(),
        notes=form.get("notes", "").strip(),
        **fields,
    )
    for page in db.pages_for(letter_id):
        kind = form.get(f"kind_{page['id']}")
        if kind in ("sheet", "envelope", "enclosure") and kind != page["kind"]:
            db.update_page(page["id"], kind=kind)
        field = f"text_{page['id']}"
        if field in form:
            new_text = form.get(field, "")
            if new_text != (page["ocr_text"] or ""):
                db.update_page(page["id"], ocr_text=new_text, ocr_status="manual",
                               reviewed=1)
            elif form.get(f"reviewed_{page['id']}") == "on" and not page["reviewed"]:
                db.update_page(page["id"], reviewed=1)
    flash("Saved.", "ok")
    if request.form.get("next"):
        return redirect(url_for("letter_view", letter_id=int(request.form["next"])))
    return redirect(url_for("letter_view", letter_id=letter_id))


@app.route("/catalogue", methods=["GET", "POST"])
def catalogue():
    """One editable row per letter.

    This is the screen for someone working through a shoebox with the
    envelopes in front of them: type the postmark dates and the names
    straight down the page, without opening each letter in turn.
    """
    if request.method == "POST":
        form = request.form
        changed, unparsed = 0, []
        for letter in db.all_letters(order=request.args.get("order", "date")):
            key = letter["id"]
            if f"date_{key}" not in form:
                continue
            typed = form.get(f"date_{key}", "").strip()
            fields = _date_fields(typed)
            if typed and not fields["date_sent"]:
                unparsed.append(typed)
                # Keep whatever was there rather than silently wiping a date.
                fields = {"date_sent": letter["date_sent"],
                          "date_precision": letter["date_precision"]}
            updates = {
                "date_basis": form.get(f"basis_{key}", "").strip(),
                "postmark": form.get(f"postmark_{key}", "").strip(),
                "sender": form.get(f"sender_{key}", "").strip(),
                "recipient": form.get(f"recipient_{key}", "").strip(),
                "place": form.get(f"place_{key}", "").strip(),
                "date_source": "manual",
                **fields,
            }
            if any(updates[name] != letter[name] for name in
                   ("date_sent", "date_basis", "postmark", "sender",
                    "recipient", "place")):
                db.update_letter(key, **updates)
                changed += 1

        message = f"Saved {changed} letter{'' if changed == 1 else 's'}."
        if unparsed:
            message += (f" {len(unparsed)} date{'' if len(unparsed) == 1 else 's'} "
                        f"were not understood and were left alone: "
                        + ", ".join(f"'{value}'" for value in unparsed[:4]))
        flash(message, "warn" if unparsed else "ok")
        return redirect(url_for("catalogue", order=request.args.get("order", "date")))

    rows = []
    for letter in db.all_letters(order=request.args.get("order", "date")):
        pages = db.pages_for(letter["id"])
        rows.append({
            "letter": letter,
            "thumb": pages[0]["thumb_file"] if pages else "",
            "sheets": len(pages),
            "typed": (dates.format_display(letter["date_sent"], letter["date_precision"])
                      if letter["date_sent"] else ""),
        })
    return render_template("catalogue.html", rows=rows,
                           basis_choices=dates.BASIS_CHOICES,
                           order=request.args.get("order", "date"))


@app.route("/catalogue/import", methods=["POST"])
def catalogue_import():
    """Fill the catalogue from a spreadsheet.

    Rows are matched to letters by any image filename in the row, so a list
    you already keep elsewhere can be poured in rather than retyped.
    """
    upload = request.files.get("csv")
    if not upload or not upload.filename:
        flash("No spreadsheet was chosen.", "warn")
        return redirect(url_for("catalogue"))

    try:
        text = upload.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        upload.stream.seek(0)
        text = upload.read().decode("latin-1")

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        flash("That file did not look like a spreadsheet with a header row.", "warn")
        return redirect(url_for("catalogue"))

    # Map every image filename to the letter it belongs to.
    by_file = {}
    for page in db.all_pages():
        by_file[page["original_file"].lower()] = page["letter_id"]
        by_file[Path(page["original_file"]).name.lower()] = page["letter_id"]
        # Uploaded files get a unique suffix; match the name as it was too.
        stem = re.sub(r"_[0-9a-f]{8}$", "", Path(page["original_file"]).stem)
        by_file[stem.lower()] = page["letter_id"]

    def column(row, *names):
        for name in names:
            for key, value in row.items():
                if key and key.strip().lower().replace(" ", "_") == name:
                    return (value or "").strip()
        return ""

    matched, unmatched, unparsed = 0, [], []
    for row in reader:
        reference = column(row, "image_file", "image", "file", "filename", "photo")
        letter_id = None
        if reference:
            candidates = [reference.lower(), Path(reference).name.lower(),
                          Path(reference).stem.lower()]
            letter_id = next((by_file[value] for value in candidates
                              if value in by_file), None)
        if letter_id is None:
            identifier = column(row, "letter_id", "id")
            if identifier.isdigit() and db.get_letter(int(identifier)):
                letter_id = int(identifier)
        if letter_id is None:
            if any((value or "").strip() for value in row.values()):
                unmatched.append(reference or "(no filename)")
            continue

        updates = {"date_source": "manual"}
        typed = column(row, "date", "date_sent", "postmark_date", "sent")
        if typed:
            fields = _date_fields(typed)
            if fields["date_sent"]:
                updates.update(fields)
            else:
                unparsed.append(typed)
        for name, aliases in (("sender", ("sender", "from", "written_by")),
                              ("recipient", ("recipient", "to", "addressee")),
                              ("place", ("place", "written_at", "location")),
                              ("postmark", ("postmark", "postmark_text")),
                              ("date_display", ("date_as_written", "date_on_letter")),
                              ("notes", ("notes", "note"))):
            value = column(row, *aliases)
            if value:
                updates[name] = value
        basis = column(row, "date_basis", "basis", "date_from").lower()
        for key, _ in dates.BASIS_CHOICES:
            if basis.startswith(key):
                updates["date_basis"] = key
        if len(updates) > 1:
            db.update_letter(letter_id, **updates)
            matched += 1

    message = f"Filled in {matched} letter{'' if matched == 1 else 's'}."
    if unmatched:
        message += (f" {len(unmatched)} rows matched no image in the archive: "
                    + ", ".join(unmatched[:4]))
    if unparsed:
        message += f" {len(unparsed)} dates were not understood: " + \
                   ", ".join(f"'{value}'" for value in unparsed[:4])
    flash(message, "warn" if (unmatched or unparsed) else "ok")
    return redirect(url_for("catalogue"))


@app.route("/catalogue/template.csv")
def catalogue_template():
    """A spreadsheet of what is in the archive now, ready to be filled in."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["image_file", "date", "date_basis", "postmark",
                     "sender", "recipient", "place", "date_as_written", "notes"])
    for letter in db.all_letters():
        pages = db.pages_for(letter["id"])
        writer.writerow([
            pages[0]["original_file"] if pages else "",
            dates.format_display(letter["date_sent"], letter["date_precision"])
            if letter["date_sent"] else "",
            letter["date_basis"], letter["postmark"], letter["sender"],
            letter["recipient"], letter["place"], letter["date_display"],
            letter["notes"],
        ])
    return Response(buffer.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition":
                             "attachment; filename=catalogue-to-fill-in.csv"})


@app.route("/letter/<int:letter_id>/delete", methods=["POST"])
def letter_delete(letter_id):
    db.delete_letter(letter_id)
    flash("Letter removed from the archive. The image files were left on disk.", "ok")
    return redirect(url_for("index"))


@app.route("/letter/<int:letter_id>/reorder", methods=["POST"])
def letter_reorder(letter_id):
    order = [int(value) for value in request.form.getlist("page_ids")]
    db.resequence(letter_id, order)
    return jsonify({"ok": True})


@app.route("/letter/<int:letter_id>/split/<int:page_id>", methods=["POST"])
def page_split(letter_id, page_id):
    """Pull one sheet out into a letter of its own."""
    source = db.get_letter(letter_id)
    new_id = db.create_letter(title="Untitled letter", sender=source["sender"],
                              recipient=source["recipient"])
    db.update_page(page_id, letter_id=new_id, seq=1)
    db.resequence(letter_id, [page["id"] for page in db.pages_for(letter_id)])
    flash("Sheet moved into its own letter.", "ok")
    return redirect(url_for("letter_view", letter_id=new_id))


@app.route("/page/<int:page_id>/move", methods=["POST"])
def page_move(page_id):
    target = int(request.form["letter_id"])
    page = db.get_page(page_id)
    old_letter = page["letter_id"]
    db.update_page(page_id, letter_id=target,
                   seq=len(db.pages_for(target)) + 1)
    db.resequence(old_letter, [row["id"] for row in db.pages_for(old_letter)])
    flash("Sheet moved.", "ok")
    return redirect(url_for("letter_view", letter_id=target))


@app.route("/page/<int:page_id>/rotate", methods=["POST"])
def page_rotate(page_id):
    page = db.get_page(page_id)
    folders = config.paths()
    original = folders["originals"] / page["original_file"]
    degrees = int(request.form.get("degrees", 90))
    info = images.process(original, auto_crop=False, tone="auto", rotate=degrees)
    db.update_page(page_id, processed_file=info["processed_file"],
                   thumb_file=info["thumb_file"], width=info["width"],
                   height=info["height"])
    flash("Rotated. Run text recognition again for this sheet.", "ok")
    return redirect(url_for("letter_view", letter_id=page["letter_id"]))


@app.route("/page/<int:page_id>/reprocess", methods=["POST"])
def page_reprocess(page_id):
    page = db.get_page(page_id)
    folders = config.paths()
    original = folders["originals"] / page["original_file"]
    info = images.process(original,
                          auto_crop=request.form.get("auto_crop") == "on",
                          tone=request.form.get("tone", "auto"))
    db.update_page(page_id, processed_file=info["processed_file"],
                   thumb_file=info["thumb_file"], width=info["width"],
                   height=info["height"])
    flash("Image reprocessed from the untouched original.", "ok")
    return redirect(url_for("letter_view", letter_id=page["letter_id"]))


@app.route("/page/<int:page_id>/delete", methods=["POST"])
def page_delete(page_id):
    page = db.get_page(page_id)
    letter_id = page["letter_id"]
    db.delete_page(page_id)
    db.resequence(letter_id, [row["id"] for row in db.pages_for(letter_id)])
    flash("Sheet removed.", "ok")
    return redirect(url_for("letter_view", letter_id=letter_id))


# --------------------------------------------------------------------------
# Text recognition
# --------------------------------------------------------------------------

def _is_human_work(page) -> bool:
    """Has a person put their own words into this sheet?

    Machine recognition must never quietly overwrite that. Retyping a
    letter takes twenty minutes; re-running OCR takes two seconds.
    """
    return bool(page["ocr_status"] == "manual"
                or (page["reviewed"] and (page["ocr_text"] or "").strip()))


def _ocr_page(page, engine: str) -> dict:
    folders = config.paths()
    path = folders["processed"] / page["processed_file"]
    if not path.is_file():
        path = folders["originals"] / page["original_file"]
    result = ocr.recognise(path, engine=engine)
    db.update_page(
        page["id"], ocr_text=result.get("text", ""),
        ocr_engine=result.get("engine", ""),
        ocr_confidence=result.get("confidence", 0.0),
        ocr_words=ocr.words_json(result),
        ocr_status=result.get("status", "failed"), reviewed=0,
    )
    return result


@app.route("/page/<int:page_id>/ocr", methods=["POST"])
def page_ocr(page_id):
    page = db.get_page(page_id)
    if _is_human_work(page) and request.form.get("force") != "1":
        flash("That sheet has a transcription you wrote or checked yourself, so "
              "it was left alone. Use 'Re-read (discards my text)' if you really "
              "want the machine to replace it.", "warn")
        return redirect(url_for("letter_view", letter_id=page["letter_id"])
                        + f"#page-{page_id}")
    result = _ocr_page(page, request.form.get("engine", "auto"))
    if result.get("status") == "failed":
        flash(f"Text recognition failed: {result.get('error', 'unknown error')}", "warn")
    else:
        flash(f"Read with {result['engine']}"
              + (f" (confidence {result['confidence']}%)" if result.get("confidence") else "")
              + ". Please check it against the image.", "ok")
    return redirect(url_for("letter_view", letter_id=page["letter_id"]) + f"#page-{page_id}")


@app.route("/letter/<int:letter_id>/ocr", methods=["POST"])
def letter_ocr(letter_id):
    engine = request.form.get("engine", "auto")
    force = request.form.get("force") == "on"
    read, protected = 0, 0
    for page in db.pages_for(letter_id):
        if _is_human_work(page) and not force:
            protected += 1
            continue
        _ocr_page(page, engine)
        read += 1

    if protected:
        flash(f"Read {read} sheet(s). {protected} sheet(s) you had already "
              "corrected were left untouched.", "ok")
    _suggest_date(letter_id)
    return redirect(url_for("letter_view", letter_id=letter_id))


def _suggest_date(letter_id: int) -> None:
    """Offer a date found in the text, but only for a letter with none.

    It is recorded as coming from the letter, and flagged for confirmation --
    a date quoted inside a letter is easily mistaken for the dateline.
    """
    letter = db.get_letter(letter_id)
    if not letter or letter["date_sent"]:
        return
    combined = "\n".join(page["ocr_text"] or "" for page in db.pages_for(letter_id))
    guess = dates.best_guess(combined)
    if not guess:
        return
    db.update_letter(letter_id, date_sent=guess["iso"],
                     date_precision=guess["precision"],
                     date_display=guess["text"], date_source="detected",
                     date_basis="letter")
    # This also runs from background jobs, where there is no page to flash to.
    if has_request_context():
        flash("Date read from the letter: "
              f"{dates.format_display(guess['iso'], guess['precision'])}"
              " — please check it against the image.", "ok")


def _bulk_ocr(engine: str, only_pending: bool):
    try:
        pages = db.all_pages()
        if only_pending:
            pages = [page for page in pages
                     if page["ocr_status"] in ("pending", "failed")
                     and not (page["ocr_text"] or "").strip()]
        # Never let a batch job overwrite work a person did by hand.
        protected = [page for page in pages if _is_human_work(page)]
        pages = [page for page in pages if not _is_human_work(page)]

        set_job(running=True, kind="ocr", total=len(pages), done=0,
                message="Starting text recognition…", result=None)
        touched_letters = set()
        for index, page in enumerate(pages, start=1):
            set_job(done=index - 1,
                    message=f"Reading sheet {index} of {len(pages)}…")
            try:
                _ocr_page(page, engine)
                touched_letters.add(page["letter_id"])
            except Exception:
                traceback.print_exc()
        for letter_id in touched_letters:
            _suggest_date(letter_id)

        message = f"Finished reading {len(pages)} sheet{'' if len(pages) == 1 else 's'}."
        if protected:
            message += (f" {len(protected)} sheet(s) you had already corrected "
                        "were left untouched.")
        set_job(running=False, done=len(pages), message=message,
                result={"pages": len(pages), "protected": len(protected)})
    except Exception as exc:
        traceback.print_exc()
        set_job(running=False, message=f"Text recognition stopped: {exc}")


@app.route("/ocr/all", methods=["GET", "POST"])
def run_all_ocr():
    if JOB["running"]:
        flash("Something is already running.", "warn")
        return redirect(url_for("index"))
    engine = request.values.get("engine", "auto")
    only_pending = request.values.get("scope", "pending") == "pending"
    threading.Thread(target=_bulk_ocr, args=(engine, only_pending), daemon=True).start()
    return redirect(url_for("progress_page"))


@app.route("/review")
def review():
    queue = []
    for letter in db.all_letters():
        for page in db.pages_for(letter["id"]):
            if page["reviewed"]:
                continue
            if page["ocr_status"] in ("low_confidence", "failed") or not (page["ocr_text"] or "").strip():
                queue.append({"letter": letter, "page": page,
                              "date_label": dates.format_display(
                                  letter["date_sent"], letter["date_precision"])})
    return render_template("review.html", queue=queue)


# --------------------------------------------------------------------------
# Build
# --------------------------------------------------------------------------

def _build_job(filename: str):
    try:
        set_job(running=True, kind="build", total=0, done=0,
                message="Preparing…", result=None)
        result = pdfbuild.build(config.paths()["output"] / filename,
                                on_progress=lambda text: set_job(message=text))
        set_job(running=False, message="The PDF is ready.", result=result)
    except Exception as exc:
        traceback.print_exc()
        set_job(running=False, message=f"Build failed: {exc}", result=None)


@app.route("/build", methods=["POST"])
def build_pdf():
    if JOB["running"]:
        flash("Something is already running.", "warn")
        return redirect(url_for("index"))
    stamp = datetime.now().strftime("%Y-%m-%d")
    raw = (config.load_settings().get("collection_title") or "family-letters")
    slug = "".join(char if char.isalnum() else "-" for char in raw.lower()).strip("-")
    filename = f"{slug or 'family-letters'}-{stamp}.pdf"
    threading.Thread(target=_build_job, args=(filename,), daemon=True).start()
    return redirect(url_for("progress_page"))


@app.route("/progress")
def progress_page():
    return render_template("progress.html", job=JOB)


@app.route("/progress.json")
def progress_json():
    return jsonify(JOB)


@app.route("/output")
def output_list():
    folder = config.paths()["output"]
    files = sorted(folder.glob("*.pdf"), key=lambda item: item.stat().st_mtime, reverse=True)
    return render_template("output.html", files=[
        {"name": item.name,
         "size_mb": round(item.stat().st_size / (1024 * 1024), 1),
         "when": datetime.fromtimestamp(item.stat().st_mtime).strftime("%d %b %Y, %H:%M")}
        for item in files], folder=str(folder))


@app.route("/download/<path:name>")
def download(name):
    return send_from_directory(config.paths()["output"], name, as_attachment=True)


# --------------------------------------------------------------------------
# Export (plain files, so the archive outlives this app)
# --------------------------------------------------------------------------

@app.route("/export/csv")
def export_csv():
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["letter_id", "date", "date_precision", "date_basis", "postmark",
                     "date_as_written", "sender", "recipient", "place", "sheet",
                     "kind", "image_file", "ocr_engine", "confidence", "status", "text"])
    for letter in db.all_letters():
        for page in db.pages_for(letter["id"]):
            writer.writerow([letter["id"], letter["date_sent"], letter["date_precision"],
                             letter["date_basis"], letter["postmark"],
                             letter["date_display"], letter["sender"], letter["recipient"],
                             letter["place"], page["seq"], page["kind"],
                             page["original_file"],
                             page["ocr_engine"], page["ocr_confidence"],
                             page["ocr_status"], (page["ocr_text"] or "").replace("\n", " / ")])
    return Response(buffer.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=letters.csv"})


@app.route("/export/text")
def export_text():
    parts = []
    for letter in db.all_letters():
        label = dates.format_display(letter["date_sent"], letter["date_precision"])
        header = f"{'=' * 70}\n{label}\n"
        people = " to ".join(part for part in (letter["sender"], letter["recipient"]) if part)
        if people:
            header += f"{people}\n"
        if letter["place"]:
            header += f"{letter['place']}\n"
        header += "=" * 70
        body = "\n\n".join((page["ocr_text"] or "").strip()
                           for page in db.pages_for(letter["id"]))
        parts.append(f"{header}\n\n{body}\n")
    payload = "\n\n".join(parts)
    return Response(payload, mimetype="text/plain; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=letters.txt"})


@app.route("/export/json")
def export_json():
    payload = []
    for letter in db.all_letters():
        payload.append({
            "id": letter["id"],
            "date_sent": letter["date_sent"],
            "date_precision": letter["date_precision"],
            "date_as_written": letter["date_display"],
            "date_basis": letter["date_basis"],
            "postmark": letter["postmark"],
            "sender": letter["sender"], "recipient": letter["recipient"],
            "place": letter["place"], "notes": letter["notes"],
            "sheets": [{"seq": page["seq"], "kind": page["kind"],
                        "image": page["original_file"],
                        "text": page["ocr_text"], "engine": page["ocr_engine"],
                        "confidence": page["ocr_confidence"]}
                       for page in db.pages_for(letter["id"])],
        })
    return Response(json.dumps(payload, indent=2, ensure_ascii=False),
                    mimetype="application/json",
                    headers={"Content-Disposition": "attachment; filename=letters.json"})


# --------------------------------------------------------------------------
# Settings and files
# --------------------------------------------------------------------------

@app.route("/settings", methods=["GET", "POST"])
def settings_view():
    if request.method == "POST":
        # Check a new archive folder before committing to it. Saving a path
        # that cannot be opened would lock the archivist out of the very
        # page they need in order to correct it.
        wanted = request.form.get("archive_dir", "").strip()
        current = config.load_settings().get("archive_dir", "").strip()
        if wanted and wanted != current:
            candidate = Path(wanted).expanduser()
            if not (candidate.is_dir() or candidate.parent.is_dir()) \
                    or not config.usable(candidate):
                flash(f"'{wanted}' cannot be used as the archive folder — it "
                      "does not exist, or nothing can be written into it. "
                      "The archive folder was left as it was.", "warn")
                wanted = current

        config.save_settings({
            "collection_title": request.form.get("collection_title", "").strip(),
            "collection_subtitle": request.form.get("collection_subtitle", "").strip(),
            "compiled_by": request.form.get("compiled_by", "").strip(),
            "archive_dir": wanted,
            "tesseract_path": request.form.get("tesseract_path", "").strip(),
            "anthropic_api_key": request.form.get("anthropic_api_key", "").strip(),
            "anthropic_model": request.form.get("anthropic_model", "").strip()
                               or "claude-sonnet-4-5",
            "handwriting_confidence_threshold": int(
                request.form.get("handwriting_confidence_threshold", 70) or 70),
        })
        db.init_db()
        flash("Settings saved.", "ok")
        return redirect(url_for("settings_view"))
    return render_template("settings.html", settings=config.load_settings(),
                           tesseract_found=ocr.find_tesseract(),
                           tesseract=ocr.tesseract_ready(), claude=ocr.claude_ready(),
                           archive_dir=str(config.paths()["root"]))


def _serve_image(folder, name, fallback=None):
    """Serve an image, telling the browser to check for a newer copy.

    Rotating or reprocessing a sheet writes a new file under the same name.
    Without this the browser keeps showing the old picture and it looks as
    though the button did nothing.
    """
    path = Path(folder) / name
    if not path.is_file() and fallback is not None:
        folder, name = fallback, Path(name).name
        if not (Path(folder) / name).is_file():
            abort(404)
    response = send_from_directory(folder, name)
    response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


@app.route("/img/thumb/<path:name>")
def img_thumb(name):
    return _serve_image(config.paths()["thumbs"], name)


@app.route("/img/page/<path:name>")
def img_page(name):
    # An image that has been taken in but not yet cleaned up falls back to
    # the original, so nothing shows as a broken picture mid-import.
    return _serve_image(config.paths()["processed"], name,
                        fallback=config.paths()["originals"])


@app.route("/img/original/<path:name>")
def img_original(name):
    return _serve_image(config.paths()["originals"], name)


# --------------------------------------------------------------------------
# When things go wrong, say something a person can act on
# --------------------------------------------------------------------------

@app.errorhandler(413)
def too_much_at_once(error):
    return render_template(
        "problem.html",
        title="That batch was too big to send in one go",
        detail="The app accepts up to 2 GB at a time, which is several hundred "
               "phone photos. Add them in smaller batches — fifty at a time is "
               "comfortable, and you can add as many batches as you like.",
        technical="", back=url_for("index")), 413


@app.errorhandler(404)
def not_here(error):
    return render_template(
        "problem.html",
        title="That page is not part of the app",
        detail="If you followed a link from inside the app, this is a bug worth "
               "reporting. Otherwise, head back to the library.",
        technical="", back=url_for("index")), 404


@app.errorhandler(Exception)
def something_broke(error):
    from werkzeug.exceptions import HTTPException
    if isinstance(error, HTTPException) and error.code not in (500,):
        return error
    traceback.print_exc()
    detail = ("Nothing in your archive has been lost — the images and the "
              "catalogue are files on disk and are still there. Going back and "
              "trying again usually works.")
    root = config.paths()["root"] if _archive_reachable() else None
    if root is None:
        detail = ("The archive folder cannot be reached. If it lives on a USB "
                  "or network drive, plug it back in; otherwise set a new "
                  "folder in Settings.")
    return render_template(
        "problem.html", title="Something went wrong",
        detail=detail, technical=f"{error.__class__.__name__}: {error}",
        back=url_for("index")), 500


def _archive_reachable() -> bool:
    try:
        config.paths()
        return True
    except OSError:
        return False


@app.template_filter("nl2br")
def nl2br(value):
    return (value or "").replace("\n", "<br>")


def _free_port(preferred: int = 5000) -> int | None:
    """Find a port to listen on.

    Port 5000 is popular, and a second copy of this app is the likeliest
    thing already sitting on it. Rather than dying with a stack trace,
    move along to the next one and say so.
    """
    import socket
    for port in range(preferred, preferred + 12):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return None


def main():
    try:
        folders = config.paths()
        db.init_db()
    except OSError as exc:
        print("=" * 62)
        print("  Letter Archivist could not open its archive folder.")
        print()
        for line in str(exc).splitlines():
            print(f"  {line}")
        print()
        print("  Your letters are not affected -- this is only about where")
        print("  the app keeps them, and nothing has been moved or deleted.")
        print("=" * 62)
        input("  Press Enter to close. ")
        return 1

    port = _free_port()
    if port is None:
        print("  Every port from 5000 to 5011 is busy. Restart the computer,")
        print("  or close whatever is using them, and try again.")
        input("  Press Enter to close. ")
        return 1

    address = f"http://127.0.0.1:{port}"
    print("=" * 62)
    print("  Letter Archivist")
    print(f"  Archive folder : {folders['root']}")
    print(f"  Tesseract      : {'found' if ocr.tesseract_ready() else 'NOT FOUND -- see INSTRUCTIONS.txt'}")
    print(f"  Handwriting    : {'ready' if ocr.claude_ready() else 'off (add an API key in Settings)'}")
    print(f"  HEIC photos    : {'readable' if images.HEIF_READY else 'needs pillow-heif (see INSTRUCTIONS.txt)'}")
    if port != 5000:
        print(f"  Port 5000 was busy -- another copy may already be running.")
    print(f"  Open your browser at {address}")
    print("  Press Ctrl+C in this window to stop.")
    print("=" * 62)
    threading.Timer(1.5, lambda: webbrowser.open(address)).start()
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main() or 0)
