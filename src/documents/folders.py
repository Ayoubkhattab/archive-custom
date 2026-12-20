"""
Who sees which folder, and walking the folder tree.

A folder belongs to its owner, like a tag. Unlike a tag, a folder's contents
can be shared: a user who may see a document in someone else's folder sees
that folder too, and the folders above it, so the document can be reached by
browsing.

Folder.path holds the ids from the top level down, so everything below a folder
is one indexed query away. What changes the tree (documents/folder_operations.py)
holds lock_tree() meanwhile, or two moves at once could build a circle.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import TYPE_CHECKING

from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError
from django.db import connection
from django.db import transaction
from django.db.models import Count
from django.db.models import Max
from django.db.models import Q
from django.db.models import Sum

from documents.folder_errors import FolderError
from documents.folder_names import name_key
from documents.folder_names import normalize_name
from documents.folder_names import path_label
from documents.folder_names import sibling_key
from documents.models import Document
from documents.models import Folder
from documents.permissions import get_objects_for_user_owner_aware
from documents.text_normalization import normalize_for_search
from paperless.access.policy import is_system_admin

if TYPE_CHECKING:
    from collections.abc import Collection
    from collections.abc import Iterable

    from django.contrib.auth.models import User


logger = logging.getLogger("paperless.folders")


def lock_tree() -> None:
    """
    Lets one transaction at a time change the folder tree, until it ends. Every
    database can lock a row; the one that names the folder model always exists.
    """
    features = connection.features
    ContentType.objects.select_for_update(
        # Permissions and log entries may refer to the row meanwhile.
        no_key=features.has_select_for_no_key_update,
    ).filter(app_label="documents", model="folder").first()


def _parents() -> dict[int, int | None]:
    return dict(Folder.objects.values_list("pk", "parent_id"))


def ids_in_path(path: str) -> list[int]:
    return [int(part) for part in path.split("/") if part]


def ancestor_ids(folder_ids: Iterable[int], parents: dict | None = None) -> set[int]:
    """The folders given and every folder above them."""
    parents = _parents() if parents is None else parents
    result: set[int] = set()
    for folder_id in folder_ids:
        while folder_id is not None and folder_id not in result:
            result.add(folder_id)
            folder_id = parents.get(folder_id)
    return result


def below(paths: Iterable[str], field: str = "path") -> Q:
    """Matches the folders with these paths and everything below them."""
    condition = Q(pk__in=[])
    for path in paths:
        condition |= Q(**{f"{field}__startswith": path})
    return condition


def descendant_ids(folder_ids: Iterable[int]) -> set[int]:
    """The folders given and every folder below them."""
    paths = Folder.objects.filter(pk__in=list(folder_ids)).values_list(
        "path",
        flat=True,
    )
    return set(Folder.objects.filter(below(paths)).values_list("pk", flat=True))


def depth_of(folder: Folder | None) -> int:
    """1 for a top-level folder, 0 for no folder."""
    return folder.depth if folder else 0


def height_of(folder: Folder) -> int:
    """How many levels the folder and its subfolders span (1 when it has none)."""
    deepest = Folder.objects.filter(path__startswith=folder.path).aggregate(
        deepest=Max("depth"),
    )["deepest"]
    return (deepest or folder.depth) - folder.depth + 1


# ── Creating ─────────────────────────────────────────────────────────────────


def _find_child(parent: Folder | None, name: str, owner_id: int | None):
    parent_id = parent.pk if parent else None
    found = Folder.objects.filter(
        sibling_key=sibling_key(parent_id, owner_id, name),
    ).first()
    # One that has no key, see Folder.sibling_key.
    return (
        found
        or Folder.objects.filter(
            parent=parent,
            owner_id=owner_id,
            name=name,
        ).first()
    )


def get_or_create_folder(
    parent: Folder | None,
    name: str,
    owner_id: int | None,
) -> Folder:
    """
    The owner's folder of that name in `parent`. Uploading the same archive or
    folder again thus continues in the same folder, not in a new copy.
    """
    name = normalize_name(name)
    if found := _find_child(parent, name, owner_id):
        return found
    # The files of a folder are uploaded several at a time and would each create
    # it: one at a time.
    with transaction.atomic():
        lock_tree()
        if found := _find_child(parent, name, owner_id):
            return found
        if parent and not Folder.objects.filter(pk=parent.pk).exists():
            raise FolderError("destination_not_found")
        try:
            with transaction.atomic():
                return Folder.objects.create(
                    parent=parent,
                    name=name,
                    owner_id=owner_id,
                )
        except IntegrityError:  # pragma: no cover
            # Only where the database can't lock: someone else was faster.
            return _find_child(parent, name, owner_id)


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
        # KEY SHARE lets any number of documents be stored in the folder at
        # once; Django cannot express it.
        with connection.cursor() as cursor:
            cursor.execute(
                f"SELECT 1 FROM {connection.ops.quote_name(Folder._meta.db_table)} "
                "WHERE id = %s AND deleted_at IS NULL FOR KEY SHARE",
                [folder_id],
            )
            return cursor.fetchone() is not None
    return Folder.objects.filter(pk=folder_id).exists()


def rebuild_places() -> None:
    """
    Computes path, depth and sibling key of every folder. For folders that were
    not written by Folder.save(), such as those of an imported backup.
    """
    folders = list(Folder.all_objects.order_by("pk"))
    children: dict[int | None, list[Folder]] = defaultdict(list)
    for folder in folders:
        children[folder.parent_id].append(folder)
    taken: set[str] = set()
    pending = [(folder, "/", 1) for folder in children[None]]
    while pending:
        folder, above, depth = pending.pop()
        folder.path, folder.depth = f"{above}{folder.pk}/", depth
        pending.extend((c, folder.path, depth + 1) for c in children[folder.pk])
    for folder in folders:
        key = sibling_key(folder.parent_id, folder.owner_id, folder.name)
        free = folder.deleted_at is None and key not in taken
        folder.sibling_key = key if free else None
        if free:
            taken.add(key)
    with transaction.atomic():
        # Cleared first, or a key could be taken by a folder yet to be changed.
        Folder.all_objects.update(sibling_key=None)
        Folder.all_objects.bulk_update(
            folders,
            ["path", "depth", "sibling_key"],
            batch_size=500,
        )


# ── Who may do what ──────────────────────────────────────────────────────────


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
        # Ordered by date, "distinct" would return every document.
        .order_by()
        .values_list("folder_id", flat=True)
        .distinct()
    )
    # A folder that was just deleted may still be named by a document.
    return ancestor_ids([*own, *holding], parents) & parents.keys()


def visible_folders(user: User):
    if is_system_admin(user):
        return Folder.objects.all()
    return Folder.objects.filter(pk__in=visible_folder_ids(user))


def can_change_folder(user: User, folder: Folder) -> bool:
    if is_system_admin(user) or folder.owner_id == user.pk:
        return True
    return folder.owner_id is None and user.has_perm("documents.change_document")


def visible_folder(user: User, folder_id: int | None, *, code="folder_not_found"):
    """The folder, None for the top level; refused if the user can't see it."""
    if folder_id is None:
        return None
    folder = visible_folders(user).filter(pk=folder_id).first()
    if folder is None:
        raise FolderError(code)
    return folder


