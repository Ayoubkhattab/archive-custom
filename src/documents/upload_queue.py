"""
Managing files that wait, are processed or have failed: cancel, retry, move to
the front and clear (see documents/upload_queue_views.py).

A queued message cannot be taken out of the broker, so its PaperlessTask row
decides. A worker claims the row before it starts; a message whose row is
already claimed, because the file was cancelled or ran from another queue, is
dropped. That also makes a message delivered twice harmless.

A file that is already being processed is stopped the next time it reports its
progress. The programs it is waiting for, such as Tesseract, are ended at once.
"""

from __future__ import annotations

import dataclasses
import datetime
import logging
import os
import signal
import threading
from contextlib import contextmanager
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from celery import states
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from documents import batches
from documents import folder_import
from documents.data_models import ConsumableDocument
from documents.data_models import DocumentMetadataOverrides
from documents.data_models import DocumentSource
from documents.models import PaperlessTask
from documents.plugins.helpers import ProgressManager
from documents.plugins.helpers import ProgressStatusOptions
from documents.routing import URGENT
from documents.routing import queue_for

if TYPE_CHECKING:
    from collections.abc import Iterable

logger = logging.getLogger("paperless.tasks")

_CANCEL_TTL = 24 * 3600
CANCELLED = "cancelled"
CANCELLED_RESULT = "Cancelled by the user."
FINISHED = (states.SUCCESS, states.FAILURE, states.REVOKED)


class ConsumeCancelledError(Exception):
    """The user cancelled the file while it was being processed."""


# ── What is needed to run a task again ───────────────────────────────────────


def dump_arguments(
    input_doc: ConsumableDocument,
    overrides: DocumentMetadataOverrides | None,
) -> dict:
    metadata = dataclasses.asdict(overrides) if overrides else None
    if metadata and metadata["created"] is not None:
        metadata["created"] = metadata["created"].isoformat()
    if metadata and metadata["custom_fields"]:
        # JSON would turn the ids into text.
        metadata["custom_fields"] = [
            [key, value] for key, value in metadata["custom_fields"].items()
        ]
    return {
        "source": int(input_doc.source),
        "file": str(input_doc.original_file),
        "mailrule_id": input_doc.mailrule_id,
        "batch_name": input_doc.batch.filename if input_doc.batch else None,
        "overrides": metadata,
    }


def load_arguments(
    arguments: dict,
) -> tuple[ConsumableDocument, DocumentMetadataOverrides]:
    metadata = dict(arguments["overrides"] or {})
    if metadata.get("created"):
        metadata["created"] = datetime.datetime.fromisoformat(metadata["created"])
    if metadata.get("custom_fields"):
        metadata["custom_fields"] = dict(
            (key, value) for key, value in metadata["custom_fields"]
        )
    return (
        ConsumableDocument(
            source=DocumentSource(arguments["source"]),
            original_file=Path(arguments["file"]),
            mailrule_id=arguments["mailrule_id"],
        ),
        DocumentMetadataOverrides(**metadata),
    )


# ── Used by the worker ───────────────────────────────────────────────────────


def claim(task_id: str | None) -> bool:
    """False if the file was cancelled or another message already started it."""
    if not task_id or not PaperlessTask.objects.filter(task_id=task_id).exists():
        return True
    return bool(
        PaperlessTask.objects.filter(task_id=task_id, claimed=False).update(
            claimed=True,
            status=states.STARTED,
            date_started=timezone.now(),
        ),
    )


def _cancel_key(task_id: str) -> str:
    return f"consume-cancel:{task_id}"


def cancel_requested(task_id: str | None) -> bool:
    if not task_id:
        return False
    try:
        return cache.get(_cancel_key(task_id)) is not None
    except Exception:
        # Cancelling is a convenience; the file must not fail without the cache.
        return False


def raise_if_cancelled(task_id: str | None) -> None:
    if cancel_requested(task_id):
        raise ConsumeCancelledError


def _descendants(pid: int) -> list[int]:
    """The programs a process has started (Linux; none elsewhere)."""
    parents: dict[int, int] = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        with suppress(OSError, ValueError, IndexError):
            # "42 (name) S 1 ...", and the name may contain anything.
            fields = stat.read_text().rpartition(")")[2].split()
            parents[int(stat.parent.name)] = int(fields[1])
    found = [pid]
    for parent in found:
        found.extend(child for child, of in parents.items() if of == parent)
    return found[1:]


@contextmanager
def stop_when_cancelled(task_id: str | None, interval: float = 2):
    """
    Without it, cancelling would wait for the pages being recognized, minutes on
    a busy server. Ending their programs makes the parser fail, and the consumer
    then finds that the file was cancelled.
    """
    if not task_id:
        yield
        return
    done = threading.Event()

    def watch():
        wait = interval
        while not done.wait(wait):
            if not cancel_requested(task_id):
                continue
            # More may be started before the parser has noticed the failures.
            wait = min(interval, 0.3)
            for pid in _descendants(os.getpid()):
                with suppress(OSError):
                    os.kill(pid, signal.SIGKILL)

    watcher = threading.Thread(target=watch, name="cancel-watch", daemon=True)
    watcher.start()
    try:
        yield
    finally:
        done.set()
        watcher.join()


def finish_cancelled(task_id: str, input_doc: ConsumableDocument) -> None:
    """Called by the worker that stopped processing the file."""
    PaperlessTask.objects.filter(task_id=task_id).update(
        status=states.REVOKED,
        result=CANCELLED_RESULT,
        date_done=timezone.now(),
    )
    remove_file(input_doc.original_file)


