"""
Uploading a ZIP archive or a folder in two steps: look first, then import.

    analyze      reads the archive in a worker: what is in it, a checksum of
                 every file, what cannot be imported and why
    build_plan   what importing would do right now, with the user's choices.
                 Computed afresh each time, so it is never out of date
    commit       carries the plan out

An archive is unpacked completely before anything is stored. The folders are
then created in one transaction, and only after that the files are queued for
the consumer, each as a task of its own. If it fails before that point, nothing
was changed. Afterwards rollback() takes back what the import has added.

The files of an uploaded folder are still on the user's computer when the plan
is made, so their checksums are unknown: duplicates are found by the consumer.
"""

from __future__ import annotations

import copy
import datetime
import csv
import hashlib
import io
import logging
import mimetypes
import re
import shutil
import stat
import time
import zipfile
from collections import Counter
from dataclasses import dataclass
from dataclasses import field
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from celery import states
from django.conf import settings
from django.db import transaction
from django.db.models import Count
from django.db.models import Q
from django.db.models import Sum
from django.utils import timezone

from documents import batches
from documents.data_models import ConsumableDocument
from documents.data_models import DocumentMetadataOverrides
from documents.data_models import DocumentSource
from documents.folder_errors import FolderError
from documents.folder_names import name_key
from documents.folder_names import numbered_name
from documents.folder_names import path_label
from documents.folder_operations import checked_name
from documents.folder_operations import document_name
from documents.folder_operations import forget_documents
from documents.folder_operations import record
from documents.folder_operations import refresh_documents
from documents.folder_operations import trash_folder
from documents.folders import depth_of
from documents.folders import lock_tree
from documents.folders import resolve_path
from documents.folders import siblings_by_key
from documents.folders import trails
from documents.folders import visible_documents
from documents.folders import visible_folder
from documents.folders import visible_folder_ids
from documents.models import Correspondent
from documents.models import Document
from documents.models import DocumentClassification
from documents.models import DocumentType
from documents.models import Folder
from documents.models import FolderImport
from documents.models import FolderImportItem
from documents.models import FolderOperation
from documents.models import PaperlessTask
from documents.models import StoragePath
from documents.models import Tag
from documents.parsers import get_default_file_extension
from documents.parsers import is_mime_type_supported
from documents.permissions import undeletable_documents
from documents.zip_import import ENTRY_ERRORS
from documents.zip_import import ZipImportError
from documents.zip_import import decode_entry_name
from documents.zip_import import extract_entry
from documents.zip_import import folder_name_for_archive
from documents.zip_import import is_document_package
from documents.zip_import import is_encrypted
from documents.zip_import import is_generated
from documents.zip_import import is_junk
from documents.zip_import import looks_like_bomb
from documents.zip_import import raw_parts
from documents.zip_import import set_entry_time
from documents.zip_import import split_entry_path

if TYPE_CHECKING:
    from django.contrib.auth.models import User

logger = logging.getLogger("paperless.folders")

Status = FolderImport.Status
ItemStatus = FolderImportItem.Status
Conflict = FolderImport.Conflict

OPEN_ITEMS = (ItemStatus.AWAITING, ItemStatus.QUEUED)
# The consumer stores at most this much of a title.
_TITLE_LENGTH = 127
_PROGRESS_SECONDS = 0.5
_MB = 1024 * 1024


class ImportCancelledError(Exception):
    """The user cancelled it while the worker was busy with it."""


class ImportWithdrawnError(Exception):
    """The file is done, but its import was rolled back meanwhile."""

    def __str__(self) -> str:
        return "The import this file belongs to was cancelled."


# ── Where it goes ────────────────────────────────────────────────────────────


def set_destination(
    folder_import: FolderImport,
    user: User,
    *,
    destination_id: int | None,
    segments: list[str],
    create_segments: bool,
) -> None:
    """
    `segments` are names below the destination. Those that exist are followed;
    the others are created on commit, and only if the user agreed to that.
    """
    parent = visible_folder(user, destination_id, code="destination_not_found")
    names = [checked_name(name) for name in segments]
    missing = []
    for step in resolve_path(user, parent, names):
        if step["id"] is None:
            missing.append(step["name"])
        else:
            parent = Folder.objects.get(pk=step["id"])
    if depth_of(parent) + len(missing) > Folder.MAX_NESTING_DEPTH:
        raise FolderError("too_deep")
    above = [step["name"] for step in trails([parent])[parent.pk]] if parent else []
    folder_import.destination = parent
    folder_import.into_root = parent is None
    folder_import.new_segments = missing
    folder_import.create_segments = create_segments
    folder_import.classification_path = [*above, *missing]


def _destination(folder_import: FolderImport, user: User) -> Folder | None:
    if folder_import.into_root:
        return None
    if folder_import.destination_id is None:
        raise FolderError("destination_not_found")
    return visible_folder(
        user,
        folder_import.destination_id,
        code="destination_not_found",
    )


# ── Looking into it ──────────────────────────────────────────────────────────


def scratch_directory(folder_import: FolderImport) -> Path:
    from documents.zip_plugin import ZIP_DIRECTORY_PREFIX

    return settings.SCRATCH_DIR / f"{ZIP_DIRECTORY_PREFIX}import-{folder_import.pk}"


def remove_archive(folder_import: FolderImport) -> None:
    from documents.upload_queue import remove_file

    if folder_import.file:
        remove_file(Path(folder_import.file))


class _Progress:
    """Tells how far it is, and notices when the user cancelled."""

    def __init__(self, folder_import: FolderImport, files: int, size: int) -> None:
        self.pk = folder_import.pk
        self.status = folder_import.status
        self.files = 0
        self.bytes = 0
        self.last = 0.0
        FolderImport.objects.filter(pk=self.pk).update(
            files_total=files,
            bytes_total=size,
            files_done=0,
            bytes_done=0,
            current_file="",
        )

    def update(self, name: str, size: int = 0, *, file_done: bool = False) -> None:
        self.bytes += size
        self.files += file_done
        now = time.monotonic()
        if now - self.last < _PROGRESS_SECONDS:
            return
        self.last = now
        if not FolderImport.objects.filter(pk=self.pk, status=self.status).update(
            files_done=self.files,
            bytes_done=self.bytes,
            current_file=name,
            modified=timezone.now(),
        ):
            raise ImportCancelledError


