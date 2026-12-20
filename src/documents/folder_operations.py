"""
Moving, copying, renaming, deleting and restoring folders and documents.

A folder is a row, not a directory: moving one changes a few rows in a single
transaction and touches no file. Copying does write files, so it runs in a
worker, and each copy is compared with its original before it counts.

Every operation holds lock_tree() and writes a FolderOperation in its own
transaction. That is the audit log, and `changes` is what undo() takes back:

    {"do": "folder",   "id", "from", "to", "name_from", "name_to"}
    {"do": "document", "id", "from", "to", "title_from", "title_to"}
    {"do": "trash",    "id"}   a document that was overwritten
    {"do": "merged",   "id"}   a folder whose contents went into another one
"""

from __future__ import annotations

import datetime
import logging
import uuid
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import TYPE_CHECKING

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError
from django.db import transaction
from django.db.models import F
from django.db.models import Max
from django.db.models import Q
from django.utils import timezone
from filelock import FileLock

from documents.folder_errors import FolderError
from documents.folder_names import InvalidNameError
from documents.folder_names import clean_name
from documents.folder_names import name_key
from documents.folder_names import numbered_name
from documents.folder_names import sibling_key
from documents.folders import can_change_folder
from documents.folders import depth_of
from documents.folders import height_of
from documents.folders import hold_folder
from documents.folders import label_of
from documents.folders import lock_tree
from documents.folders import siblings_by_key
from documents.folders import visible_documents
from documents.folders import visible_folder
from documents.folders import visible_folders
from documents.models import CustomFieldInstance
from documents.models import Document
from documents.models import Folder
from documents.models import FolderImport
from documents.models import FolderOperation
from documents.permissions import get_objects_for_user_owner_aware
from documents.permissions import undeletable_documents
from documents.utils import copy_file_with_basic_stats
from documents.utils import file_md5
from paperless.access.policy import is_system_admin

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.contrib.auth.models import User

logger = logging.getLogger("paperless.folders")

Conflict = FolderImport.Conflict
Kind = FolderOperation.Kind

MAX_TITLE_LENGTH = Document._meta.get_field("title").max_length
# Names listed in a summary; the others are only counted.
MAX_LISTED = 200


def document_name(document: Document) -> str:
    """What a document is called in its folder: its title and file type."""
    return document.title + document.file_type


@dataclass
class Outcome:
    """What became of each selected folder and document."""

    moved: int = 0
    renamed: int = 0
    merged: int = 0
    overwritten: int = 0
    skipped: list[dict] = field(default_factory=list)
    failed: list[dict] = field(default_factory=list)
    changes: list[dict] = field(default_factory=list)

    def skip(self, kind: str, pk: int, name: str, code: str) -> None:
        self.skipped.append({"type": kind, "id": pk, "name": name, "code": code})

    def fail(self, kind: str, pk: int, name: str, code: str) -> None:
        self.failed.append({"type": kind, "id": pk, "name": name, "code": code})

    def summary(self) -> dict:
        return {
            "moved": self.moved,
            "renamed": self.renamed,
            "merged": self.merged,
            "overwritten": self.overwritten,
            "skipped_count": len(self.skipped),
            "failed_count": len(self.failed),
            "skipped": self.skipped[:MAX_LISTED],
            "failed": self.failed[:MAX_LISTED],
        }


def record(kind: str, user: User | None, **values) -> FolderOperation:
    return FolderOperation.objects.create(
        kind=kind,
        user=user,
        username=user.get_username() if user else "",
        **values,
    )


def _log_document_moves(user: User | None, changes: list[dict]) -> None:
    """Adds the moves to the history shown with each document."""
    if not settings.AUDIT_LOG_ENABLED:
        return
    from auditlog.models import LogEntry

    content_type = ContentType.objects.get_for_model(Document)
    LogEntry.objects.bulk_create(
        [
            LogEntry(
                content_type=content_type,
                object_pk=str(change["id"]),
                object_id=change["id"],
                object_repr=change["title_to"],
                action=LogEntry.Action.UPDATE,
                actor=user,
                changes={
                    key: [old, new]
                    for key, old, new in (
                        ("folder", change["from"], change["to"]),
                        ("title", change["title_from"], change["title_to"]),
                    )
                    if old != new
                },
            )
            for change in changes
            if change["do"] == "document"
        ],
        batch_size=500,
    )


def refresh_documents(document_ids: list[int]) -> None:
    """Once the change is stored: file names and search entries follow it."""
    if not document_ids:
        return

    def refresh():
        from documents.tasks import bulk_update_documents

        try:
            bulk_update_documents.delay(document_ids=document_ids)
        except Exception:
            # The change itself is stored; the next index rebuild catches up.
            logger.exception("Could not queue the search update")

    transaction.on_commit(refresh)


