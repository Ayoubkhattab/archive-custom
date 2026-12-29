"""
To show the first page of a PDF, the viewer has to find it in the page tree.
OCRmyPDF and Ghostscript leave one small object per page between the images, all
over the file, so that the whole file has to be fetched for it. Kept together in
object streams (still PDF/A-2), a few hundred KB are enough.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger("paperless.parsing")

# A smaller file is fetched in a moment anyway.
MIN_SIZE = 1_000_000


def group_page_index(path: Path) -> bool:
    """Rewrites the PDF in place. True if it was changed."""
    import pikepdf

    path = Path(path)
    if path.stat().st_size < MIN_SIZE:
        return False
    rewritten = path.with_name(path.name + ".layout")
    try:
        with pikepdf.open(path) as pdf:
            if pdf.is_encrypted or len(pdf.pages) < 2:
                return False
            pdf.save(
                rewritten,
                object_stream_mode=pikepdf.ObjectStreamMode.generate,
            )
        os.replace(rewritten, path)
        return True
    except Exception as e:
        # The file as it is can be read too, only more slowly.
        logger.warning(f"Could not rearrange {path.name}: {e}")
        return False
    finally:
        rewritten.unlink(missing_ok=True)