def _notes(original: list[str], cleaned: list[str]) -> list[str]:
    notes = []
    if original != cleaned:
        notes.append("invalid_name")
    name = cleaned[-1]
    if name.lower().endswith(".zip"):
        notes.append("nested_archive")
    else:
        mime_type = mimetypes.guess_type(name)[0]
        if mime_type is None or not is_mime_type_supported(mime_type):
            notes.append("unsupported_type")
    if is_junk(cleaned) or is_generated(cleaned):
        notes.append("junk")
    return notes


def _new_item(
    folder_import: FolderImport,
    position: int,
    path: str,
    size: int,
) -> FolderImportItem:
    item = FolderImportItem(
        folder_import=folder_import,
        position=position,
        source_path=path,
        size=size,
    )
    parts = split_entry_path(path)
    if parts is None:
        item.blocked = "unsafe_path"
        item.name = path.replace("\\", "/").rsplit("/", 1)[-1][:255]
        return item
    item.folders, item.name = parts[:-1], parts[-1]
    item.notes = _notes(raw_parts(path), parts)
    limit = settings.CONSUMER_ZIP_MAX_FILE_MB
    if size == 0:
        item.blocked = "empty_file"
    elif limit and size > limit * _MB:
        item.blocked = "file_too_large"
    return item


def _check_totals(
    items: list[FolderImportItem],
    max_files: int,
    *,
    include_junk: bool = False,
) -> None:
    wanted = [
        item
        for item in items
        if not item.blocked and (include_junk or "junk" not in item.notes)
    ]
    if len(wanted) > max_files:
        raise FolderError("import_too_many_files", files=len(wanted), max=max_files)
    size = sum(item.size for item in wanted)
    max_mb = settings.CONSUMER_ZIP_MAX_UNCOMPRESSED_MB
    if size > max_mb * _MB:
        raise FolderError("import_too_large", size=size, max=max_mb * _MB)


def create_zip_import(
    user: User,
    path: Path,
    name: str,
    *,
    options: dict | None = None,
    **destination,
) -> FolderImport:
    from documents.tasks import analyze_folder_import

    folder_import = FolderImport(
        owner=user,
        kind=FolderImport.Kind.ZIP,
        status=Status.ANALYZING,
        source_name=name[:255],
        source_size=path.stat().st_size,
        file=str(path),
        **(options or {}),
    )
    set_destination(folder_import, user, **destination)
    folder_import.save()
    try:
        analyze_folder_import.delay(folder_import.pk)
    except Exception:
        folder_import.delete()
        raise
    return folder_import


def create_folder_import(
    user: User,
    name: str,
    entries: list[dict],
    *,
    options: dict | None = None,
    **destination,
) -> FolderImport:
    """`entries` are the files the browser found: {"path": ..., "size": ...}."""
    items = [
        _new_item(None, position, entry["path"], entry["size"])
        for position, entry in enumerate(entries)
    ]
    _check_totals(
        items,
        settings.FOLDER_IMPORT_MAX_FILES,
        include_junk=bool((options or {}).get("include_junk")),
    )
    folder_import = FolderImport(
        owner=user,
        kind=FolderImport.Kind.FOLDER,
        status=Status.READY,
        source_name=name[:255],
        source_size=sum(item.size for item in items),
        files_total=len(items),
        bytes_total=sum(item.size for item in items),
        **(options or {}),
    )
    set_destination(folder_import, user, **destination)
    with transaction.atomic():
        folder_import.save()
        for item in items:
            item.folder_import = folder_import
        FolderImportItem.objects.bulk_create(items, batch_size=1000)
    return folder_import


def analyze(import_id: int) -> None:
    """Run by a worker."""
    folder_import = FolderImport.objects.get(pk=import_id)
    if folder_import.status != Status.ANALYZING:
        return
    try:
        items, empty_folders = _read_archive(folder_import)
        with transaction.atomic():
            # Nobody can have cancelled it between this check and the commit.
            if not FolderImport.objects.filter(
                pk=import_id,
                status=Status.ANALYZING,
            ).update(
                status=Status.READY,
                empty_folders=empty_folders,
                files_done=len(items),
                current_file="",
                modified=timezone.now(),
            ):
                raise ImportCancelledError
            FolderImportItem.objects.bulk_create(items, batch_size=1000)
    except ImportCancelledError:
        remove_archive(folder_import)
    except Exception as e:
        _fail(folder_import, e)
        remove_archive(folder_import)
        if not isinstance(e, FolderError | ZipImportError | zipfile.BadZipFile):
            raise


def _fail(folder_import: FolderImport, error: Exception) -> None:
    code = getattr(error, "code", None)
    if isinstance(error, zipfile.BadZipFile):
        code = "archive_damaged"
    if isinstance(error, OSError) and not code:
        code = "archive_no_space" if error.errno == 28 else "import_failed"
    logger.warning(f"Import of {folder_import.source_name} failed: {error}")
    FolderImport.objects.filter(pk=folder_import.pk).update(
        status=Status.FAILED,
        error_code=str(code or "import_failed"),
        error=str(error),
        current_file="",
        finished=timezone.now(),
        modified=timezone.now(),
    )


def _read_archive(folder_import: FolderImport):
    with zipfile.ZipFile(folder_import.file) as archive:
        if is_document_package(archive):
            raise FolderError("not_an_archive")
        items: list[FolderImportItem] = []
        infos: dict[int, zipfile.ZipInfo] = {}
        directories: list[list[str]] = []
        for position, info in enumerate(archive.infolist()):
            path = decode_entry_name(info)
            if info.is_dir():
                parts = split_entry_path(path)
                if parts and not (
                    is_junk([*parts, "x"]) or is_generated([*parts, "x"])
                ):
                    directories.append(parts)
                continue
            item = _new_item(folder_import, position, path, info.file_size)
            if stat.S_ISLNK(info.external_attr >> 16):
                item.blocked = "symlink"
            elif is_encrypted(info):
                item.blocked = "encrypted"
            if not item.blocked and looks_like_bomb(
                info,
                settings.CONSUMER_ZIP_MAX_RATIO,
            ):
                raise ZipImportError(
                    f"«{path}» unpacks to {info.file_size} bytes from "
                    f"{info.compress_size}; the archive looks like a ZIP bomb.",
                    "archive_suspicious",
                )
            items.append(item)
            infos[position] = info
        # Looked at by the user first, so more than one that is unpacked unseen.
        _check_totals(
            items,
            max(settings.CONSUMER_ZIP_MAX_FILES, settings.FOLDER_IMPORT_MAX_FILES),
        )
        if not items and not directories:
            raise ZipImportError("The archive is empty.", "archive_empty")

        readable = [item for item in items if not item.blocked]
        progress = _Progress(
            folder_import,
            len(readable),
            sum(item.size for item in readable),
        )
        for item in readable:
            _read_entry(archive, infos[item.position], item, progress)

    used = {
        tuple(item.folders[:n]) for item in items for n in range(len(item.folders) + 1)
    }
    empty = [parts for parts in directories if tuple(parts) not in used]
    return items, empty


