"""In-memory photo preparation. Photos are never written to disk."""

from __future__ import annotations

import base64
import io
import logging

from PIL import Image, ImageOps

log = logging.getLogger(__name__)

MAX_SIDE = 2048
JPEG_QUALITY = 85
MAX_PIXELS = 25_000_000  # ~25 MP; protects the 256 MB container from huge images
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


class ImageTooLarge(ValueError):
    pass


def _open(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    if img.width * img.height > MAX_PIXELS:
        raise ImageTooLarge(f"{img.width}x{img.height}")
    if img.format == "JPEG":
        img.draft("RGB", (MAX_SIDE, MAX_SIDE))  # decode JPEG directly at reduced size
    img = ImageOps.exif_transpose(img)
    img = img.convert("RGB")
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    return img


# No UPC-E: its 6-digit symbol gave a false positive on a real label photo (a 1-px stripe of an
# EAN-13 read as UPC-E -> a different product), and EU retail packs practically never use it.
# A photo barcode overrides the model's reading, so a wrong one is worse than none.
BARCODE_FORMATS = ("EAN13", "EAN8", "UPCA")


def _barcode_of(img: Image.Image) -> str | None:
    try:
        import zxingcpp
    except ImportError:  # optional: the model may still read digits
        return None
    try:
        formats = [getattr(zxingcpp.BarcodeFormat, name) for name in BARCODE_FORMATS]
        for result in zxingcpp.read_barcodes(img, formats=formats):
            text = result.text.strip()
            if text.isascii() and text.isdigit() and 8 <= len(text) <= 14:
                return text
    except Exception as e:  # decoding problems must not break food logging
        log.warning("barcode decode failed: %s", type(e).__name__)
    return None


def prepare(data: bytes) -> tuple[str, str | None]:
    """One decode: (base64 JPEG ≤2048 px without EXIF/GPS, barcode digits or None)."""
    img = _open(data)
    barcode = _barcode_of(img)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=JPEG_QUALITY)
    return base64.b64encode(out.getvalue()).decode("ascii"), barcode


def prepare_jpeg_b64(data: bytes) -> str:
    return prepare(data)[0]


def find_barcode(data: bytes) -> str | None:
    return _barcode_of(_open(data))