def forget_documents(document_ids: list[int]) -> None:
    """Once they are deleted: takes them out of the search and off the screens."""
    if not document_ids:
        return

    def forget():
        from documents.bulk_edit import after_documents_deleted

        try:
            after_documents_deleted(document_ids)
        except Exception:
            # They are deleted; a stale search entry leads nowhere and goes with
            # the next index rebuild.
            logger.exception("Updating the search after deleting failed")

    transaction.on_commit(forget)


# ── Creating and renaming ────────────────────────────────────────────────────


def checked_name(name: str) -> str:
    try:
        return clean_name(name)
    except InvalidNameError as e:
        raise FolderError(e.code, e.message) from e


@transaction.atomic
def create_folder(user: User, name: str, parent_id: int | None) -> Folder:
    if not user.has_perm("documents.add_document"):
        raise FolderError("permission_denied")
    lock_tree()
    name = checked_name(name)
    parent = visible_folder(user, parent_id, code="destination_not_found")
    if depth_of(parent) >= Folder.MAX_NESTING_DEPTH:
        raise FolderError("too_deep")
    if name_key(name) in siblings_by_key(user, parent, (user.pk,)):
        raise FolderError("name_conflict", name=name)
    folder = Folder.objects.create(name=name, parent=parent, owner=user)
    record(Kind.CREATE, user, destination=label_of(folder))
    return folder


@transaction.atomic
def rename_folder(user: User, folder_id: int, name: str) -> Folder:
    lock_tree()
    folder = visible_folder(user, folder_id)
    if not can_change_folder(user, folder):
        raise FolderError("permission_denied")
    name = checked_name(name)
    if name == folder.name:
        return folder
    other = siblings_by_key(user, folder.parent, (folder.owner_id,)).get(name_key(name))
    if other and other.pk != folder.pk:
        raise FolderError("name_conflict", name=name)
    before = label_of(folder)
    change = {
        "do": "folder",
        "id": folder.pk,
        "from": folder.parent_id,
        "to": folder.parent_id,
        "name_from": folder.name,
        "name_to": name,
    }
    folder.name = name
    folder.save()
    record(
        Kind.RENAME,
        user,
        source=before,
        destination=label_of(folder),
        changes=[change],
    )
    return folder


# ── Moving ───────────────────────────────────────────────────────────────────


