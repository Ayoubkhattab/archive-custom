"""
Progress of a group of files consumed one task each, such as an unpacked ZIP.

The task that unpacks an archive is done long before its files are: each of
them waits in the queue and is OCR'ed by its own task. This module counts the
finished ones, so the upload list can show "120 of 300 files" for the archive.

The counters live in the cache (Redis), shared by all workers. They are only
for display: losing them loses no document.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.core.cache import cache

from documents.plugins.helpers import ProgressStatusOptions

if TYPE_CHECKING:
    from documents.plugins.helpers import ProgressManager

logger = logging.getLogger("paperless.consumer.zip")

_TTL = 14 * 24 * 3600
# Unpacking fills the archive's bar to this percentage, its files the rest.
UNPACK_SHARE = 5
# Message shown for the archive, translated by the web UI.
BATCH_MESSAGE = "processing_batch"
# Failed files named in the upload list; the others are only counted.
MAX_FAILURES_LISTED = 5


@dataclass(frozen=True)
class Batch:
    """Travels with every file of the group (see ConsumableDocument.batch)."""

    # Task id of the archive: its entry in the upload list.
    id: str
    filename: str
    total: int
    owner_id: int | None = None
    # Entries left out when the archive was read: encrypted, empty...
    skipped: int = 0


@dataclass(frozen=True)
class BatchProgress:
    total: int
    done: int
    failed: int
    skipped: int = 0
    # The first failed files: {"filename": ..., "message": ...}.
    failures: tuple[dict[str, str], ...] = ()

    @property
    def finished(self) -> bool:
        return self.done >= self.total

    def as_dict(self) -> dict[str, object]:
        return {
            "total": self.total,
            "done": self.done,
            "failed": self.failed,
            "skipped": self.skipped,
            "failures": list(self.failures),
        }


def _key(batch_id: str, name: str) -> str:
    return f"consume-batch:{batch_id}:{name}"


def start(batch: Batch) -> None:
    cache.set(
        _key(batch.id, "meta"),
        {
            "total": batch.total,
            "filename": batch.filename,
            "owner_id": batch.owner_id,
            "skipped": batch.skipped,
        },
        _TTL,
    )


def join(batch: Batch) -> bool:
    """
    Starts a batch whose files are uploaded one by one, or joins it. False if it
    belongs to someone else.
    """
    meta = {
        "total": batch.total,
        "filename": batch.filename,
        "owner_id": batch.owner_id,
        "skipped": batch.skipped,
    }
    if cache.add(_key(batch.id, "meta"), meta, _TTL):
        return True
    known = metadata(batch.id)
    return known is None or known["owner_id"] == batch.owner_id


def metadata(batch_id: str) -> dict | None:
    return cache.get(_key(batch_id, "meta"))


def progress(batch_id: str, total: int, skipped: int = 0) -> BatchProgress:
    done = cache.get(_key(batch_id, "done"), 0)
    failed = cache.get(_key(batch_id, "failed"), 0)
    keys = [
        _key(batch_id, f"failure:{n}")
        for n in range(1, min(failed, MAX_FAILURES_LISTED) + 1)
    ]
    failures = cache.get_many(keys) if keys else {}
    return BatchProgress(
        total=total,
        done=done,
        failed=failed,
        skipped=skipped,
        failures=tuple(failures[key] for key in keys if key in failures),
    )


def _increment(key: str) -> int:
    cache.add(key, 0, _TTL)
    return cache.incr(key)


def record(
    batch: Batch,
    member: str,
    *,
    failed: bool,
    filename: str = "",
    message: str = "",
) -> BatchProgress:
    """
    Counts one file of the batch as finished. `member` identifies the file, so
    that one reported twice (its task failed, then its worker died) counts once.
    `message` is why it failed, text or a key the web UI translates.
    """
    if cache.add(_key(batch.id, f"member:{member}"), 1, _TTL):
        # "failed" first: whoever sees the last "done" also sees all failures.
        if failed:
            number = _increment(_key(batch.id, "failed"))
            if number <= MAX_FAILURES_LISTED:
                cache.set(
                    _key(batch.id, f"failure:{number}"),
                    {"filename": filename, "message": message},
                    _TTL,
                )
        _increment(_key(batch.id, "done"))
    return progress(batch.id, batch.total, batch.skipped)


def send_progress(
    status_mgr: ProgressManager,
    batch: Batch,
    state: BatchProgress,
) -> None:
    """Updates the archive's own entry in the upload list."""
    status_mgr.send_progress(
        ProgressStatusOptions.SUCCESS
        if state.finished
        else ProgressStatusOptions.WORKING,
        BATCH_MESSAGE,
        UNPACK_SHARE
        + int((100 - UNPACK_SHARE) * min(state.done / max(state.total, 1), 1)),
        100,
        extra_args={
            "task_id": batch.id,
            "filename": batch.filename,
            "owner_id": batch.owner_id,
            "batch": state.as_dict(),
            # Not a member of itself.
            "batch_id": None,
        },
    )


def finish_member(
    status_mgr: ProgressManager,
    batch: Batch,
    member: str,
    *,
    failed: bool,
) -> bool:
    """
    Counts a file and tells the web UI; True when it was the last one. Never
    fails the file's own task.
    """
    try:
        state = record(
            batch,
            member,
            failed=failed,
            filename=status_mgr.filename or "",
            message=status_mgr.failure or "",
        )
        send_progress(status_mgr, batch, state)
    except Exception:
        logger.exception(f"Updating the progress of {batch.filename} failed")
        return False
    return state.finished
