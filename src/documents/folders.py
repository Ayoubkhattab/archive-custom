"""
Who sees which folder, and walking the folder tree.

A folder belongs to its owner, like a tag. Unlike a tag, a folder's contents
can be shared: a user who may see a document in someone else's folder sees
that folder too, and the folders above it, so the document can be reached by
browsing. Folders are few next to documents, so the tree is loaded whole
(id and parent only) and walked in Python.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import TYPE_CHECKING

from django.contrib.auth.models import User
from django.db import connection
from django.db import transaction
from django.db.models import Q

from documents.models import Document
from documents.models import Folder
from documents.permissions import get_objects_for_user_owner_aware
from documents.permissions import undeletable_documents
from paperless.access.policy import is_system_admin

if TYPE_CHECKING:
    from collections.abc import Iterable


logger = logging.getLogger("paperless.folders")


def _parents() -> dict[int, int | None]:
    return dict(Folder.objects.values_list("pk", "parent_id"))


def ancestor_ids(folder_ids: Iterable[int], parents: dict | None = None) -> set[int]:
    """The folders given and every folder above them."""
    parents = _parents() if parents is None else parents
    result: set[int] = set()
    for folder_id in folder_ids:
        while folder_id is not None and folder_id not in result:
            result.add(folder_id)
            folder_id = parents.get(folder_id)
    return result


def descendant_ids(folder_ids: Iterable[int], parents: dict | None = None) -> set[int]:
    """The folders given and every folder below them."""
    parents = _parents() if parents is None else parents
    children: dict[int | None, list[int]] = defaultdict(list)
    for pk, parent in parents.items():
        children[parent].append(pk)
    result: set[int] = set()
    pending = [pk for pk in folder_ids if pk in parents]
    while pending:
        pk = pending.pop()
        if pk in result:
            continue
        result.add(pk)
        pending.extend(children.get(pk, ()))
    return result


@transaction.atomic
def get_or_create_folder(
    parent: Folder | None,
    name: str,
    owner_id: int | None,
) -> Folder:
    """
    The owner's folder of that name in `parent`. Uploading the same archive or
    folder again thus continues in the same folder, not in a new copy.
    """
    # The files of a folder are uploaded several at a time and would each create
    # it: one at a time per owner.
    if owner_id is not None:
        User.objects.select_for_update().filter(pk=owner_id).first()
    wanted = {"parent": parent, "name": name, "owner_id": owner_id}
    return Folder.objects.filter(**wanted).first() or Folder.objects.create(**wanted)


def folder_at_path(
    parent: Folder | None,
    names: Iterable[str],
    owner_id: int | None,
) -> Folder | None:
    """
    The folder at names[0]/names[1]/... below `parent`, created as needed. What
    lies deeper than folders may nest ends up in the deepest one.
    """
    room = Folder.MAX_NESTING_DEPTH - depth_of(parent)
    for name in list(names)[: max(room, 0)]:
        parent = get_or_create_folder(parent, name, owner_id)
    return parent


def hold_folder(folder_id: int) -> bool:
    """
    Keeps the folder from being deleted until the current transaction ends;
    False if it already is. For storing a document in it: deleting the folder
    then waits and finds the document, rather than missing it.
    """
    if connection.vendor == "postgresql":
        # PostgreSQL checks Django's foreign keys only at the commit, when the
        # document's files are written already. KEY SHARE lets any number of
        # documents be stored in the folder at once; Django cannot express it.
        with connection.cursor() as cursor:
            cursor.execute(
                f"SELECT 1 FROM {connection.ops.quote_name(Folder._meta.db_table)} "
                "WHERE id = %s FOR KEY SHARE",
                [folder_id],
            )
            return cursor.fetchone() is not None
    return Folder.objects.filter(pk=folder_id).exists()


class DocumentsNotDeletable(Exception):
    """The folder holds documents the user may not delete."""

    def __init__(self, count: int) -> None:
        super().__init__(f"{count} document(s) may not be deleted")
        self.count = count


def delete_folder_with_documents(folder: Folder, user: User) -> None:
    """
    Deletes the folder, its subfolders and every document in them. The documents
    go to the trash. All or nothing: if one may not be deleted, nothing is.
    """
    from documents.bulk_edit import after_documents_deleted

    with transaction.atomic():
        folder_ids = descendant_ids([folder.pk])
        # Waits for documents that are being stored in one of the folders right
        # now, so that they are found below, and holds off further ones.
        list(Folder.objects.select_for_update().filter(pk__in=folder_ids))
        documents = Document.objects.filter(folder_id__in=folder_ids)
        if refused := undeletable_documents(user, documents):
            raise DocumentsNotDeletable(len(refused))
        document_ids = list(documents.values_list("pk", flat=True))
        documents.delete()
        folder.delete()

    logger.info(
        f"Deleted folder {folder.name} with {len(folder_ids) - 1} subfolder(s) "
        f"and {len(document_ids)} document(s)",
    )
    if document_ids:
        try:
            after_documents_deleted(document_ids)
        except Exception:
            # They are deleted; a stale search entry leads nowhere and goes with
            # the next index rebuild.
            logger.exception("Updating the search after deleting a folder failed")


def visible_documents(user: User):
    return get_objects_for_user_owner_aware(user, "view_document", Document)


def visible_folder_ids(user: User) -> set[int]:
    parents = _parents()
    if is_system_admin(user):
        return set(parents)
    own = Folder.objects.filter(Q(owner=user) | Q(owner__isnull=True)).values_list(
        "pk",
        flat=True,
    )
    holding = (
        visible_documents(user)
        .filter(folder__isnull=False)
        .values_list("folder_id", flat=True)
        .distinct()
    )
    return ancestor_ids([*own, *holding], parents)


def can_change_folder(user: User, folder: Folder) -> bool:
    if is_system_admin(user) or folder.owner_id == user.pk:
        return True
    return folder.owner_id is None and user.has_perm("documents.change_document")


def depth_of(folder: Folder | None, parents: dict | None = None) -> int:
    """1 for a top-level folder, 0 for no folder."""
    if folder is None:
        return 0
    parents = _parents() if parents is None else parents
    depth, current, seen = 0, folder.pk, set()
    while current is not None and current not in seen:
        seen.add(current)
        depth += 1
        current = parents.get(current)
    return depth


def height_of(folder: Folder, parents: dict | None = None) -> int:
    """How many levels the folder and its subfolders span (1 when it has none)."""
    parents = _parents() if parents is None else parents
    children: dict[int | None, list[int]] = defaultdict(list)
    for pk, parent in parents.items():
        children[parent].append(pk)

    def height(pk: int, seen: frozenset) -> int:
        if pk in seen:
            return 0
        below = [height(c, seen | {pk}) for c in children.get(pk, ())]
        return 1 + max(below, default=0)

    return height(folder.pk, frozenset())