# ── Looking at the tree ──────────────────────────────────────────────────────


def siblings_by_key(
    user: User,
    parent: Folder | None,
    owner_ids: Collection[int | None] = (),
    visible: Collection[int] | None = None,
) -> dict[str, Folder]:
    """
    The folders in `parent` by the key of their names: those the user can see,
    and those of `owner_ids`, whose names must differ in any case. `visible` is
    visible_folder_ids(user), for a caller that has it already.
    """
    result: dict[str, Folder] = {}
    candidates = Folder.objects.filter(parent=parent).order_by("pk")
    if visible is None and not is_system_admin(user):
        visible = visible_folder_ids(user)
    for folder in candidates:
        if visible is None or folder.pk in visible or folder.owner_id in owner_ids:
            key = name_key(folder.name)
            # The user's own first, then the one that was there first.
            if key not in result or (
                folder.owner_id == user.pk and result[key].owner_id != user.pk
            ):
                result[key] = folder
    return result


def totals_by_folder(user: User, path: str | None = None) -> dict[int, dict]:
    """
    How many documents the user sees directly in each folder and how large they
    are, counted by the database at this moment: never out of date, and the
    files themselves are not looked at.
    """
    documents = Document.objects.filter(folder__deleted_at__isnull=True)
    documents = (
        documents.filter(folder__path__startswith=path)
        if path
        else documents.filter(folder__isnull=False)
    )
    if not is_system_admin(user):
        # As a subquery: the rules for sharing can list a document twice.
        documents = documents.filter(pk__in=visible_documents(user).values("pk"))
    return {
        row["folder_id"]: {
            "documents": row["documents"],
            "size": row["bytes"] or 0,
            "unknown": row["documents"] - row["sized"],
        }
        for row in documents.order_by()
        .values("folder_id")
        .annotate(documents=Count("pk"), bytes=Sum("size"), sized=Count("size"))
    }


