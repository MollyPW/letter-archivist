"""Text recognition.

Two engines, because old family letters are usually a mix:

  tesseract -- free, offline, excellent on typed and typewritten pages,
               and it reports the position of every word, which is what
               makes the image section of the PDF searchable.

  claude    -- an Anthropic vision model, used for handwriting, which
               Tesseract cannot read. Needs an API key and an internet
               connection. Returns text but no word positions, so the
               searchable layer for those pages is added as a whole-page
               block instead of word by word.

'auto' runs Tesseract first and escalates to Claude only when Tesseract's
confidence says the page is probably handwritten -- so you never spend an
API call on a page that OCR already read correctly.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
from pathlib import Path

import pytesseract
from PIL import Image

from . import config

WINDOWS_GUESSES = [
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
    os.path.expandvars(r"%USERPROFILE%\AppData\Local\Tesseract-OCR\tesseract.exe"),
]


def find_tesseract() -> str | None:
    configured = config.load_settings().get("tesseract_path", "").strip()
    if configured and Path(configured).is_file():
        return configured
    on_path = shutil.which("tesseract")
    if on_path:
        return on_path
    for guess in WINDOWS_GUESSES:
        if guess and Path(guess).is_file():
            return guess
    return None


def tesseract_ready() -> bool:
    path = find_tesseract()
    if not path:
        return False
    pytesseract.pytesseract.tesseract_cmd = path
    try:
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def claude_ready() -> bool:
    settings = config.load_settings()
    key = settings.get("anthropic_api_key", "").strip() or os.environ.get(
        "ANTHROPIC_API_KEY", ""
    ).strip()
    if not key:
        return False
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    return True


# --------------------------------------------------------------------------
# Tesseract
# --------------------------------------------------------------------------

def run_tesseract(image_path: Path, lang: str = "eng") -> dict:
    if not tesseract_ready():
        return {"status": "failed", "engine": "tesseract", "text": "",
                "confidence": 0.0, "words": [],
                "error": "Tesseract is not installed or could not be found."}

    image = Image.open(image_path)
    try:
        data = pytesseract.image_to_data(
            image, lang=lang, output_type=pytesseract.Output.DICT,
            config="--oem 3 --psm 6",
        )
    except Exception as exc:  # pragma: no cover - depends on local install
        return {"status": "failed", "engine": "tesseract", "text": "",
                "confidence": 0.0, "words": [], "error": str(exc)}

    words, confidences = [], []
    lines: dict = {}
    for index, raw in enumerate(data["text"]):
        text = (raw or "").strip()
        conf = float(data["conf"][index])
        if not text or conf < 0:
            continue
        confidences.append(conf)
        word = {
            "text": text,
            "left": int(data["left"][index]),
            "top": int(data["top"][index]),
            "width": int(data["width"][index]),
            "height": int(data["height"][index]),
        }
        words.append(word)
        key = (data["block_num"][index], data["par_num"][index], data["line_num"][index])
        lines.setdefault(key, []).append(text)

    text = "\n".join(" ".join(parts) for _, parts in sorted(lines.items()))
    mean_conf = sum(confidences) / len(confidences) if confidences else 0.0

    threshold = float(config.load_settings().get("handwriting_confidence_threshold", 70))
    # A page that yields almost no words, or words Tesseract has little faith
    # in, is nearly always handwriting.
    if len(words) < 8 or mean_conf < threshold:
        status = "low_confidence"
    else:
        status = "ok"

    return {"status": status, "engine": "tesseract", "text": text,
            "confidence": round(mean_conf, 1), "words": words,
            "image_width": image.width, "image_height": image.height}


# --------------------------------------------------------------------------
# Claude vision (handwriting)
# --------------------------------------------------------------------------

TRANSCRIPTION_PROMPT = """You are transcribing a scanned page from a family's \
personal letter collection for a preservation archive.

Transcribe the handwriting exactly as written. Rules:
- Preserve the original line breaks, paragraph breaks, spelling, punctuation \
and abbreviations. Do not modernise or correct anything.
- Keep the dateline, salutation, closing and signature on their own lines.
- If a word is genuinely illegible, write [illegible]. If you can make a \
reasonable guess, write it as [word?].
- If text runs up a margin or is written sideways, transcribe it at the end \
under the heading [margin].
- Do not add commentary, headings, or a summary. Output the transcription only."""


def run_claude(image_path: Path) -> dict:
    settings = config.load_settings()
    key = settings.get("anthropic_api_key", "").strip() or os.environ.get(
        "ANTHROPIC_API_KEY", ""
    ).strip()
    if not key:
        return {"status": "failed", "engine": "claude", "text": "", "confidence": 0.0,
                "words": [], "error": "No Anthropic API key is saved in Settings."}
    try:
        import anthropic
    except ImportError:
        return {"status": "failed", "engine": "claude", "text": "", "confidence": 0.0,
                "words": [], "error": "The 'anthropic' package is not installed. "
                                      "Run: pip install anthropic"}

    # Keep the upload small; the API caps image size and the model does not
    # need full resolution to read handwriting.
    image = Image.open(image_path).convert("RGB")
    if max(image.size) > 1600:
        scale = 1600 / max(image.size)
        image = image.resize((int(image.width * scale), int(image.height * scale)))
    import io
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=85)
    encoded = base64.standard_b64encode(buffer.getvalue()).decode()

    try:
        client = anthropic.Anthropic(api_key=key)
        response = client.messages.create(
            model=settings.get("anthropic_model", "claude-sonnet-4-5"),
            max_tokens=4000,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "image",
                     "source": {"type": "base64", "media_type": "image/jpeg",
                                "data": encoded}},
                    {"type": "text", "text": TRANSCRIPTION_PROMPT},
                ],
            }],
        )
        text = "".join(block.text for block in response.content
                       if getattr(block, "type", "") == "text").strip()
    except Exception as exc:
        return {"status": "failed", "engine": "claude", "text": "", "confidence": 0.0,
                "words": [], "error": str(exc)}

    if not text:
        return {"status": "failed", "engine": "claude", "text": "", "confidence": 0.0,
                "words": [], "error": "The model returned no text."}

    # Machine transcription of handwriting always deserves a human read-through,
    # so it lands in the review queue rather than being marked done.
    return {"status": "low_confidence", "engine": "claude", "text": text,
            "confidence": 0.0, "words": [],
            "image_width": image.width, "image_height": image.height}


# --------------------------------------------------------------------------
# Dispatcher
# --------------------------------------------------------------------------

def recognise(image_path: Path, engine: str = "auto") -> dict:
    """engine: auto | tesseract | claude"""
    if engine == "claude":
        return run_claude(image_path)
    result = run_tesseract(image_path)
    if engine == "tesseract":
        return result
    # auto
    if result["status"] in ("low_confidence", "failed") and claude_ready():
        fallback = run_claude(image_path)
        if fallback["status"] != "failed":
            fallback["note"] = (
                f"Tesseract confidence was {result['confidence']}; "
                "read as handwriting by Claude."
            )
            return fallback
    return result


def words_json(result: dict) -> str:
    payload = {
        "words": result.get("words", []),
        "image_width": result.get("image_width", 0),
        "image_height": result.get("image_height", 0),
    }
    return json.dumps(payload)