def _read_entry(archive, info, item: FolderImportItem, progress: _Progress) -> None:
    """Reads the file once: that proves it is sound and gives its checksum."""
    digest = hashlib.md5(usedforsecurity=False)
    size = 0
    try:
        with archive.open(info) as source:
            while chunk := source.read(_MB):
                size += len(chunk)
                if size > info.file_size:
                    raise ZipImportError("larger than declared")
                digest.update(chunk)
                progress.update(item.source_path, len(chunk))
    except ENTRY_ERRORS as e:
        item.blocked = "unreadable"
        item.error = str(e)
        return
    item.checksum = digest.hexdigest()
    progress.update(item.source_path, file_done=True)


# ── The plan ─────────────────────────────────────────────────────────────────


@dataclass
class PlannedFolder:
    # Names below the destination.
    path: tuple[str, ...]
    folder: Folder | None
    # Whether anything ends up in it or below it.
    used: bool = False
    files: int = 0
    size: int = 0
    # Two spellings of one name in the archive, "Plans" and "plans".
    case_merged: bool = False

    @property
    def new(self) -> bool:
        # Without a path it is the destination: perhaps the top level, which is
        # no folder and exists all the same.
        return self.folder is None and bool(self.path)


@dataclass
class PlannedFile:
    item: FolderImportItem
    folder: PlannedFolder | None
    name: str
    # Why it is left out; empty if it is imported.
    skip: str = ""
    issues: list[str] = field(default_factory=list)
    duplicate_of: int | None = None
    duplicate_visible: bool = False
    replaces: int | None = None


@dataclass
class Plan:
    destination: Folder | None
    folders: dict[tuple[str, ...], PlannedFolder]
    files: list[PlannedFile]

    @property
    def imported(self) -> list[PlannedFile]:
        return [planned for planned in self.files if not planned.skip]

    @property
    def new_folders(self) -> list[PlannedFolder]:
        """Parents before their children."""
        return sorted(
            (f for f in self.folders.values() if f.new and f.used),
            key=lambda f: len(f.path),
        )

    def summary(self) -> dict:
        issues = Counter(issue for planned in self.files for issue in planned.issues)
        issues.update(
            planned.skip
            for planned in self.files
            if planned.skip and planned.skip not in planned.issues
        )
        if merged := sum(f.case_merged for f in self.folders.values()):
            issues["name_differs_by_case"] = merged
        if empty := sum(f.used and not f.files for f in self._without_files()):
            issues["empty_folder"] = empty
        imported = self.imported
        return {
            "new_folders": len(self.new_folders),
            "existing_folders": sum(
                1 for f in self.folders.values() if not f.new and f.used and f.path
            ),
            "files": len(imported),
            "skipped": len(self.files) - len(imported),
            "bytes": sum(planned.item.size for planned in imported),
            "issues": dict(issues),
        }

    def _without_files(self) -> list[PlannedFolder]:
        """Folders that will hold no file, not even in a subfolder."""
        holding = {
            f.path[:n]
            for f in self.folders.values()
            if f.files
            for n in range(len(f.path) + 1)
        }
        return [f for f in self.folders.values() if f.new and f.path not in holding]


def _name_in_archive(filename: str) -> str:
    """What the document will be called, see folder_operations.document_name."""
    path = Path(filename)
    mime_type = mimetypes.guess_type(filename)[0]
    suffix = (
        get_default_file_extension(mime_type)
        if mime_type and is_mime_type_supported(mime_type)
        else path.suffix.lower()
    )
    return path.stem[:_TITLE_LENGTH] + suffix


def ready_plan(folder_import: FolderImport, user: User) -> Plan:
    """For showing it: there is only one between analyzing and committing."""
    _expect(folder_import, Status.READY)
    return build_plan(folder_import, user)


@transaction.atomic
def change(user: User, import_id: int, values: dict) -> FolderImport:
    """Another destination or other options."""
    folder_import = own_import(user, import_id, lock=True)
    _expect(folder_import, Status.ANALYZING, Status.READY)
    if "destination" in values or "segments" in values:
        set_destination(
            folder_import,
            user,
            destination_id=values.pop("destination", folder_import.destination_id),
            segments=values.pop("segments", []),
            create_segments=values.pop("create_segments", False),
        )
    for key, value in values.items():
        setattr(folder_import, key, value)
    # Not the fields the worker is writing meanwhile.
    folder_import.save(
        update_fields=[
            "destination",
            "into_root",
            "new_segments",
            "create_segments",
            "classification_path",
            "modified",
            *(key for key in values if key != "create_segments"),
        ],
    )
    return folder_import


@transaction.atomic
def choose(user: User, import_id: int, item_ids: list[int], **values) -> int:
    """Decides about single files; see ItemChoiceSerializer."""
    folder_import = own_import(user, import_id, lock=True)
    _expect(folder_import, Status.READY)
    if values.get("mapped_to"):
        values["mapped_to"] = [checked_name(name) for name in values["mapped_to"]]
    if not values:
        return 0
    return folder_import.items.filter(pk__in=item_ids).update(**values)


def _wrapper(folder_import: FolderImport, items: list[FolderImportItem]) -> str | None:
    """The one folder everything in the archive is in, if there is one."""
    tops = {
        item.folders[0] if item.folders else None
        for item in items
        if item.blocked != "unsafe_path"
        and ("junk" not in item.notes or folder_import.include_junk)
    }
    tops |= {parts[0] for parts in folder_import.empty_folders}
    return tops.pop() if len(tops) == 1 else None