def remove_file(path: Path) -> None:
    """
    Deletes an uploaded file that is not wanted any more, with the directory
    made for it. Files outside the scratch directory, such as those put into the
    consumption folder, are the user's own and stay.
    """
    path = path.resolve()
    scratch = settings.SCRATCH_DIR.resolve()
    if not path.is_relative_to(scratch):
        return
    with suppress(OSError):
        path.unlink(missing_ok=True)
        if path.parent != scratch:
            path.parent.rmdir()


# ── Used by the web server ───────────────────────────────────────────────────


def cancel(tasks: Iterable[PaperlessTask]) -> int:
    """
    Stops the files, waiting ones at once and the others at their next progress
    report. Returns how many were still unfinished.
    """
    count = 0
    touched_batches: dict[str, batches.Batch] = {}
    touched_imports: set[int] = set()
    with ProgressManager() as status_mgr:
        for task in tasks:
            if task.status in FINISHED:
                continue
            cancelled = PaperlessTask.objects.filter(pk=task.pk, claimed=False).update(
                claimed=True,
                status=states.REVOKED,
                result=CANCELLED_RESULT,
                date_done=timezone.now(),
            )
            count += 1
            if not cancelled:
                cache.set(_cancel_key(task.task_id), 1, _CANCEL_TTL)
                continue
            if task.arguments:
                remove_file(Path(task.arguments["file"]))
                overrides = task.arguments.get("overrides") or {}
                if item_id := overrides.get("import_item_id"):
                    folder_import.finish_item(
                        item_id,
                        failed=True,
                        reason=CANCELLED,
                        update_import=False,
                    )
                    touched_imports.add(item_id)
            filename = display_name(task)
            if batch := _batch_of(task):
                # One message for the whole batch below, not one per file.
                touched_batches[batch.id] = batch
                batches.record(
                    batch,
                    task.task_id,
                    failed=True,
                    filename=filename,
                    message=CANCELLED,
                )
                continue
            status_mgr.send_progress(
                ProgressStatusOptions.FAILED,
                CANCELLED,
                100,
                100,
                extra_args={
                    "filename": filename,
                    "task_id": task.task_id,
                    "owner_id": task.owner_id,
                },
            )
        for batch in touched_batches.values():
            batches.send_progress(
                status_mgr,
                batch,
                batches.progress(batch.id, batch.total, batch.skipped),
            )
    folder_import.update_imports_of(touched_imports)
    return count


def _batch_of(task: PaperlessTask) -> batches.Batch | None:
    meta = batches.metadata(task.batch_id) if task.batch_id else None
    if meta is None:
        return None
    return batches.Batch(
        id=task.batch_id,
        filename=meta["filename"],
        total=meta["total"],
        owner_id=meta["owner_id"],
        skipped=meta["skipped"],
    )


def display_name(task: PaperlessTask) -> str:
    overrides = (task.arguments or {}).get("overrides") or {}
    return overrides.get("filename") or task.task_file_name or ""


def can_retry(task: PaperlessTask) -> bool:
    return (
        task.status == states.FAILURE
        and bool(task.arguments)
        and Path(task.arguments["file"]).is_file()
    )


def retry(tasks: Iterable[PaperlessTask]) -> int:
    """
    Processes failed files again, under the same task. A file of an archive is
    then on its own: its archive has already been reported as finished.
    """
    count = 0
    for task in tasks:
        if not can_retry(task):
            continue
        reset = PaperlessTask.objects.filter(
            pk=task.pk,
            status=states.FAILURE,
        ).update(
            claimed=False,
            acknowledged=False,
            status=states.PENDING,
            result=None,
            batch_id=None,
            date_created=timezone.now(),
            date_started=None,
            date_done=None,
        )
        if not reset:
            continue
        cache.delete(_cancel_key(task.task_id))
        input_doc, overrides = load_arguments(task.arguments)
        _publish(task, input_doc, overrides, queue_for(input_doc))
        count += 1
    return count


def move_to_front(tasks: Iterable[PaperlessTask]) -> int:
    """Waiting files are started before all others, in the order given."""
    count = 0
    for task in tasks:
        if not task.arguments or task.queue == URGENT:
            continue
        moved = PaperlessTask.objects.filter(
            pk=task.pk,
            claimed=False,
            status=states.PENDING,
        ).update(queue=URGENT)
        if not moved or not Path(task.arguments["file"]).is_file():
            continue
        input_doc, overrides = load_arguments(task.arguments)
        input_doc.batch = _batch_of(task)
        # The message in the other queue stays there and finds it claimed.
        _publish(task, input_doc, overrides, URGENT)
        count += 1
    return count


def _publish(task, input_doc, overrides, queue: str) -> None:
    from documents.tasks import consume_file

    PaperlessTask.objects.filter(pk=task.pk).update(queue=queue)
    consume_file.apply_async(
        (input_doc, overrides),
        task_id=task.task_id,
        queue=queue,
    )


def clear(tasks: Iterable[PaperlessTask]) -> int:
    """Takes finished files off the list, and deletes what failed ones left."""
    ids = []
    for task in tasks:
        if task.status not in FINISHED:
            continue
        if task.status == states.FAILURE and task.arguments:
            remove_file(Path(task.arguments["file"]))
        ids.append(task.pk)
    return PaperlessTask.objects.filter(pk__in=ids).update(acknowledged=True)
