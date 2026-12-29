"""
Scans are often saved as pages of enormous size (a photo of a book page at
"72 DPI" is a page over a metre tall). Anything that renders such a page at a
fixed DPI makes an image of hundreds of megapixels.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path

logger = logging.getLogger("paperless.parsing")


def largest_page_inches(pdf: Path, *, first_only=False) -> tuple[float, float] | None:
    """Width and height of the largest page, or None if it can't be read."""
    import pikepdf

    try:
        with pikepdf.open(pdf) as document:
            pages = document.pages[:1] if first_only else document.pages
            sizes = []
            for page in pages:
                x0, y0, x1, y1 = (float(value) for value in page.mediabox)
                unit = float(page.obj.get("/UserUnit", 1)) / 72
                sizes.append((abs(x1 - x0) * unit, abs(y1 - y0) * unit))
    except Exception as e:
        logger.debug(f"Could not read the page sizes of {pdf}: {e}")
        return None
    return max(sizes, key=lambda size: size[0] * size[1], default=None)


def capped_dpi(size: tuple[float, float] | None, dpi: int, max_pixels: int) -> int:
    """The given DPI, lowered so that a page of this size stays in the limit."""
    if not size or size[0] <= 0 or size[1] <= 0:
        return dpi
    return max(1, min(dpi, int(math.sqrt(max_pixels / (size[0] * size[1])))))