def build_plan(folder_import: FolderImport, user: User) -> Plan:
    destination = _destination(folder_import, user)
    items = list(folder_import.items.order_by("position"))
    visible = visible_folder_ids(user)
    prefix = tuple(folder_import.new_segments)
    room = Folder.MAX_NESTING_DEPTH - depth_of(destination) - len(prefix)
    wrapper = _wrapper(folder_import, items)
    root = wrapper or folder_name_for_archive(folder_import.source_name)

    folders: dict[tuple[str, ...], PlannedFolder] = {
        (): PlannedFolder((), destination, used=True),
    }
    siblings: dict[int | None, dict[str, Folder]] = {}

    def planned_folder(names: tuple[str, ...]) -> PlannedFolder:
        key = tuple(name_key(name) for name in names)
        if key in folders:
            known = folders[key]
            if known.path and known.path[-1] != names[-1] and known.new:
                known.case_merged = True
            return known
        parent = planned_folder(names[:-1])
        found = None
        if parent.folder is not None or not parent.path:
            parent_id = parent.folder.pk if parent.folder else None
            if parent_id not in siblings:
                siblings[parent_id] = siblings_by_key(
                    user,
                    parent.folder,
                    (user.pk,),
                    visible=visible,
                )
            found = siblings[parent_id].get(key[-1])
        planned = PlannedFolder(
            (*parent.path, found.name if found else names[-1]),
            found,
        )
        folders[key] = planned
        return planned

    def place(names: list[str]) -> tuple[str, ...]:
        inner = tuple(names[1:] if wrapper else names)
        if folder_import.keep_root:
            inner = (root, *inner)
        return inner

    def use(planned: PlannedFolder) -> None:
        for n in range(len(planned.path) + 1):
            key = tuple(name_key(name) for name in planned.path[:n])
            folders[key].used = True

    files: list[PlannedFile] = []
    for item in items:
        if item.blocked or ("junk" in item.notes and not folder_import.include_junk):
            files.append(PlannedFile(item, None, item.name, item.blocked or "junk"))
            continue
        names = (
            tuple(item.mapped_to) if item.mapped_to is not None else place(item.folders)
        )
        planned = PlannedFile(
            item,
            planned_folder((*prefix, *names[: max(room, 0)])),
            item.name,
        )
        planned.issues = [note for note in item.notes if note != "junk"]
        if len(names) > room:
            planned.issues.append("too_deep")
        files.append(planned)

    _decide(folder_import, user, files)

    if prefix:
        use(planned_folder(prefix))
    for planned in files:
        if not planned.skip:
            use(planned.folder)
            planned.folder.files += 1
            planned.folder.size += planned.item.size
        elif planned.folder and folder_import.include_empty_folders:
            use(planned.folder)
    if folder_import.include_empty_folders:
        for parts in folder_import.empty_folders:
            use(planned_folder((*prefix, *place(parts)[: max(room, 0)])))
    return Plan(destination, folders, files)


def _known_contents(checksums: set[str]) -> dict[str, int]:
    """Checksum to document, for those the archive has already."""
    result: dict[str, int] = {}
    ordered = sorted(checksums)
    for start in range(0, len(ordered), 1000):
        part = ordered[start : start + 1000]
        for pk, checksum, archive_checksum in (
            Document.objects.filter(
                Q(checksum__in=part) | Q(archive_checksum__in=part),
            )
            .order_by("pk")
            .values_list("pk", "checksum", "archive_checksum")
        ):
            for known in (checksum, archive_checksum):
                if known in checksums:
                    result.setdefault(known, pk)
    return result


def _decide(
    folder_import: FolderImport,
    user: User,
    files: list[PlannedFile],
) -> None:
    """Skips, renames and replaces as the user chose."""
    open_files = [planned for planned in files if not planned.skip]
    known = _known_contents({p.item.checksum for p in open_files if p.item.checksum})
    seen_documents = set(
        visible_documents(user)
        .filter(pk__in=set(known.values()))
        .values_list("pk", flat=True),
    )

    # Names of the documents in each existing folder: {folder: {name: document}}
    existing_ids = {p.folder.folder.pk for p in open_files if p.folder.folder}
    taken: dict[int, dict[str, int | None]] = {}
    present: dict[int, dict[str, int | None]] = {pk: {} for pk in existing_ids}
    documents = Document.objects.filter(
        pk__in=visible_documents(user).filter(folder_id__in=existing_ids).values("pk"),
    )
    for document in documents.only("title", "mime_type", "original_filename", "folder"):
        present[document.folder_id].setdefault(
            name_key(document_name(document)),
            document.pk,
        )
    policies = {p.item.resolution or folder_import.on_conflict for p in open_files}
    protected: set[int] = set()
    if Conflict.OVERWRITE in policies:
        protected = {d.pk for d in undeletable_documents(user, documents)}

    in_archive: set[str] = set()
    for planned in open_files:
        item = planned.item
        if id(planned.folder) not in taken:
            folder = planned.folder.folder
            taken[id(planned.folder)] = dict(present[folder.pk]) if folder else {}
        names = taken[id(planned.folder)]

        if item.checksum and (item.checksum in known or item.checksum in in_archive):
            if item.checksum in known:
                planned.issues.append("duplicate_content")
                planned.duplicate_of = known[item.checksum]
                planned.duplicate_visible = planned.duplicate_of in seen_documents
            else:
                planned.issues.append("duplicate_in_archive")
        duplicate = bool(
            {"duplicate_content", "duplicate_in_archive"} & {*planned.issues}
        )
        key = name_key(_name_in_archive(item.name))
        conflict = key in names
        if conflict:
            planned.issues.append("name_conflict")

        if item.resolution == Conflict.SKIP:
            planned.skip = "skipped_by_user"
            continue
        # Deciding about the file itself says that it is wanted.
        if duplicate and not item.resolution and not folder_import.keep_duplicates:
            planned.skip = (
                "duplicate"
                if "duplicate_content" in planned.issues
                else "duplicate_in_archive"
            )
            continue
        if conflict:
            policy = item.resolution or folder_import.on_conflict
            other = names[key]
            if policy == Conflict.SKIP:
                planned.skip = "name_conflict"
                continue
            if policy == Conflict.OVERWRITE and other is not None:
                if other in protected:
                    planned.skip = "permission_denied"
                    continue
                planned.replaces = other
            elif policy in (Conflict.RENAME, Conflict.OVERWRITE):
                # Two files of the archive itself don't replace each other.
                suffix = Path(item.name).suffix
                stem = numbered_name(
                    Path(item.name).stem[:_TITLE_LENGTH],
                    names,
                    max_length=_TITLE_LENGTH,
                    suffix=_name_in_archive(item.name)[
                        len(Path(item.name).stem[:_TITLE_LENGTH]) :
                    ],
                )
                planned.name = stem + suffix
                key = name_key(_name_in_archive(planned.name))
        names[key] = None
        if item.checksum:
            in_archive.add(item.checksum)