def with_totals(
    user: User,
    folders: list[Folder],
    under: Folder | None,
    visible=None,
) -> list[dict]:
    """
    What a list of folders shows about each: its numbers, subfolders included.
    `under` is a folder above all of them, to count no more than needed, and
    `visible` is visible_folders(user), for a caller that has it already.
    """
    path = under.path if under else None
    if visible is None:
        visible = visible_folders(user)
    if path:
        visible = visible.filter(path__startswith=path)
    places = {
        pk: (parent_id, ids_in_path(folder_path))
        for pk, parent_id, folder_path in visible.values_list(
            "pk",
            "parent_id",
            "path",
        )
    }
    wanted = {folder.pk for folder in folders}
    direct = totals_by_folder(user, path)
    sums: dict[int, dict] = defaultdict(
        lambda: {"documents": 0, "size": 0, "unknown": 0, "folders": 0},
    )
    children: dict[int, int] = defaultdict(int)
    for pk, (parent_id, ids) in places.items():
        children[parent_id] += 1
        numbers = direct.get(pk)
        for above in ids:
            if above not in wanted:
                continue
            if above != pk:
                sums[above]["folders"] += 1
            if numbers:
                for key, value in numbers.items():
                    sums[above][key] += value
    return [
        {
            "id": folder.pk,
            "name": folder.name,
            "parent": folder.parent_id,
            "owner": folder.owner_id,
            "created": folder.created,
            "depth": folder.depth,
            "document_count": direct.get(folder.pk, {}).get("documents", 0),
            "total_documents": sums[folder.pk]["documents"],
            "total_folders": sums[folder.pk]["folders"],
            "child_count": children[folder.pk],
            "size": sums[folder.pk]["size"],
            # False while the sizes of older documents are still being read.
            "size_complete": sums[folder.pk]["unknown"] == 0,
            "user_can_change": can_change_folder(user, folder),
        }
        for folder in folders
    ]


def trails(folders: Iterable[Folder]) -> dict[int, list[dict]]:
    """
    For each folder the way to it: [{"id": 1, "name": "Documents"}, ...]. Works
    in the trash too.
    """
    folders = list(folders)
    ids = {pk: ids_in_path(path) for pk, path in ((f.pk, f.path) for f in folders)}
    names = dict(
        Folder.all_objects.filter(
            pk__in={pk for way in ids.values() for pk in way},
        ).values_list("pk", "name"),
    )
    return {
        pk: [{"id": step, "name": names[step]} for step in way if step in names]
        for pk, way in ids.items()
    }


def label_of(folder: Folder | None) -> str:
    """ "Documents > Contracts > 2024", empty for the top level."""
    if folder is None:
        return ""
    return path_label(step["name"] for step in trails([folder])[folder.pk])


def search_folders(user: User, query: str, under: Folder | None, limit: int):
    """
    Folders with all words of the query in their name, the best first. Arabic
    spelling variants match each other, which a database can't do for us.
    """
    words = normalize_for_search(query).casefold().split()
    if not words:
        return []
    folders = visible_folders(user)
    if under:
        folders = folders.filter(path__startswith=under.path).exclude(pk=under.pk)
    found = []
    for pk, name, depth in folders.values_list("pk", "name", "depth"):
        text = normalize_for_search(name).casefold()
        if all(word in text for word in words):
            rank = 0 if text.startswith(words[0]) else 1
            found.append((rank, depth, len(text), text, pk))
    ids = [entry[-1] for entry in sorted(found)[:limit]]
    by_id = Folder.objects.in_bulk(ids)
    return [by_id[pk] for pk in ids if pk in by_id]


def resolve_path(user: User, parent: Folder | None, names: list[str]) -> list[dict]:
    """
    Which folders of a path exist already. After the first one that doesn't,
    none does.
    """
    result, missing = [], False
    for name in names:
        found = None
        if not missing:
            found = siblings_by_key(user, parent, (user.pk,)).get(name_key(name))
        if found is None:
            missing = True
        else:
            parent = found
        result.append(
            {
                "name": found.name if found else name,
                "id": found.pk if found else None,
            },
        )
    return result
