"""
Which Celery queue a task waits in.

Reading a scanned book takes minutes, storing a text file less than a second.
In one queue the small file waits for every book uploaded before it, so files
that need no text recognition have a queue of their own:

    urgent  files a user moved to the front
    fast    everything that is read without text recognition
    pictures  images, until it is known whether they have any text
    celery  scans (and all other tasks; Celery's default queue)
    index   the AI index, one task at a time: each one rewrites the index files

A worker started without "-Q" serves all of them, in this order.
"""

from __future__ import annotations

import logging
import subprocess
from typing import TYPE_CHECKING

from django.conf import settings

if TYPE_CHECKING:
    from pathlib import Path

    from documents.data_models import ConsumableDocument

logger = logging.getLogger("paperless.tasks")

URGENT = "urgent"
FAST = "fast"
PICTURES = "pictures"
OCR = "celery"
INDEX = "index"
QUEUES = (URGENT, FAST, PICTURES, OCR, INDEX)

CONSUME_TASK = "documents.tasks.consume_file"
# The user is looking at the screen meanwhile.
_FAST_TASKS = frozenset(
    {
        "documents.tasks.analyze_folder_import",
        "documents.tasks.run_folder_import",
        "documents.tasks.copy_folders",
        # Must not wait behind the books it looks after.
        "documents.tasks.rescue_files",
    },
)
_INDEX_TASKS = frozenset(
    {
        "documents.tasks.llmindex_index",
        "documents.tasks.update_document_in_llm_index",
        "documents.tasks.remove_document_from_llm_index",
    },
)

# Fewer characters than this is a page number or a stamp, not a page's text.
MIN_PAGE_TEXT = 20


def route(name, args, kwargs, options, task=None, **kw) -> dict | None:
    """Celery's router, see CELERY_TASK_ROUTES."""
    if name in _INDEX_TASKS:
        return {"queue": INDEX}
    if name in _FAST_TASKS:
        return {"queue": FAST}
    if name == CONSUME_TASK and args:
        return {"queue": queue_for(*args[:2])}
    return None


def queue_for(input_doc: ConsumableDocument, overrides=None) -> str:
    if overrides is not None and overrides.skip_ocr:
        # Nothing slow is left to do with it.
        return FAST
    if settings.OCR_SKIP_PICTURES and is_picture(input_doc.mime_type):
        # Looking for text takes a second or more, too long for the upload to
        # wait. A worker does it and passes on what has text.
        return PICTURES
    try:
        if needs_ocr(input_doc.original_file, input_doc.mime_type):
            return OCR
    except Exception as e:
        # Only a guess about the time it takes: never a reason not to queue it.
        logger.debug(f"Could not look into {input_doc.original_file}: {e}")
        return OCR
    return FAST


def is_recognizable(mime_type: str | None) -> bool:
    """
    Whether files of this type ever go through text recognition: PDFs and the
    common picture formats. Others that are called "image/..." do not, such as
    SVG and DWG drawings or Photoshop files.
    """
    from paperless_tesseract.signals import tesseract_consumer_declaration

    return mime_type in tesseract_consumer_declaration(None)["mime_types"]


def is_picture(mime_type: str | None) -> bool:
    """A photograph or a scan, only a look at it can tell."""
    return mime_type != "application/pdf" and is_recognizable(mime_type)


def picture_has_text(input_doc: ConsumableDocument) -> bool | None:
    """None if that is not the question: not a picture, or always recognized."""
    if (
        not settings.OCR_SKIP_PICTURES
        or not is_picture(input_doc.mime_type)
        or not input_doc.original_file.is_file()
    ):
        return None
    from paperless.config import OcrConfig
    from paperless_tesseract.picture_check import picture_has_text

    config = OcrConfig()
    if config.mode not in {"skip", "skip_noarchive"}:
        return True
    return picture_has_text(input_doc.original_file, config.language)


def needs_ocr(path: Path, mime_type: str | None) -> bool:
    """
    Whether the file will need text recognition, from a quick look at it. The
    parser checks every page before it skips the recognition.
    """
    if mime_type is None:
        return True
    if not is_recognizable(mime_type):
        return False
    if mime_type != "application/pdf":
        return True
    return not (settings.OCR_SKIP_TEXT_PDF and _sampled_pages_have_text(path))


def _sampled_pages_have_text(path: Path) -> bool:
    import pikepdf

    try:
        with pikepdf.open(path) as pdf:
            count = len(pdf.pages)
    except (pikepdf.PdfError, pikepdf.PasswordError):
        # Damaged or protected by a password: nothing to recognize.
        return True
    for page in sorted({1, 2, (count + 1) // 2, count}):
        if not 1 <= page <= count:
            continue
        text = subprocess.run(
            ["pdftotext", "-q", "-f", str(page), "-l", str(page), str(path), "-"],
            capture_output=True,
            timeout=10,
            check=True,
        ).stdout
        if len(text.split()) == 0 or len(text.strip()) < MIN_PAGE_TEXT:
            return False
    return count > 0