# ── Carrying it out ──────────────────────────────────────────────────────────


def batch_id(folder_import: FolderImport) -> str:
    return f"import-{folder_import.pk}"


def commit(user: User, import_id: int) -> FolderImport:
    from documents.tasks import run_folder_import

    with transaction.atomic():
        folder_import = own_import(user, import_id, lock=True)
        _expect(folder_import, Status.READY)
        if folder_import.new_segments and not folder_import.create_segments:
            # They may have been created meanwhile.
            parent = _destination(folder_import, user)
            steps = resolve_path(user, parent, folder_import.new_segments)
            missing = [step["name"] for step in steps if step["id"] is None]
            if missing:
                raise FolderError("destination_segments_missing", segments=missing)
        plan = build_plan(folder_import, user)
        if not plan.imported and not plan.new_folders:
            raise FolderError("import_nothing_to_do")
        folder_import.started = timezone.now()
        if folder_import.kind == FolderImport.Kind.ZIP:
            folder_import.status = Status.IMPORTING
            folder_import.save()
        else:
            _store_plan(folder_import, user, plan, ItemStatus.AWAITING)
    if folder_import.kind == FolderImport.Kind.ZIP:
        try:
            run_folder_import.delay(folder_import.pk)
        except Exception:
            # Not handed over: it can be confirmed again.
            FolderImport.objects.filter(
                pk=folder_import.pk,
                status=Status.IMPORTING,
            ).update(status=Status.READY)
            raise
        folder_import.refresh_from_db()
    return folder_import


def _store_plan(
    folder_import: FolderImport,
    user: User,
    plan: Plan,
    status: str,
    unavailable: dict[int, tuple[str, str]] | None = None,
) -> list[FolderImportItem]:
    """
    Creates the folders and writes down what becomes of each file. Within a
    transaction. `unavailable` are files that could not be unpacked, by position.
    """
    lock_tree()
    unavailable = unavailable or {}
    created = []
    for planned in plan.new_folders:
        parent_key = tuple(name_key(name) for name in planned.path[:-1])
        planned.folder = Folder.objects.create(
            name=planned.path[-1],
            parent=plan.folders[parent_key].folder,
            owner=user,
        )
        created.append(planned.folder.pk)

    active, changed = [], []
    for planned in plan.files:
        item = planned.item
        item.final_name = planned.name
        if planned.folder and planned.folder.folder:
            item.folder_id = planned.folder.folder.pk
        if planned.skip:
            item.status = ItemStatus.SKIPPED
            item.error_code = planned.skip
            item.document_id = (
                planned.duplicate_of if planned.duplicate_visible else None
            )
        elif item.position in unavailable:
            item.status = ItemStatus.FAILED
            item.error_code, item.error = unavailable[item.position]
        else:
            item.status = status
            item.replaced_document_id = planned.replaces
            active.append(item)
        changed.append(item)
    FolderImportItem.objects.bulk_update(
        changed,
        [
            "final_name",
            "folder_id",
            "status",
            "error_code",
            "error",
            "document_id",
            "replaced_document_id",
        ],
        batch_size=500,
    )
    folder_import.created_folders = created
    folder_import.files_total = len(active)
    folder_import.bytes_total = sum(item.size for item in active)
    folder_import.files_done = folder_import.bytes_done = 0
    folder_import.current_file = ""
    folder_import.status = Status.PROCESSING if active else Status.DONE
    folder_import.finished = None if active else timezone.now()
    folder_import.save()
    record(
        FolderOperation.Kind.IMPORT,
        user,
        source=folder_import.source_name,
        destination=path_label(folder_import.classification_path),
        summary={
            "import": folder_import.pk,
            "folders": len(created),
            "files": len(active),
            "skipped": len(changed) - len(active),
        },
    )
    return active


def run(import_id: int) -> None:
    """Unpacks the archive and queues its files. Run by a worker."""
    folder_import = FolderImport.objects.select_related("owner").get(pk=import_id)
    if folder_import.status != Status.IMPORTING:
        if folder_import.status == Status.CANCELLING:
            _finish_cancelled(folder_import)
        return
    user = folder_import.owner
    directory = scratch_directory(folder_import)
    try:
        if user is None:
            raise FolderError("permission_denied")
        shutil.rmtree(directory, ignore_errors=True)
        unpacked, unavailable = _unpack(folder_import, user, directory)
        with transaction.atomic():
            locked = FolderImport.objects.select_for_update().get(pk=import_id)
            if locked.status != Status.IMPORTING:
                raise ImportCancelledError
            lock_tree()
            # Afresh: the folder may have changed while the archive was read.
            plan = build_plan(locked, user)
            for planned in plan.imported:
                position = planned.item.position
                if position not in unpacked and position not in unavailable:
                    planned.skip = "changed_since"
            active = _store_plan(
                locked,
                user,
                plan,
                ItemStatus.QUEUED,
                unavailable,
            )
    except ImportCancelledError:
        shutil.rmtree(directory, ignore_errors=True)
        _finish_cancelled(folder_import)
        return
    except Exception as e:
        # Nothing was stored: the folders belong to the same transaction.
        shutil.rmtree(directory, ignore_errors=True)
        _fail(folder_import, e)
        remove_archive(folder_import)
        if not isinstance(e, FolderError | ZipImportError | zipfile.BadZipFile):
            raise
        return
    remove_archive(folder_import)
    try:
        _queue_files(locked, active, unpacked)
    except Exception as e:
        logger.exception(f"Queueing the files of {locked.source_name} failed")
        _withdraw(locked, user)
        shutil.rmtree(directory, ignore_errors=True)
        _fail(locked, e)
        raise
    if not active:
        shutil.rmtree(directory, ignore_errors=True)