class _Mover:
    """
    Moves folders and documents within one transaction. Where a name is taken,
    `policy` decides; without one, the conflicts are only collected.
    """

    def __init__(self, user: User, policy: str | None) -> None:
        self.user = user
        self.policy = policy
        self.outcome = Outcome()
        self.conflicts: list[dict] = []
        self.retitled: list[int] = []
        self.trashed: list[int] = []

    def folder(self, folder: Folder, destination: Folder | None) -> None:
        """Expects that moving it there is possible, apart from its name."""
        taken = siblings_by_key(self.user, destination, (folder.owner_id,))
        other = taken.get(name_key(folder.name))
        name = folder.name
        if other is not None and other.pk != folder.pk:
            if self.policy is None:
                self.conflicts.append(
                    {"type": "folder", "id": folder.pk, "name": folder.name},
                )
                return
            if self.policy == Conflict.SKIP:
                self.outcome.skip("folder", folder.pk, folder.name, "name_conflict")
                return
            if self.policy == Conflict.OVERWRITE:
                self.merge(folder, other)
                return
            # Two folders of one name can't be told apart: "keep both" needs
            # another name as well.
            name = numbered_name(folder.name, taken)
            self.outcome.renamed += 1
        change = {
            "do": "folder",
            "id": folder.pk,
            "from": folder.parent_id,
            "to": destination.pk if destination else None,
            "name_from": folder.name,
            "name_to": name,
        }
        folder.parent = destination
        folder.name = name
        folder.save()
        self.outcome.moved += 1
        self.outcome.changes.append(change)

    def merge(self, source: Folder, target: Folder) -> None:
        """
        Files the contents of `source` into `target`, as file managers do when
        asked to overwrite a folder: what is only in `target` stays.
        """
        # The source goes away. Waits for a document being stored in it right
        # now (see hold_folder), which would otherwise be left behind in it.
        Folder.objects.select_for_update().get(pk=source.pk)
        self.documents(list(Document.objects.filter(folder=source)), target)
        for child in list(Folder.objects.filter(parent=source).order_by("pk")):
            self.folder(child, target)
        if (
            Folder.objects.filter(parent=source).exists()
            or Document.objects.filter(folder=source).exists()
        ):
            # Something could not be moved, so there is still a use for it.
            return
        source.refresh_from_db()
        source.deleted_at = timezone.now()
        source.deleted_by = self.user
        # Without a trash_id: an empty shell is nothing to offer in the trash.
        source.save()
        self.outcome.merged += 1
        self.outcome.changes.append({"do": "merged", "id": source.pk})

    def documents(self, documents: list[Document], destination: Folder | None) -> None:
        taken: dict[str, list[Document]] = {}
        # "No folder" is where everything unfiled is, not a place whose names
        # have to differ.
        if destination is not None:
            moving = {document.pk for document in documents}
            for other in visible_documents(self.user).filter(folder=destination):
                if other.pk not in moving:
                    taken.setdefault(name_key(document_name(other)), []).append(other)

        target_id = destination.pk if destination else None
        moved: list[int] = []
        for document in documents:
            title, key = document.title, name_key(document_name(document))
            if destination is not None and key in taken:
                if self.policy is None:
                    self.conflicts.append(
                        {
                            "type": "document",
                            "id": document.pk,
                            "name": document_name(document),
                        },
                    )
                    continue
                if self.policy == Conflict.SKIP:
                    self.outcome.skip(
                        "document",
                        document.pk,
                        document_name(document),
                        "name_conflict",
                    )
                    continue
                policy = self.policy
                if policy == Conflict.OVERWRITE and any(
                    other.pk in moved for other in taken[key]
                ):
                    # The two of one name were both selected: the user asked to
                    # move them, not to delete one of them.
                    policy = Conflict.RENAME
                if policy == Conflict.OVERWRITE:
                    if not self._trash(document, taken[key]):
                        continue
                    del taken[key]
                elif policy == Conflict.RENAME:
                    title = numbered_name(
                        title,
                        taken,
                        max_length=MAX_TITLE_LENGTH,
                        suffix=document.file_type,
                    )
                    self.outcome.renamed += 1
            self.outcome.changes.append(
                {
                    "do": "document",
                    "id": document.pk,
                    "from": document.folder_id,
                    "to": target_id,
                    "title_from": document.title,
                    "title_to": title,
                },
            )
            if title != document.title:
                # Not save(): that renames the file at once, which a rollback
                # could not take back. refresh_documents does it afterwards.
                Document.objects.filter(pk=document.pk).update(title=title)
                document.title = title
                self.retitled.append(document.pk)
            taken.setdefault(name_key(document_name(document)), []).append(document)
            moved.append(document.pk)
        for start in range(0, len(moved), 1000):
            Document.objects.filter(pk__in=moved[start : start + 1000]).update(
                folder=destination,
                modified=timezone.now(),
            )
        self.outcome.moved += len(moved)

    def _trash(self, document: Document, others: list[Document]) -> bool:
        replaced = Document.objects.filter(pk__in=[other.pk for other in others])
        if undeletable_documents(self.user, replaced):
            self.outcome.fail(
                "document",
                document.pk,
                document_name(document),
                "permission_denied",
            )
            return False
        # Logged before the move, so that undo() first moves this one away.
        for other in list(replaced):
            other.delete()
            self.trashed.append(other.pk)
            self.outcome.overwritten += 1
            self.outcome.changes.append({"do": "trash", "id": other.pk})
        return True


