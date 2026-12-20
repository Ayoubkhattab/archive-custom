"""Logging filters. No Django imports: the LOGGING setting loads this module."""

from __future__ import annotations

import logging

# What OCRmyPDF and Tesseract say about ordinary pages: a blank page, a ruled
# line taken for text, a page that is already upright. Some of it is logged as
# ERROR although nothing is wrong, and a scanned book produces thousands of
# these lines, burying the real problems.
_ROUTINE = (
    "Too few characters. Skipping this page",
    "Error during processing.",
    "Empty page!!",
    "Image too small to scale!!",
    "Line cannot be recognized!!",
    "lots of diacritics - possibly poor OCR",
    "page is facing",
)


class RoutineOcrMessages(logging.Filter):
    """Drops per-page messages that need no attention."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not record.name.startswith("ocrmypdf"):
            return True
        message = record.getMessage()
        # "page is facing <left>, confidence 20 - will rotate" is an action.
        if "will rotate" in message:
            return True
        return not any(text in message for text in _ROUTINE)