def _unpack(folder_import: FolderImport, user: User, directory: Path):
    plan = build_plan(folder_import, user)
    wanted = [planned.item for planned in plan.imported]
    size = sum(item.size for item in wanted)
    settings.SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(settings.SCRATCH_DIR).free
    if free < size + settings.UPLOAD_MIN_FREE_SPACE:
        raise ZipImportError(
            f"unpacking needs {size // _MB} MB, only {free // _MB} MB are free",
            "archive_no_space",
        )
    progress = _Progress(folder_import, len(wanted), size)
    directory.mkdir(parents=True)
    unpacked: dict[int, Path] = {}
    unavailable: dict[int, tuple[str, str]] = {}
    with zipfile.ZipFile(folder_import.file) as archive:
        infos = archive.infolist()
        for item in wanted:
            info = infos[item.position]
            target = directory / f"{item.position:06d}" / item.name
            target.parent.mkdir()
            try:
                extract_entry(
                    archive,
                    info,
                    target,
                    info.file_size,
                    lambda written, name=item.source_path: progress.update(
                        name,
                        written,
                    ),
                )
            except ENTRY_ERRORS as e:
                shutil.rmtree(target.parent, ignore_errors=True)
                unavailable[item.position] = ("unreadable", str(e) or type(e).__name__)
                continue
            set_entry_time(target, info.date_time)
            unpacked[item.position] = target
            progress.update(item.source_path, file_done=True)
    return unpacked, unavailable


# What can be chosen once for all files: the model, and the field it overrides.
SHARED_FIELDS = {
    "document_type": (DocumentType, "document_type_id"),
    "correspondent": (Correspondent, "correspondent_id"),
    "storage_path": (StoragePath, "storage_path_id"),
    "classification": (DocumentClassification, "classification_id"),
}


def shared_overrides(folder_import: FolderImport) -> dict:
    """
    The classification chosen for all files. Without what has been deleted since:
    a file that lacks its type is better than one that fails for it.
    """
    chosen = folder_import.metadata or {}
    result = {
        override: chosen[name]
        for name, (model, override) in SHARED_FIELDS.items()
        if chosen.get(name) and model.objects.filter(pk=chosen[name]).exists()
    }
    if day := chosen.get("created"):
        result["created"] = datetime.date.fromisoformat(day)
    elif chosen.get("created_on_upload"):
        result["created_on_upload"] = True
    if chosen.get("skip_ocr"):
        result["skip_ocr"] = True
    if tags := chosen.get("tags"):
        result["tag_ids"] = list(
            Tag.objects.filter(pk__in=tags).values_list("pk", flat=True),
        )
    return result


def overrides_for(
    item: FolderImportItem,
    folder_import: FolderImport,
    shared: dict | None = None,
) -> DocumentMetadataOverrides:
    """`shared` is shared_overrides(), for a caller with many files."""
    if shared is None:
        shared = shared_overrides(folder_import)
    return DocumentMetadataOverrides(
        **copy.deepcopy(shared),
        filename=item.final_name,
        owner_id=folder_import.owner_id,
        folder_id=item.folder_id,
        import_item_id=item.pk,
        replaces_id=item.replaced_document_id,
        # The plan already left out the duplicates the user doesn't want. For an
        # uploaded folder nobody knew about them yet.
        keep_duplicate=folder_import.kind == FolderImport.Kind.ZIP
        or folder_import.keep_duplicates
        or bool(item.resolution),
    )


def _queue_files(
    folder_import: FolderImport,
    items: list[FolderImportItem],
    unpacked: dict[int, Path],
) -> None:
    from documents.tasks import consume_file

    batch = batches.Batch(
        id=batch_id(folder_import),
        filename=folder_import.source_name,
        total=len(items),
        owner_id=folder_import.owner_id,
    )
    if items:
        batches.start(batch)
    shared = shared_overrides(folder_import)
    for number, item in enumerate(items):
        # Queueing thousands of files takes a while.
        if not FolderImport.objects.filter(
            pk=folder_import.pk,
            status=Status.PROCESSING,
        ).exists():
            _drop_unqueued(folder_import, items[number:], unpacked)
            return
        result = consume_file.delay(
            ConsumableDocument(
                source=DocumentSource.WebUI,
                original_file=unpacked[item.position],
                batch=batch,
            ),
            overrides_for(item, folder_import, shared),
        )
        # The worker may be faster and have finished it.
        FolderImportItem.objects.filter(pk=item.pk).update(task_id=str(result.id))


def _drop_unqueued(
    folder_import: FolderImport,
    items: list[FolderImportItem],
    unpacked: dict[int, Path],
) -> None:
    """The import was cancelled or rolled back before these were queued."""
    for item in items:
        shutil.rmtree(unpacked[item.position].parent, ignore_errors=True)
    FolderImportItem.objects.filter(
        pk__in=[item.pk for item in items],
        status=ItemStatus.QUEUED,
    ).update(status=ItemStatus.CANCELLED, error_code="cancelled")
    update_progress(folder_import.pk)


def claim_item(user: User, item_id: int) -> FolderImportItem:
    """For a file of an uploaded folder that has just arrived."""
    item = (
        FolderImportItem.objects.select_related("folder_import")
        .filter(pk=item_id, folder_import__owner=user)
        .first()
    )
    if item is None:
        raise FolderError("upload_not_found")
    if not FolderImportItem.objects.filter(
        pk=item_id,
        status=ItemStatus.AWAITING,
    ).update(status=ItemStatus.QUEUED):
        raise FolderError("import_wrong_state")
    return item


def already_received(item_id: int) -> str | None:
    """The task of a file that is sent again because the answer got lost."""
    return (
        FolderImportItem.objects.filter(pk=item_id, status=ItemStatus.QUEUED)
        .exclude(task_id="")
        .values_list("task_id", flat=True)
        .first()
    )


def unclaim_item(item: FolderImportItem) -> None:
    """It could not be queued: the browser may send it again."""
    FolderImportItem.objects.filter(pk=item.pk, status=ItemStatus.QUEUED).update(
        status=ItemStatus.AWAITING,
    )


# ── What becomes of the files ────────────────────────────────────────────────


def document_stored(metadata: DocumentMetadataOverrides, document: Document) -> None:
    """
    Called by the consumer in the transaction that stores the document: notes it
    for the import, and moves the one it replaces to the trash.
    """
    if metadata.import_item_id:
        item = (
            FolderImportItem.objects.select_for_update()
            .filter(pk=metadata.import_item_id)
            .first()
        )
        if item is not None:
            if item.status in (ItemStatus.ROLLED_BACK, ItemStatus.CANCELLED):
                raise ImportWithdrawnError
            item.document_id = document.pk
            item.save(update_fields=["document_id"])
    if metadata.replaces_id:
        replaced = Document.objects.filter(pk=metadata.replaces_id).first()
        if replaced is not None and replaced.folder_id == document.folder_id:
            replaced.delete()
            forget_documents([replaced.pk])


