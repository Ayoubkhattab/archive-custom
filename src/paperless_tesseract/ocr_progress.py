"""
Reports OCRmyPDF's progress, page by page, to the running consume task.

Loaded as an OCRmyPDF plugin. OCRmyPDF creates one progress bar per step
("OCR", "PDF/A conversion"...) in the thread that called ocrmypdf.ocr(); this
one passes its updates to the callback set with report_to().
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

from ocrmypdf import hookimpl

if TYPE_CHECKING:
    from collections.abc import Callable
    from collections.abc import Iterator

PLUGIN = "paperless_tesseract.ocr_progress"

# Step name in OCRmyPDF: (name for the web UI, start and end percentage).
# Roughly each step's share of the time.
_STAGES = {
    "Scanning contents": ("scan", 0, 2),
    "OCR": ("ocr", 2, 90),
    "PDF/A conversion": ("pdfa", 90, 97),
}
_DEFAULT_STAGE = ("finish", 97, 99)

# A message goes through Redis to every open browser; more often than this
# would not be visible.
_MIN_INTERVAL = 0.5


class _Reporter:
    def __init__(self, callback: Callable[[int, int, dict], None]) -> None:
        self._callback = callback
        self._last = 0.0

    def send(self, percent: float, detail: dict, *, force: bool) -> None:
        now = time.monotonic()
        if not force and now - self._last < _MIN_INTERVAL:
            return
        self._last = now
        self._callback(int(percent), 100, detail)


_reporter: ContextVar[_Reporter | None] = ContextVar("ocr_reporter", default=None)


@contextmanager
def report_to(callback: Callable[[int, int, dict], None]) -> Iterator[None]:
    """Sends (percent, 100, detail) to `callback` for OCR run in this block."""
    token = _reporter.set(_Reporter(callback))
    try:
        yield
    finally:
        _reporter.reset(token)


class ConsumerProgressBar:
    """See ocrmypdf.pluginspec.ProgressBar."""

    def __init__(self, *, total=None, desc=None, unit=None, disable=False, **kwargs):
        self._total = total or 0
        self._done = 0.0
        self._stage, self._start, self._end = _STAGES.get(desc, _DEFAULT_STAGE)
        self._reporter = _reporter.get()

    def __enter__(self):
        self._report(force=True)
        return self

    def __exit__(self, *args):
        return False

    def update(self, n=1, *, completed=None):
        self._done = self._done + n if completed is None else completed
        self._report(force=self._done >= self._total)

    def _report(self, *, force: bool) -> None:
        if self._reporter is None or not self._total:
            return
        share = min(self._done / self._total, 1)
        self._reporter.send(
            self._start + (self._end - self._start) * share,
            {
                "stage": self._stage,
                "current": int(min(self._done, self._total)),
                "total": int(self._total),
            },
            force=force,
        )


@hookimpl
def get_progressbar_class():
    return ConsumerProgressBar
