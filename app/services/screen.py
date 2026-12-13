"""The background picture of a kiosk screen (FR-25).

The bytes live in the `kiosks` row, not on disk: a free host gives no permanent
disk, and one restart must not lose the picture. Every upload is decoded,
downscaled and re-encoded, so a 5 MB phone photo becomes a small WebP and a
file that is not a picture fails before anything is written.
"""

import io

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_BYTES = 5 * 1024 * 1024
MAX_WIDTH = 1600
MAX_HEIGHT = 900
QUALITY = 80
ACCEPTED = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
STORED_MIME = "image/webp"

TYPE_ERROR = "The image must be a JPEG, PNG or WebP file."
SIZE_ERROR = "The image must be 5 MB or smaller."


class ImageError(Exception):
    """The upload cannot be used. The message goes to the form."""


def prepare(raw: bytes) -> tuple[bytes, str]:
    """Return (small WebP bytes, mime). Raise ImageError on anything else."""
    if not raw:
        raise ImageError("Choose an image file.")
    if len(raw) > MAX_BYTES:
        raise ImageError(SIZE_ERROR)

    try:
        with Image.open(io.BytesIO(raw)) as opened:
            kind = (opened.format or "").upper()
            if kind not in ACCEPTED:
                raise ImageError(TYPE_ERROR)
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