# Codes of the consumer that mean the file was left out, not that it failed.
_DUPLICATE_CODES = frozenset(
    {"document_already_exists", "document_already_exists_in_trash"},
)
# "archive_empty", as opposed to a message of whatever went wrong.
_CODE = re.compile(r"[a-z]{2,20}(_[a-z]{1,20}){1,6}")


def finish_item(
    item_id: int | None,
    *,
    failed: bool,
    reason: str | None = None,
    update_import: bool = True,
) -> None:
    """Called for every file once the consumer is done with it. Never raises."""
    from documents.upload_queue import wait_for_database

    if not item_id:
        return
    try:
        wait_for_database()
        item = FolderImportItem.objects.filter(pk=item_id).first()
        if item is None or item.status == ItemStatus.ROLLED_BACK:
            return
        item.error_code = item.error = ""
        if not failed:
            item.status = ItemStatus.DONE
        elif reason in _DUPLICATE_CODES:
            item.status, item.error_code = ItemStatus.SKIPPED, "duplicate"
        elif reason == "cancelled":
            item.status, item.error_code = ItemStatus.CANCELLED, "cancelled"
        else:
            item.status = ItemStatus.FAILED
            is_code = bool(_CODE.fullmatch(reason or ""))
            item.error_code = reason if is_code else "processing_failed"
            item.error = "" if is_code else (reason or "")
        FolderImportItem.objects.filter(pk=item_id).exclude(
            status=ItemStatus.ROLLED_BACK,
        ).update(status=item.status, error_code=item.error_code, error=item.error)
        if update_import:
            update_progress(item.folder_import_id)
    except Exception:
        logger.exception(f"Noting the result of import item {item_id} failed")


def stored_document(item_id: int | None) -> int | None:
    return (
        FolderImportItem.objects.filter(pk=item_id)
        .values_list("document_id", flat=True)
        .first()
        if item_id
        else None
    )


def settle_finished() -> int:
    """
    Files whose task is over without the import having been told: the database was
    away in just that moment.
    """
    outcome = {
        states.SUCCESS: (ItemStatus.DONE, ""),
        states.FAILURE: (ItemStatus.FAILED, "processing_failed"),
        states.REVOKED: (ItemStatus.CANCELLED, "cancelled"),
    }
    waiting = FolderImportItem.objects.filter(status=ItemStatus.QUEUED)
    touched: set[int] = set()
    # Left alone for a moment: the two are noted one after the other.
    before = timezone.now() - timedelta(minutes=1)
    for state, (status, code) in outcome.items():
        over = PaperlessTask.objects.filter(status=state, date_done__lt=before)
        items = list(
            waiting.filter(task_id__in=over.values("task_id")).values_list(
                "pk",
                flat=True,
            ),
        )
        waiting.filter(pk__in=items).update(status=status, error_code=code)
        touched.update(items)
    update_imports_of(touched)
    return len(touched)


def update_progress(import_id: int) -> None:
    """Counts the files that are finished, and closes the import with the last."""
    counts = FolderImportItem.objects.filter(folder_import=import_id).aggregate(
        open=Count("pk", filter=Q(status__in=OPEN_ITEMS)),
        open_bytes=Sum("size", filter=Q(status__in=OPEN_ITEMS), default=0),
    )
    folder_import = FolderImport.objects.filter(
        pk=import_id,
        status__in=(Status.PROCESSING, Status.CANCELLING),
    ).first()
    if folder_import is None:
        return
    values = {
        "files_done": max(folder_import.files_total - counts["open"], 0),
        "bytes_done": max(folder_import.bytes_total - counts["open_bytes"], 0),
        "modified": timezone.now(),
    }
    if not counts["open"]:
        values["finished"] = timezone.now()
        values["status"] = (
            Status.CANCELLED
            if folder_import.status == Status.CANCELLING
            else Status.DONE
        )
    FolderImport.objects.filter(
        pk=import_id,
        status=folder_import.status,
    ).update(**values)


def update_imports_of(item_ids: set[int]) -> None:
    imports = FolderImportItem.objects.filter(pk__in=item_ids)
    for import_id in (
        imports.order_by()
        .values_list(
            "folder_import",
            flat=True,
        )
        .distinct()
    ):
        update_progress(import_id)


# ── Stopping and taking back ─────────────────────────────────────────────────


def own_import(user: User, import_id: int, *, lock: bool = False) -> FolderImport:
    """Its uploader's, and nobody else's: it can create documents in their name."""
    queryset = FolderImport.objects.filter(owner=user)
    if lock:
        queryset = queryset.select_for_update()
    folder_import = queryset.filter(pk=import_id).first()
    if folder_import is None:
        raise FolderError("upload_not_found")
    return folder_import


def _expect(folder_import: FolderImport, *statuses: str) -> None:
    if folder_import.status not in statuses:
        raise FolderError("import_wrong_state", status=folder_import.status)


def _finish_cancelled(folder_import: FolderImport) -> None:
    remove_archive(folder_import)
    FolderImport.objects.filter(pk=folder_import.pk).update(
        status=Status.CANCELLED,
        current_file="",
        finished=timezone.now(),
        modified=timezone.now(),
    )


def _cancel_files(folder_import: FolderImport) -> None:
    from documents import upload_queue

    items = FolderImportItem.objects.filter(folder_import=folder_import)
    items.filter(status=ItemStatus.AWAITING).update(
        status=ItemStatus.CANCELLED,
        error_code="cancelled",
    )
    task_ids = list(
        items.filter(status=ItemStatus.QUEUED)
        .exclude(task_id="")
        .values_list("task_id", flat=True),
    )
    # With the files of archives inside the archive.
    upload_queue.cancel(
        PaperlessTask.objects.filter(
            Q(task_id__in=task_ids) | Q(batch_id__in=task_ids),
        ).exclude(status__in=upload_queue.FINISHED),
    )


def cancel(user: User, import_id: int) -> FolderImport:
    """
    Stops it. Files that are stored already stay, see rollback() for removing
    them too.
    """
    with transaction.atomic():
        folder_import = own_import(user, import_id, lock=True)
        _expect(
            folder_import,
            Status.ANALYZING,
            Status.READY,
            Status.IMPORTING,
            Status.PROCESSING,
        )
        before = folder_import.status
        if before in (Status.ANALYZING, Status.READY):
            folder_import.status = Status.CANCELLED
            folder_import.finished = timezone.now()
        else:
            # The worker notices and tidies up.
            folder_import.status = Status.CANCELLING
        folder_import.save()
    if before in (Status.ANALYZING, Status.READY):
        remove_archive(folder_import)
    elif before == Status.PROCESSING:
        _cancel_files(folder_import)
        update_progress(folder_import.pk)
    folder_import.refresh_from_db()
    return folder_import


