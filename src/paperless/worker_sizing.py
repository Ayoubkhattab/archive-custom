"""
How many documents to process at once, and how many OCR threads each may use.

No Django imports: settings.py calls this.

One large document keeps many cores busy (one page per thread), but a batch of
small files, such as an unpacked ZIP, only runs as many pages at once as there
are workers: with two workers a 64-core server sits almost idle. So there are
more workers, and the threads are shared out such that the cores are at most
booked twice over.

Memory sets the other limit. OCRmyPDF runs the pages of a document as threads
of the worker process, and every page also starts a Tesseract process. Measured
on a 64-core server with 61 GB (2026-12-23): four workers with 30 threads each
on scanned books grew to 7-14 GB per worker process, and the kernel killed them.
Workers and threads together are kept within half the memory: the AI model, the
other workers, the database, Tika and Gotenberg need the rest.
"""

from __future__ import annotations

import os

MAX_AUTO_WORKERS = 4
# A big server reads more books at once.
_BIG_SERVER_GB = 96
_BIG_SERVER_WORKERS = 8
# What one worker process (Django, the classifier, a parser) needs.
_WORKER_MEMORY_GB = 2
# What one page in progress needs: its images in the worker process and its
# Tesseract process. Pages are rendered at no more than OCR_MAX_RENDER_PIXELS
# (about 0.25 GB then); the rest is room for large image files.
_THREAD_MEMORY_GB = 0.5
# The share of the memory that OCR may use.
_OCR_SHARE = 0.5
_MIN_THREADS = 4
_OVERCOMMIT = 2


def total_memory_gb() -> float | None:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024**3
    except (AttributeError, ValueError, OSError):
        return None


def _ocr_budget_gb(memory_gb: float) -> float:
    return memory_gb * _OCR_SHARE


def auto_task_workers(cores: int, memory_gb: float | None) -> int:
    big = memory_gb is not None and memory_gb >= _BIG_SERVER_GB
    workers = min(cores // 4, _BIG_SERVER_WORKERS if big else MAX_AUTO_WORKERS)
    if memory_gb is not None:
        # Room for each worker with at least four pages in progress: fewer
        # workers with more pages each serve a scanned book better.
        smallest = _WORKER_MEMORY_GB + _MIN_THREADS * _THREAD_MEMORY_GB
        workers = min(workers, int(_ocr_budget_gb(memory_gb) // smallest))
    return max(workers, 1)


def auto_threads_per_worker(
    cores: int,
    workers: int,
    memory_gb: float | None,
) -> int:
    """
    Also used when the number of workers is set by hand, so that a number of
    workers that fits does not come with more pages than the memory holds.
    """
    # A lone worker gets every core once; booking them twice only pays off
    # when some of the workers are busy with small files.
    total = cores * _OVERCOMMIT if workers > 1 else cores
    if memory_gb is not None:
        left = _ocr_budget_gb(memory_gb) - workers * _WORKER_MEMORY_GB
        total = min(total, int(left / _THREAD_MEMORY_GB))
    return max(min(total // workers, cores), 1)


def peak_memory_gb(workers: int, threads: int) -> float:
    """What OCR may need at most with these numbers, for the tests and logs."""
    return workers * (_WORKER_MEMORY_GB + threads * _THREAD_MEMORY_GB)
