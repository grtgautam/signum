"""The background picture of a kiosk screen (FR-25).

The bytes live in the `kiosks` row, not on disk: a free host gives no permanent
disk, and one restart must not lose the picture. Every upload is decoded,
downscaled and re-encoded, so a 5 MB phone photo becomes a small WebP and a
file that is not a picture fails before anything is written.
"""

import io
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_BYTES = 5 * 1024 * 1024
MAX_WIDTH = 1600
MAX_HEIGHT = 900
# Pixel cap checked from the header, before decoding: a small file
# can declare enormous dimensions (decompression bomb), and the
# stored picture is at most 1600x900 anyway.
MAX_PIXELS = 40_000_000
MAX_SIDE = 12_000
QUALITY = 80
ACCEPTED = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")
STORED_MIME = "image/webp"

TYPE_ERROR = "The image must be a JPEG, PNG or WebP file."
SIZE_ERROR = "The image must be 5 MB or smaller."

# A company logo is small: it sits in the kiosk header at about 44 px high.
MAX_LOGO_BYTES = 2 * 1024 * 1024
MAX_LOGO_SIDE = 512
MAX_LOGO_PIXELS = 16_000_000
MAX_LOGO_INPUT_SIDE = 8_000
LOGO_QUALITY = 85
LOGO_TYPE_ERROR = "The logo must be a JPEG, PNG or WebP file."
LOGO_SIZE_ERROR = "The logo must be 2 MB or smaller."


def _open(raw: bytes):
    # Our explicit pixel cap below decides; Pillow's own warning at
    # a different threshold would only add noise before it runs.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        return Image.open(io.BytesIO(raw))


def _check_pixels(opened, *, max_pixels: int, max_side: int, message: str) -> None:
    # Refuse a picture with zero, huge or too many pixels.
    width, height = opened.size
    if width <= 0 or height <= 0 or width > max_side or height > max_side \
            or width * height > max_pixels:
        raise ImageError(message)


class ImageError(Exception):
    """The upload cannot be used. The message goes to the form."""


def check_filename(filename: str | None, message: str) -> None:
    """Refuse a file whose name does not carry an accepted image extension."""
    if not filename:
        return
    if not filename.strip().lower().endswith(SUFFIXES):
        raise ImageError(message)


def prepare(raw: bytes, filename: str | None = None) -> tuple[bytes, str]:
    """Return (small WebP bytes, mime). Raise ImageError on anything else."""
    if not raw:
        raise ImageError("Choose an image file.")
    check_filename(filename, TYPE_ERROR)
    if len(raw) > MAX_BYTES:
        raise ImageError(SIZE_ERROR)

    try:
        with _open(raw) as opened:
            kind = (opened.format or "").upper()
            if kind not in ACCEPTED:
                raise ImageError(TYPE_ERROR)
            _check_pixels(opened, max_pixels=MAX_PIXELS, max_side=MAX_SIDE,
                          message="The image is too large. Use a smaller picture.")
            opened.load()
            picture = ImageOps.exif_transpose(opened)
            picture = picture.convert("RGB")
            # thumbnail() only shrinks: a small picture keeps its own size.
            picture.thumbnail((MAX_WIDTH, MAX_HEIGHT), Image.LANCZOS)
            out = io.BytesIO()
            picture.save(out, format="WEBP", quality=QUALITY, method=4)
    except ImageError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ImageError(TYPE_ERROR) from exc

    if out.tell() > MAX_BYTES:
        raise ImageError(SIZE_ERROR)
    return out.getvalue(), STORED_MIME


def prepare_logo(raw: bytes, filename: str | None = None) -> tuple[bytes, str]:
    """Return (small WebP logo bytes, mime). Keep transparency when present."""
    if not raw:
        raise ImageError("Choose a logo file.")
    check_filename(filename, LOGO_TYPE_ERROR)
    if len(raw) > MAX_LOGO_BYTES:
        raise ImageError(LOGO_SIZE_ERROR)

    try:
        with _open(raw) as opened:
            kind = (opened.format or "").upper()
            if kind not in ACCEPTED:
                raise ImageError(LOGO_TYPE_ERROR)
            _check_pixels(opened, max_pixels=MAX_LOGO_PIXELS,
                          max_side=MAX_LOGO_INPUT_SIDE,
                          message="The logo is too large. Use a smaller picture.")
            opened.load()
            picture = ImageOps.exif_transpose(opened)
            has_alpha = picture.mode in ("RGBA", "LA") or "transparency" in opened.info
            picture = picture.convert("RGBA" if has_alpha else "RGB")
            picture.thumbnail((MAX_LOGO_SIDE, MAX_LOGO_SIDE), Image.LANCZOS)
            out = io.BytesIO()
            picture.save(out, format="WEBP", quality=LOGO_QUALITY, method=4)
    except ImageError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ImageError(LOGO_TYPE_ERROR) from exc

    if out.tell() > MAX_LOGO_BYTES:
        raise ImageError(LOGO_SIZE_ERROR)
    return out.getvalue(), STORED_MIME