def rollback(user: User, import_id: int) -> dict:
    """
    Takes back what the import has added: its documents and the folders made for
    them go to the trash, and documents it replaced come back. A folder that
    somebody has put something else into meanwhile stays.
    """
    folder_import = own_import(user, import_id)
    _expect(
        folder_import,
        Status.PROCESSING,
        Status.DONE,
        Status.CANCELLED,
    )
    if folder_import.status == Status.PROCESSING:
        _cancel_files(folder_import)
    return _withdraw(folder_import, user)


@transaction.atomic
def _withdraw(folder_import: FolderImport, user: User) -> dict:
    lock_tree()
    items = FolderImportItem.objects.filter(folder_import=folder_import)
    # First: a file that is stored from now on finds that it is not wanted. One
    # that is being stored this moment is waited for, and found below.
    items.exclude(status=ItemStatus.SKIPPED).update(status=ItemStatus.ROLLED_BACK)
    added = items.filter(status=ItemStatus.ROLLED_BACK)
    document_ids = set(
        added.exclude(document_id=None).values_list("document_id", flat=True),
    )
    mine = Document.objects.filter(pk__in=document_ids)
    if refused := undeletable_documents(user, mine):
        raise FolderError("documents_not_deletable", undeletable_documents=len(refused))
    count = mine.count()

    created = set(folder_import.created_folders)
    removed, kept = 0, 0
    for pk in (
        Folder.objects.filter(pk__in=created)
        .order_by("depth", "pk")
        .values_list(
            "pk",
            flat=True,
        )
    ):
        folder = Folder.objects.filter(pk=pk).first()
        if folder is None:
            continue  # went with the folder above it
        inside = Folder.objects.filter(path__startswith=folder.path)
        others = Document.objects.filter(folder__in=inside).exclude(pk__in=document_ids)
        if others.exists() or inside.exclude(pk__in=created).exists():
            kept += 1
            continue
        removed += inside.count()
        if Document.global_objects.filter(folder__in=inside).exists():
            trash_folder(user, folder)
        else:
            # Nothing was ever in it, so there is nothing to restore.
            folder.delete()
    left = list(Document.objects.filter(pk__in=document_ids))
    for document in left:
        document.delete()
    forget_documents([document.pk for document in left])

    replaced = Document.deleted_objects.filter(
        pk__in=added.exclude(replaced_document_id=None)
        .exclude(document_id=None)
        .values_list("replaced_document_id", flat=True),
    )
    restored = [document.pk for document in replaced]
    for document in replaced:
        document.restore(strict=False)
    if restored:
        refresh_documents(restored)

    FolderImport.objects.filter(pk=folder_import.pk).update(
        status=Status.ROLLED_BACK,
        finished=timezone.now(),
        modified=timezone.now(),
    )
    result = {
        "documents": count,
        "folders": removed,
        "kept_folders": kept,
        "restored": len(restored),
    }
    record(
        FolderOperation.Kind.UNDO,
        user,
        source=path_label(folder_import.classification_path),
        destination=folder_import.source_name,
        summary={**result, "import": folder_import.pk},
    )
    return result


# ── The report ───────────────────────────────────────────────────────────────


def _cell(value) -> str:
    """Excel runs a cell that begins like a formula."""
    text = str(value if value is not None else "")
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def report(folder_import: FolderImport) -> str:
    """What became of every file, as CSV."""
    items = list(folder_import.items.order_by("position"))
    ids = {item.folder_id for item in items if item.folder_id}
    labels = {
        pk: path_label(step["name"] for step in way)
        for pk, way in trails(Folder.all_objects.filter(pk__in=ids)).items()
    }
    out = io.StringIO()
    # Tells Excel that it is UTF-8; it would garble Arabic otherwise.
    out.write("\ufeff")
    writer = csv.writer(out)
    writer.writerow(
        ["path", "folder", "name", "size", "status", "code", "message", "document"],
    )
    for item in items:
        writer.writerow(
            [
                _cell(value)
                for value in (
                    item.source_path,
                    labels.get(item.folder_id, ""),
                    item.final_name or item.name,
                    item.size,
                    item.status,
                    item.error_code or item.blocked,
                    item.error,
                    item.document_id,
                )
            ],
        )
    return out.getvalue()


# ── Upkeep ───────────────────────────────────────────────────────────────────


def close_abandoned() -> int:
    """
    Previews nobody confirmed hold an archive of possibly gigabytes; imports
    whose worker died or whose browser was closed would never finish.
    """
    cutoff = timezone.now() - timedelta(hours=settings.FOLDER_IMPORT_EXPIRY_HOURS)
    old = FolderImport.objects.filter(modified__lt=cutoff)
    count = 0
    for folder_import in old.filter(status__in=(Status.ANALYZING, Status.READY)):
        folder_import.status = Status.CANCELLED
        folder_import.error_code = "expired"
        folder_import.finished = timezone.now()
        folder_import.save()
        remove_archive(folder_import)
        count += 1
    for folder_import in old.filter(
        status__in=(Status.IMPORTING, Status.CANCELLING),
        items__status=ItemStatus.PLANNED,
    ).distinct():
        shutil.rmtree(scratch_directory(folder_import), ignore_errors=True)
        remove_archive(folder_import)
        folder_import.status = Status.FAILED
        folder_import.error_code = "interrupted"
        folder_import.finished = timezone.now()
        folder_import.save()
        count += 1
    for folder_import in old.filter(
        status__in=(Status.PROCESSING, Status.CANCELLING),
    ):
        items = folder_import.items
        items.filter(status=ItemStatus.AWAITING).update(
            status=ItemStatus.FAILED,
            error_code="upload_interrupted",
        )
        # Finished without the import being told, such as after a crash.
        over = PaperlessTask.objects.filter(
            task_id__in=items.filter(status=ItemStatus.QUEUED).values("task_id"),
            status__in=(states.FAILURE, states.REVOKED, states.SUCCESS),
        ).values_list("task_id", "status")
        for task_id, status in over:
            items.filter(task_id=task_id, status=ItemStatus.QUEUED).update(
                status=ItemStatus.DONE
                if status == states.SUCCESS
                else ItemStatus.FAILED,
                error_code="" if status == states.SUCCESS else "interrupted",
            )
        update_progress(folder_import.pk)
        count += 1
    return count
