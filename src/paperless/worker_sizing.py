"""
How many documents to process at once, and how many OCR threads each may use.

Used when PAPERLESS_TASK_WORKERS is "auto". No Django imports: settings.py
calls this.

One large document keeps many cores busy (one page per thread), but a batch of
small files, such as an unpacked ZIP, only runs as many pages at once as there
are workers: with two workers a 64-core server sits almost idle. So there are
more workers, and the threads are shared out such that the cores are at most
booked twice over.
"""

from __future__ import annotations

import os

MAX_AUTO_WORKERS = 4
# What one worker process (Django, the classifier, a parser) needs.
_WORKER_MEMORY_GB = 3
# What one Tesseract process needs for a 300 DPI page with ara+eng models.
_THREAD_MEMORY_GB = 0.25
_OVERCOMMIT = 2


def total_memory_gb() -> float | None:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024**3
    except (AttributeError, ValueError, OSError):
        return None


def auto_task_workers(cores: int, memory_gb: float | None) -> int:
    workers = min(cores // 4, MAX_AUTO_WORKERS)
    if memory_gb is not None:
        workers = min(workers, int(memory_gb // _WORKER_MEMORY_GB))
    return max(workers, 1)


def auto_threads_per_worker(
    cores: int,
    workers: int,
    memory_gb: float | None,
) -> int:
    # A lone worker gets every core once; booking them twice only pays off
    # when some of the workers are busy with small files.
    total = cores * _OVERCOMMIT if workers > 1 else cores
    if memory_gb is not None:
        # At most half the memory: the AI model and the database need theirs.
        total = min(total, int(memory_gb / 2 / _THREAD_MEMORY_GB))
    return max(min(total // workers, cores), 1)
