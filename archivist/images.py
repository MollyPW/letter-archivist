"""Image intake and cleanup.

Originals are never modified. Every uploaded file is copied into
originals/ untouched; a cleaned copy for OCR and for the PDF goes into
processed/, and a small thumbnail goes into thumbnails/.

Cleanup handles both capture styles:
  * phone photos  -- page detected against the background, perspective
                     corrected, then deskewed
  * flatbed scans -- already square, so only deskew and tone correction run
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from . import config

# iPhones shoot HEIC by default. Pillow cannot read it on its own, so register
# the reader if it is installed -- and remember whether it is, so the app can
# say something useful instead of "cannot identify image file".
try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIF_READY = True
except Exception:  # pragma: no cover - depends on the local install
    HEIF_READY = False

SUPPORTED = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp", ".heic", ".heif"}
HEIF_SUFFIXES = {".heic", ".heif"}


class UnreadableImage(Exception):
    """Raised with wording meant for the person, not the log."""

# Long edge of the cleaned image. 2400px is plenty for 300dpi-equivalent
# reading of a letter-sized sheet while keeping the final PDF manageable.
MAX_EDGE = 2400
THUMB_EDGE = 500
JPEG_QUALITY = 88


def is_supported(filename: str) -> bool:
    return Path(filename).suffix.lower() in SUPPORTED


def safe_name(filename: str) -> str:
    stem = Path(filename).stem
    stem = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode()
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-") or "page"
    return stem[:60]


def natural_key(filename: str) -> list:
    """Sort IMG_2.jpg before IMG_10.jpg."""
    return [int(part) if part.isdigit() else part.lower()
            for part in re.split(r"(\d+)", str(filename))]


def _open_upright(path: Path) -> Image.Image:
    suffix = path.suffix.lower()
    if suffix in HEIF_SUFFIXES and not HEIF_READY:
        raise UnreadableImage(
            "iPhone HEIC photos need one extra package. Run setup-windows.bat "
            "again, or set your iPhone to take JPEGs "
            "(Settings > Camera > Formats > Most Compatible)."
        )
    try:
        image = Image.open(path)
        image = ImageOps.exif_transpose(image)  # honour phone rotation metadata
        return image.convert("RGB")
    except UnreadableImage:
        raise
    except Exception as exc:
        raise UnreadableImage(
            f"this file could not be opened as an image ({exc.__class__.__name__}). "
            "If it opens in Photos, try saving it again as a JPEG."
        ) from exc


def _order_corners(points: np.ndarray) -> np.ndarray:
    rect = np.zeros((4, 2), dtype="float32")
    total = points.sum(axis=1)
    rect[0] = points[np.argmin(total)]      # top-left
    rect[2] = points[np.argmax(total)]      # bottom-right
    diff = np.diff(points, axis=1)
    rect[1] = points[np.argmin(diff)]       # top-right
    rect[3] = points[np.argmax(diff)]       # bottom-left
    return rect


def _find_page(bgr: np.ndarray):
    """Return the four corners of the sheet, or None if it fills the frame."""
    height, width = bgr.shape[:2]
    scale = 900.0 / max(height, width)
    small = cv2.resize(bgr, None, fx=scale, fy=scale) if scale < 1 else bgr.copy()

    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(gray, 40, 120)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=2)

    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    frame_area = small.shape[0] * small.shape[1]
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
        area = cv2.contourArea(contour)
        # Too small to be the sheet, or so large it is just the frame border.
        if area < frame_area * 0.25 or area > frame_area * 0.985:
            continue
        approx = cv2.approxPolyDP(contour, 0.02 * cv2.arcLength(contour, True), True)
        if len(approx) == 4 and cv2.isContourConvex(approx):
            corners = approx.reshape(4, 2).astype("float32")
            if scale < 1:
                corners /= scale
            return _order_corners(corners)
    return None


def _warp(bgr: np.ndarray, corners: np.ndarray) -> np.ndarray:
    tl, tr, br, bl = corners
    width = int(max(np.linalg.norm(br - bl), np.linalg.norm(tr - tl)))
    height = int(max(np.linalg.norm(tr - br), np.linalg.norm(tl - bl)))
    if width < 50 or height < 50:
        return bgr
    target = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]],
                      dtype="float32")
    matrix = cv2.getPerspectiveTransform(corners, target)
    return cv2.warpPerspective(bgr, matrix, (width, height))


def _deskew(bgr: np.ndarray, limit: float = 12.0) -> np.ndarray:
    """Rotate small tilts out. Ignores anything beyond `limit` degrees, which
    would more likely be a misdetection than a genuinely crooked sheet."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    coords = np.column_stack(np.where(binary > 0))
    if coords.shape[0] < 100:
        return bgr
    angle = cv2.minAreaRect(coords.astype(np.float32))[-1]
    if angle > 45:
        angle -= 90
    if abs(angle) < 0.2 or abs(angle) > limit:
        return bgr
    height, width = bgr.shape[:2]
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
    return cv2.warpAffine(bgr, matrix, (width, height),
                          flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def _tone(bgr: np.ndarray, mode: str) -> np.ndarray:
    """Lift contrast so faded ink reads, without blowing out paper texture."""
    if mode == "none":
        return bgr
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    lightness, a_channel, b_channel = cv2.split(lab)
    clip = 1.5 if mode == "gentle" else 2.5
    clahe = cv2.createCLAHE(clipLimit=clip, tileGridSize=(8, 8))
    lightness = clahe.apply(lightness)
    out = cv2.cvtColor(cv2.merge((lightness, a_channel, b_channel)), cv2.COLOR_LAB2BGR)
    if mode == "strong":
        out = cv2.detailEnhance(out, sigma_s=3, sigma_r=0.15)
    return out


def _resize_long_edge(bgr: np.ndarray, max_edge: int) -> np.ndarray:
    height, width = bgr.shape[:2]
    longest = max(height, width)
    if longest <= max_edge:
        return bgr
    scale = max_edge / longest
    return cv2.resize(bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)


def process(original_path: Path, *, auto_crop: bool = True, tone: str = "auto",
            rotate: int = 0) -> dict:
    """Clean one image. Returns the processed and thumbnail filenames."""
    folders = config.paths()
    pil = _open_upright(original_path)
    bgr = cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)

    if rotate:
        turns = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180,
                 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
        if rotate % 360 in turns:
            bgr = cv2.rotate(bgr, turns[rotate % 360])

    cropped = False
    if auto_crop:
        corners = _find_page(bgr)
        if corners is not None:
            bgr = _warp(bgr, corners)
            cropped = True

    bgr = _deskew(bgr)
    bgr = _tone(bgr, "gentle" if tone == "auto" else tone)
    bgr = _resize_long_edge(bgr, MAX_EDGE)

    stem = f"{original_path.stem}"
    processed_name = f"{stem}_clean.jpg"
    thumb_name = f"{stem}_thumb.jpg"
    processed_path = folders["processed"] / processed_name
    thumb_path = folders["thumbs"] / thumb_name

    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    cleaned = Image.fromarray(rgb)
    cleaned.save(processed_path, "JPEG", quality=JPEG_QUALITY, optimize=True)

    thumb = cleaned.copy()
    thumb.thumbnail((THUMB_EDGE, THUMB_EDGE))
    thumb.save(thumb_path, "JPEG", quality=80, optimize=True)

    return {
        "processed_file": processed_name,
        "thumb_file": thumb_name,
        "width": cleaned.width,
        "height": cleaned.height,
        "auto_cropped": cropped,
    }


def store_original(file_storage) -> Path:
    """Save an uploaded file into originals/ with a collision-proof name."""
    folders = config.paths()
    suffix = Path(file_storage.filename).suffix.lower() or ".jpg"
    name = f"{safe_name(file_storage.filename)}_{uuid.uuid4().hex[:8]}{suffix}"
    destination = folders["originals"] / name
    file_storage.save(destination)
    return destination


def copy_original(source: Path) -> Path:
    """Save a file already on disk (folder import) into originals/."""
    folders = config.paths()
    suffix = source.suffix.lower() or ".jpg"
    name = f"{safe_name(source.name)}_{uuid.uuid4().hex[:8]}{suffix}"
    destination = folders["originals"] / name
    destination.write_bytes(source.read_bytes())
    return destination
