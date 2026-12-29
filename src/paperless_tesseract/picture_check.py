"""
Whether a picture has any text in it, from a quick look.

Photographs need no text recognition, scans and photographed documents do, and
both arrive as JPEG files. Tesseract is run over a reduced copy, whichever way
it lies; only if it reads nothing, once more over a larger one, for the small
labels of a plan.

In doubt the answer is yes: that costs some seconds of recognition, a wrong no
would keep a document out of the search. Measured on photographs and on scans
that were turned, tilted, inverted, of low resolution or photographed lying on
a table, all pictures this says no to had nothing for the complete recognition
to read either.
"""

from __future__ import annotations

import csv
import io
import logging
import subprocess
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from PIL import Image
from PIL import ImageOps

from documents.utils import maybe_override_pixel_limit

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger("paperless.parsing.tesseract")

# The longer side of the copies, in pixels.
_LOOKS = (1600, 3200)
# Of one word, in percent, and from where on a single one is enough.
_MIN_CONFIDENCE = 60
_CLEAR = 85
_MIN_LETTERS = 3
_TIMEOUT = 60
_TURNS = (
    Image.Transpose.ROTATE_90,
    Image.Transpose.ROTATE_180,
    Image.Transpose.ROTATE_270,
)


def picture_has_text(path: Path, language: str) -> bool:
    try:
        maybe_override_pixel_limit()
        with Image.open(path) as image:
            if image.format == "TIFF" and getattr(image, "n_frames", 1) > 1:
                # Several pages: that is a scanner's work.
                return True
            longest = max(image.size)
            # Reads large JPEG files several times faster.
            image.draft("L", (_LOOKS[-1], _LOOKS[-1]))
            image = ImageOps.exif_transpose(image)
            if image.has_transparency_data:
                # On gray, black text can be seen as well as white text.
                image = image.convert("RGBA")
                background = Image.new("RGBA", image.size, (128, 128, 128, 255))
                image = Image.alpha_composite(background, image)
            gray = image.convert("L")
        for look, side in enumerate(_LOOKS):
            if look and longest <= _LOOKS[look - 1]:
                break  # there is no more detail to see
            copy = gray.copy()
            copy.thumbnail((side, side), Image.Resampling.LANCZOS)
            # Most scans are upright. Otherwise all other ways at once.
            if _is_text(_words(copy, language)):
                return True
            with ThreadPoolExecutor(3) as pool:
                turned = pool.map(
                    lambda turn: _words(copy.transpose(turn), language),
                    _TURNS,
                )
                if any(_is_text(words) for words in list(turned)):
                    return True
    except Exception as e:
        logger.info(f"Could not check {path.name} for text, recognizing it: {e}")
        return True
    return False


def _is_text(words: list[float]) -> bool:
    """
    Grass, waves or grain are now and then taken for a word, but not for two
    the same way up, and not for a clear one.
    """
    return len(words) >= 2 or any(sure >= _CLEAR for sure in words)


def _words(image: Image.Image, language: str) -> list[float]:
    """How sure Tesseract is of each word it reads in the picture as it lies."""
    buffer = io.BytesIO()
    image.save(buffer, "PNG", compress_level=1)
    result = subprocess.run(
        # 11: any text, in no particular order.
        ["tesseract", "-", "-", "-l", language, "--psm", "11", "--dpi", "200", "tsv"],
        input=buffer.getvalue(),
        capture_output=True,
        timeout=_TIMEOUT,
        check=True,
    ).stdout.decode("utf-8", errors="replace")
    rows = csv.DictReader(io.StringIO(result), delimiter="\t", quoting=csv.QUOTE_NONE)
    return [
        float(row["conf"])
        for row in rows
        if float(row["conf"]) >= _MIN_CONFIDENCE
        and sum(c.isalnum() for c in row["text"] or "") >= _MIN_LETTERS
    ]