def move(
    user: User,
    *,
    folder_ids: Iterable[int] = (),
    document_ids: Iterable[int] = (),
    destination_id: int | None,
    on_conflict: str | None = None,
) -> tuple[FolderOperation | None, Outcome]:
    """
    Moves what can be moved and says what could not and why. With a taken name
    and no `on_conflict`, nothing is moved at all and the conflicts are named in
    the error, so that the user can be asked once for all of them.
    """
    folder_ids, document_ids = list(folder_ids), list(document_ids)
    if not folder_ids and not document_ids:
        raise FolderError("nothing_selected")

    with transaction.atomic():
        lock_tree()
        destination = visible_folder(
            user,
            destination_id,
            code="destination_not_found",
        )
        mover = _Mover(user, on_conflict)
        outcome = mover.outcome

        folders = {f.pk: f for f in visible_folders(user).filter(pk__in=folder_ids)}
        for pk in folder_ids:
            if pk not in folders:
                outcome.fail("folder", pk, "", "folder_not_found")
        # A folder inside another selected one comes along with it.
        paths = [folder.path for folder in folders.values()]
        top = [
            folder
            for folder in folders.values()
            if not any(
                path != folder.path and folder.path.startswith(path) for path in paths
            )
        ]

        sources = []
        for folder in top:
            sources.append(label_of(folder))
            code = _why_not_there(user, folder, destination)
            if code == "already_there":
                outcome.skip("folder", folder.pk, folder.name, code)
            elif code:
                outcome.fail("folder", folder.pk, folder.name, code)
            else:
                mover.folder(folder, destination)

        documents = _movable_documents(user, document_ids, destination, outcome)
        sources += [
            document_name(document) for document in documents[: MAX_LISTED // 10]
        ]
        mover.documents(documents, destination)

        if mover.conflicts:
            # Raised inside the transaction: whatever was moved is moved back.
            raise FolderError(
                "name_conflict",
                conflicts=mover.conflicts[:MAX_LISTED],
                conflict_count=len(mover.conflicts),
            )

        operation = None
        if outcome.changes:
            operation = record(
                Kind.MOVE,
                user,
                source="\n".join(sources),
                destination=label_of(destination),
                changes=outcome.changes,
                summary=outcome.summary(),
            )
            _log_document_moves(user, outcome.changes)
            refresh_documents(mover.retitled)
            forget_documents(mover.trashed)
    return operation, outcome


def _why_not_there(
    user: User,
    folder: Folder,
    destination: Folder | None,
) -> str | None:
    if not can_change_folder(user, folder):
        return "permission_denied"
    if destination is not None and destination.path.startswith(folder.path):
        return "into_itself"
    if folder.parent_id == (destination.pk if destination else None):
        return "already_there"
    if depth_of(destination) + height_of(folder) > Folder.MAX_NESTING_DEPTH:
        return "too_deep"
    return None


def _movable_documents(
    user: User,
    document_ids: list[int],
    destination: Folder | None,
    outcome: Outcome,
) -> list[Document]:
    # As a subquery: the rules for sharing may join tables that can't be locked.
    visible = visible_documents(user).filter(pk__in=document_ids).values("pk")
    found = {
        document.pk: document
        for document in Document.objects.filter(pk__in=visible)
        .select_for_update()
        .order_by("pk")
    }
    changeable = changeable_document_ids(user, found)
    destination_id = destination.pk if destination else None
    result = []
    for pk in dict.fromkeys(document_ids):
        document = found.get(pk)
        if document is None:
            outcome.fail("document", pk, "", "document_not_found")
        elif pk not in changeable:
            outcome.fail("document", pk, document_name(document), "permission_denied")
        elif document.folder_id == destination_id:
            outcome.skip("document", pk, document_name(document), "already_there")
        else:
            result.append(document)
    return result


def changeable_document_ids(user: User, document_ids: Iterable[int]) -> set[int]:
    if is_system_admin(user):
        return set(document_ids)
    if not user.has_perm("documents.change_document"):
        return set()
    return set(
        get_objects_for_user_owner_aware(user, "change_document", Document)
        .filter(pk__in=list(document_ids))
        .values_list("pk", flat=True),
    )


# ── The trash ────────────────────────────────────────────────────────────────


def trash_folder(user: User, folder: Folder) -> FolderOperation:
    """
    Moves the folder, its subfolders and every document in them to the trash.
    All or nothing: if one document may not be deleted, nothing is.
    """
    with transaction.atomic():
        lock_tree()
        folder = visible_folder(user, folder.pk)
        if not can_change_folder(user, folder):
            raise FolderError("permission_denied")
        inside = Folder.objects.filter(path__startswith=folder.path)
        # Waits for documents that are being stored in one of the folders right
        # now, so that they are found below, and holds off further ones.
        folder_ids = [f.pk for f in inside.select_for_update().order_by("pk")]
        documents = Document.objects.filter(folder_id__in=folder_ids)
        if refused := undeletable_documents(user, documents):
            raise FolderError(
                "documents_not_deletable",
                undeletable_documents=len(refused),
            )
        document_ids = list(documents.values_list("pk", flat=True))
        label = label_of(folder)
        trash_id = uuid.uuid4()
        documents.delete(transaction_id=trash_id)
        Folder.objects.filter(pk__in=folder_ids).update(
            deleted_at=timezone.now(),
            deleted_by=user,
            trash_id=trash_id,
            sibling_key=None,
        )
        operation = record(
            Kind.DELETE,
            user,
            source=label,
            changes=[{"do": "trash_folder", "id": folder.pk}],
            summary={"folders": len(folder_ids), "documents": len(document_ids)},
        )
        forget_documents(document_ids)
    logger.info(
        f"Moved folder {folder.name} with {len(folder_ids) - 1} subfolder(s) and "
        f"{len(document_ids)} document(s) to the trash",
    )
    return operation


def trashed_folders(user: User | None):
    """
    The folders as they were deleted, without those that went along. For a user
    those the user may restore; everyone's for None.
    """
    queryset = Folder.all_objects.filter(
        deleted_at__isnull=False,
        trash_id__isnull=False,
    ).filter(
        Q(parent__isnull=True)
        | Q(parent__trash_id__isnull=True)
        | ~Q(parent__trash_id=F("trash_id")),
    )
    if user is not None and not is_system_admin(user):
        mine = Q(owner=user)
        if user.has_perm("documents.change_document"):
            mine |= Q(owner__isnull=True)
        queryset = queryset.filter(mine)
    return queryset.select_related("deleted_by").order_by("-deleted_at", "-pk")


def trash_contents(folder: Folder):
    """The folders and the documents that were deleted along with the folder."""
    folders = Folder.all_objects.filter(trash_id=folder.trash_id)
    documents = Document.deleted_objects.filter(
        folder__trash_id=folder.trash_id,
        transaction_id=folder.trash_id,
    )
    return folders, documents


def trashed_folder(user: User, folder_id: int) -> Folder:
    folder = trashed_folders(user).filter(pk=folder_id).first()
    if folder is None:
        raise FolderError("folder_not_found")
    return folder


@transaction.atomic
def restore_folder(
    user: User,
    folder_id: int,
    *,
    destination_id: int | None = None,
) -> tuple[Folder, dict]:
    """
    Brings the folder back with everything that was deleted with it: to where it
    was, to `destination_id`, or to the top level if neither exists any more. If
    its name was taken meanwhile it gets a number.
    """
    lock_tree()
    folder = trashed_folder(user, folder_id)
    folders, documents = trash_contents(folder)
    folders = list(folders.order_by("depth", "pk"))
    documents = list(documents)

    if destination_id is not None:
        parent = visible_folder(user, destination_id, code="destination_not_found")
    else:
        parent = Folder.objects.filter(pk=folder.parent_id).first()
    height = max(f.depth for f in folders) - folder.depth + 1
    if depth_of(parent) + height > Folder.MAX_NESTING_DEPTH:
        raise FolderError("too_deep")

    former_name, former_parent = folder.name, folder.parent_id
    folder.name = numbered_name(
        folder.name,
        siblings_by_key(user, parent, (folder.owner_id,)),
    )
    folder.parent = parent
    folder.deleted_at = folder.deleted_by = folder.trash_id = None
    folder.save()
    others = [f for f in folders if f.pk != folder.pk]
    for other in others:
        other.deleted_at = other.deleted_by = other.trash_id = None
        other.sibling_key = sibling_key(other.parent_id, other.owner_id, other.name)
    Folder.all_objects.bulk_update(
        others,
        ["deleted_at", "deleted_by", "trash_id", "sibling_key"],
        batch_size=500,
    )
    for document in documents:
        document.restore(strict=False)
    result = {
        "folders": len(folders),
        "documents": len(documents),
        "renamed": folder.name != former_name,
        "moved_to_root": former_parent is not None and parent is None,
    }
    record(Kind.RESTORE, user, destination=label_of(folder), summary=result)
    refresh_documents([document.pk for document in documents])
    return folder, result


def purge_folder(user: User | None, folder: Folder) -> dict:
    """
    Deletes a folder of the trash for good, with the documents that were deleted
    with it. Without a user: the time in the trash is over.
    """
    from documents.tasks import empty_trash

    folders, documents = trash_contents(folder)
    if user is not None and (refused := undeletable_documents(user, documents)):
        raise FolderError("documents_not_deletable", undeletable_documents=len(refused))
    label = label_of(folder)
    folder_ids = list(folders.values_list("pk", flat=True))
    document_ids = list(documents.values_list("pk", flat=True))
    if document_ids:
        empty_trash(doc_ids=document_ids)
        if Document.global_objects.filter(pk__in=document_ids).exists():
            # empty_trash only logs its errors. The folder stays, so that what
            # is left can still be found.
            raise FolderError("purge_failed")
    with transaction.atomic():
        lock_tree()
        # Subfolders that were deleted earlier, by themselves, are separate
        # entries of the trash and stay there.
        for other in Folder.all_objects.filter(parent_id__in=folder_ids).exclude(
            pk__in=folder_ids,
        ):
            other.parent = None
            other.save()
        Folder.all_objects.filter(pk__in=folder_ids).delete()
        result = {"folders": len(folder_ids), "documents": len(document_ids)}
        record(Kind.PURGE, user, source=label, summary=result)
    return result


# ── Undoing ──────────────────────────────────────────────────────────────────

UNDOABLE = frozenset({Kind.MOVE, Kind.RENAME, Kind.DELETE})


def can_undo(user: User, operation: FolderOperation) -> bool:
    return (
        operation.kind in UNDOABLE
        and operation.status == FolderOperation.Status.DONE
        and operation.undone_at is None
        and (operation.user_id == user.pk or is_system_admin(user))
    )


def undo(user: User, operation_id: int) -> dict:
    """
    Takes an operation back, the last change first. What somebody has changed
    since is left alone and reported.
    """
    with transaction.atomic():
        lock_tree()
        operation = (
            FolderOperation.objects.select_for_update(of=("self",))
            .filter(pk=operation_id)
            .first()
        )
        if operation is None or not can_undo(user, operation):
            raise FolderError("not_undoable")

        if operation.kind == Kind.DELETE:
            _, restored = restore_folder(user, operation.changes[0]["id"])
            result = {
                "restored": restored["documents"] + restored["folders"],
                "failed": [],
            }
        else:
            result = _undo_changes(user, operation)
            if not result["restored"]:
                raise FolderError("changed_since", failed=result["failed"])
        operation.undone_at = timezone.now()
        operation.save(update_fields=["undone_at"])
        record(
            Kind.UNDO,
            user,
            source=operation.destination,
            destination=operation.source,
            summary={**result, "operation": operation.pk},
        )
    return result


def _undo_changes(user: User, operation: FolderOperation) -> dict:
    changes = list(reversed(operation.changes))
    changeable = changeable_document_ids(
        user,
        [change["id"] for change in changes if change["do"] == "document"],
    )
    restored = 0
    failed: list[dict] = []
    # Documents whose file name or search entry changes with this.
    refresh: list[int] = []
    moved_back: list[dict] = []

    for change in changes:
        pk = change["id"]
        if change["do"] == "merged":
            _bring_back_merged(user, pk)
        elif change["do"] == "trash":
            document = Document.deleted_objects.filter(pk=pk).first()
            if document:
                document.restore(strict=False)
                restored += 1
                refresh.append(pk)
        elif change["do"] == "folder":
            if code := _undo_folder(user, change):
                failed.append({"type": "folder", "id": pk, "code": code})
            else:
                restored += 1
        elif pk not in changeable:
            failed.append({"type": "document", "id": pk, "code": "permission_denied"})
        elif not _is_live(change["from"]):
            failed.append({"type": "document", "id": pk, "code": "folder_not_found"})
        elif Document.objects.filter(pk=pk, folder_id=change["to"]).update(
            folder_id=change["from"],
            modified=timezone.now(),
        ):
            restored += 1
            moved_back.append(
                {
                    **change,
                    "from": change["to"],
                    "to": change["from"],
                    "title_from": change["title_to"],
                    "title_to": change["title_from"],
                },
            )
            if change["title_from"] != change["title_to"] and (
                Document.objects.filter(pk=pk, title=change["title_to"]).update(
                    title=change["title_from"],
                )
            ):
                refresh.append(pk)
        else:
            failed.append({"type": "document", "id": pk, "code": "changed_since"})

    _log_document_moves(user, moved_back)
    refresh_documents(refresh)
    return {"restored": restored, "failed": failed}


def _is_live(folder_id: int | None) -> bool:
    return folder_id is None or Folder.objects.filter(pk=folder_id).exists()


def _bring_back_merged(user: User, folder_id: int) -> None:
    folder = Folder.all_objects.filter(
        pk=folder_id,
        deleted_at__isnull=False,
        trash_id__isnull=True,
    ).first()
    if folder is None or not _is_live(folder.parent_id):
        return
    taken = siblings_by_key(user, folder.parent, (folder.owner_id,))
    folder.name = numbered_name(folder.name, taken)
    folder.deleted_at = folder.deleted_by = None
    folder.save()


def _undo_folder(user: User, change: dict) -> str | None:
    folder = Folder.objects.filter(pk=change["id"]).first()
    if folder is None:
        return "folder_not_found"
    if not can_change_folder(user, folder):
        return "permission_denied"
    if folder.parent_id != change["to"] or folder.name != change["name_to"]:
        return "changed_since"
    parent = Folder.objects.filter(pk=change["from"]).first()
    if change["from"] is not None and parent is None:
        return "folder_not_found"
    if parent is not None and parent.path.startswith(folder.path):
        return "into_itself"
    if depth_of(parent) + height_of(folder) > Folder.MAX_NESTING_DEPTH:
        return "too_deep"
    other = siblings_by_key(user, parent, (folder.owner_id,)).get(
        name_key(change["name_from"]),
    )
    if other is not None and other.pk != folder.pk:
        return "name_conflict"
    folder.parent = parent
    folder.name = change["name_from"]
    folder.save()
    return None


# ── Copying ──────────────────────────────────────────────────────────────────


def start_copy(
    user: User,
    *,
    folder_ids: Iterable[int] = (),
    document_ids: Iterable[int] = (),
    destination_id: int | None,
) -> FolderOperation:
    """Checks the request and hands the copying to a worker (see run_copy)."""
    from documents.tasks import copy_folders

    folder_ids, document_ids = list(folder_ids), list(document_ids)
    if not folder_ids and not document_ids:
        raise FolderError("nothing_selected")
    if not user.has_perm("documents.add_document"):
        raise FolderError("permission_denied")
    destination = visible_folder(user, destination_id, code="destination_not_found")
    folders = list(visible_folders(user).filter(pk__in=folder_ids))
    if len(folders) != len(set(folder_ids)):
        raise FolderError("folder_not_found")
    documents = list(
        Document.objects.filter(
            pk__in=visible_documents(user).filter(pk__in=document_ids).values("pk"),
        ).order_by("pk"),
    )
    if len(documents) != len(set(document_ids)):
        raise FolderError("document_not_found")
    for folder in folders:
        if destination is not None and destination.path.startswith(folder.path):
            raise FolderError("into_itself")
        if depth_of(destination) + height_of(folder) > Folder.MAX_NESTING_DEPTH:
            raise FolderError("too_deep")
    operation = record(
        Kind.COPY,
        user,
        status=FolderOperation.Status.RUNNING,
        source="\n".join(
            [label_of(folder) for folder in folders]
            + [document_name(d) for d in documents[: MAX_LISTED // 10]],
        ),
        destination=label_of(destination),
        changes=[
            {
                "folders": [folder.pk for folder in folders],
                "documents": [document.pk for document in documents],
                "destination": destination_id,
            },
        ],
        summary={"total": 0, "done": 0, "folders": 0, "failed": []},
    )
    try:
        copy_folders.delay(operation.pk)
    except Exception:
        operation.status = FolderOperation.Status.FAILED
        operation.save(update_fields=["status"])
        raise
    return operation


def run_copy(operation_id: int) -> None:
    operation = FolderOperation.objects.select_related("user").get(pk=operation_id)
    try:
        _run_copy(operation)
    except Exception as e:
        operation.status = FolderOperation.Status.FAILED
        operation.summary = {
            **operation.summary,
            "code": e.code if isinstance(e, FolderError) else "copy_failed",
        }
        operation.save(update_fields=["status", "summary"])
        raise


def _run_copy(operation: FolderOperation) -> None:
    user = operation.user
    request = operation.changes[0]
    if user is None:
        raise FolderError("permission_denied")

    created, jobs = _copy_folder_tree(user, request)
    summary = {"total": len(jobs), "done": 0, "folders": len(created), "failed": []}
    copied: list[int] = []
    for number, (pk, folder_id) in enumerate(jobs, 1):
        original = Document.objects.filter(pk=pk).first()
        try:
            if original is None:
                raise FolderError("document_not_found")
            copied.append(copy_document(original, folder_id, user).pk)
        except Exception as e:
            logger.exception(f"Copying document {pk} failed")
            summary["failed"].append(
                {
                    "type": "document",
                    "id": pk,
                    "name": document_name(original) if original else "",
                    "code": e.code if isinstance(e, FolderError) else "copy_failed",
                },
            )
        summary["done"] = number
        if number % 10 == 0:
            FolderOperation.objects.filter(pk=operation.pk).update(summary=summary)
    operation.status = FolderOperation.Status.DONE
    operation.summary = summary
    operation.changes = [{**request, "created_folders": created, "copies": copied}]
    operation.save(update_fields=["status", "summary", "changes"])
    refresh_documents(copied)


@transaction.atomic
def _copy_folder_tree(
    user: User,
    request: dict,
) -> tuple[list[int], list[tuple[int, int | None]]]:
    """
    Creates the folders. Returns their ids, and for each document to copy its id
    and the folder the copy goes to.
    """
    lock_tree()
    destination = visible_folder(
        user,
        request["destination"],
        code="destination_not_found",
    )
    created: list[int] = []
    jobs: list[tuple[int, int | None]] = []
    for folder in visible_folders(user).filter(pk__in=request["folders"]):
        inside = list(
            visible_folders(user)
            .filter(path__startswith=folder.path)
            .order_by("depth", "pk"),
        )
        copies: dict[int, Folder] = {}
        for original in inside:
            copy = None
            if original.pk == folder.pk:
                parent = destination
                taken = siblings_by_key(user, destination, (user.pk,))
                name = numbered_name(original.name, taken)
            else:
                parent, name = copies[original.parent_id], original.name
                # Siblings of different owners may share a name. Their copies
                # belong to one user, so the second goes into the first.
                copy = Folder.objects.filter(
                    sibling_key=sibling_key(parent.pk, user.pk, name),
                ).first()
            if copy is None:
                copy = Folder.objects.create(name=name, parent=parent, owner=user)
                created.append(copy.pk)
            copies[original.pk] = copy
        documents = Document.objects.filter(
            pk__in=visible_documents(user).filter(folder_id__in=copies).values("pk"),
        )
        jobs += [
            (pk, copies[folder_id].pk)
            for pk, folder_id in documents.order_by("pk").values_list("pk", "folder_id")
        ]
    jobs += [(pk, request["destination"]) for pk in request["documents"]]
    return created, jobs


# Belongs to one document only, or is set for the copy separately.
_NOT_COPIED = frozenset(
    {
        "id",
        "owner",
        "folder",
        "filename",
        "archive_filename",
        "archive_serial_number",
        "copy_number",
        "added",
        "modified",
        "deleted_at",
        "restored_at",
        "transaction_id",
    },
)


def next_copy_number(checksum: str) -> int:
    highest = Document.global_objects.filter(checksum=checksum).aggregate(
        highest=Max("copy_number"),
    )["highest"]
    return 0 if highest is None else highest + 1


def create_numbered(**values) -> Document:
    """
    Stores a document that may have the same file as others. Within a
    transaction. If another one with this file is being stored at this moment,
    the database lets this one wait, and then it takes the next number.
    """
    attempts = 20
    while True:
        attempts -= 1
        try:
            with transaction.atomic():
                return Document.objects.create(
                    **values,
                    copy_number=next_copy_number(values["checksum"]),
                )
        except IntegrityError:
            if not attempts:
                raise


def copy_document(original: Document, folder_id: int | None, owner: User) -> Document:
    """
    A document of its own with the same file, text, tags and custom fields. Its
    files are compared with the originals before the copy is stored.
    """
    attempts = 5
    while True:
        attempts -= 1
        try:
            return _copy_document(original, folder_id, owner)
        except IntegrityError:
            # Somebody copied the same document at the same moment.
            if not attempts:
                raise


def _copy_document(
    original: Document,
    folder_id: int | None,
    owner: User,
) -> Document:
    from documents.file_handling import create_source_path_directory
    from documents.file_handling import generate_unique_filename

    written: list[Path] = []

    def copy(source: Path, target: Path, checksum: str | None) -> None:
        create_source_path_directory(target)
        written.append(target)
        copy_file_with_basic_stats(source, target)
        if checksum and file_md5(target) != checksum:
            raise FolderError("copy_failed")

    try:
        with transaction.atomic():
            if folder_id is not None and not hold_folder(folder_id):
                raise FolderError("destination_not_found")
            document = Document(
                **{
                    f.attname: getattr(original, f.attname)
                    for f in Document._meta.concrete_fields
                    if f.name not in _NOT_COPIED
                },
                owner=owner,
                folder_id=folder_id,
                copy_number=next_copy_number(original.checksum),
            )
            document.save()
            document.tags.set(original.tags.all())
            for value in CustomFieldInstance.objects.filter(document=original):
                value.pk = None
                value._state.adding = True
                value.document = document
                value.save()
            with FileLock(settings.MEDIA_LOCK):
                document.filename = generate_unique_filename(document)
                copy(original.source_path, document.source_path, original.checksum)
                if original.has_archive_version:
                    document.archive_filename = generate_unique_filename(
                        document,
                        archive_filename=True,
                    )
                    copy(
                        original.archive_path,
                        document.archive_path,
                        original.archive_checksum,
                    )
                if original.thumbnail_path.is_file():
                    copy(original.thumbnail_path, document.thumbnail_path, None)
            # Not save(), which would want the media lock again.
            Document.objects.filter(pk=document.pk).update(
                filename=document.filename,
                archive_filename=document.archive_filename,
            )
        return document
    except BaseException:
        for path in written:
            path.unlink(missing_ok=True)
        raise


# ── Upkeep ───────────────────────────────────────────────────────────────────


def purge_expired() -> int:
    """Folders that were in the trash for longer than EMPTY_TRASH_DELAY days."""
    cutoff = timezone.now() - datetime.timedelta(days=settings.EMPTY_TRASH_DELAY)
    count = 0
    for folder in trashed_folders(None).filter(deleted_at__lt=cutoff):
        try:
            purge_folder(None, folder)
            count += 1
        except Exception:
            logger.exception(f"Deleting folder {folder.pk} from the trash failed")
    # Emptied by merging: nothing is in them and nobody sees them.
    Folder.all_objects.filter(
        deleted_at__lt=cutoff,
        trash_id__isnull=True,
        children__isnull=True,
        documents__isnull=True,
    ).delete()
    return count


def fill_document_sizes(limit: int = 1000) -> int:
    """
    Looks up the size of documents stored before sizes were kept, the next
    `limit` of them. Returns how many were handled; 0 when none is left.
    """
    documents = list(
        Document.global_objects.filter(size__isnull=True).order_by("pk")[:limit],
    )
    for document in documents:
        try:
            size = document.source_path.stat().st_size
        except OSError:
            # Missing: the sanity checker reports that. Don't look again.
            size = 0
        Document.global_objects.filter(pk=document.pk).update(size=size)
    return len(documents)
