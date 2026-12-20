"""
The consume task step that unpacks a ZIP archive (see documents.zip_import).

It runs right after the preflight checks. For an archive it creates a folder
named after the archive (inside the folder the archive was uploaded to, if
any) with the archive's own folders beneath it, queues every file as a
document of its own in its folder, and ends the task: the archive itself is
not kept as a document. A ZIP inside the archive is unpacked in turn when its
own task runs, into a folder of its name.

The files inherit what the archive was uploaded with (owner, permissions,
tags, correspondent, document type, custom fields), except what cannot be
shared: the title and the archive serial number.
"""

from __future__ import annotations

import copy
import shutil
import tempfile
import zipfile
from pathlib import Path

from django.conf import settings

from documents import batches
from documents.consumer import ConsumerPluginMixin
from documents.data_models import ConsumableDocument
from documents.folders import depth_of
from documents.folders import get_or_create_folder
from documents.loggers import LoggingMixin
from documents.models import Folder
from documents.plugins.base import ConsumeTaskPlugin
from documents.plugins.base import NoCleanupPluginMixin
from documents.plugins.base import NoSetupPluginMixin
from documents.plugins.base import StopConsumeTaskError
from documents.plugins.helpers import ProgressStatusOptions
from documents.zip_import import ENTRY_ERRORS
from documents.zip_import import ZipImportError
from documents.zip_import import extract_entry
from documents.zip_import import folder_name_for_archive
from documents.zip_import import is_document_package
from documents.zip_import import is_zip_mime_type
from documents.zip_import import plan_archive
from documents.zip_import import set_entry_time

ZIP_DIRECTORY_PREFIX = "paperless-zip-"

# Archives in archives are unpacked this deep; one further down is stored as a
# file. There are archives that contain themselves and would never end.
MAX_ARCHIVE_DEPTH = 5


class ZipArchivePlugin(
    NoSetupPluginMixin,
    NoCleanupPluginMixin,
    LoggingMixin,
    ConsumerPluginMixin,
    ConsumeTaskPlugin,
):
    NAME: str = "ZipArchivePlugin"
    logging_name = "paperless.consumer.zip"

    @property
    def able_to_run(self) -> bool:
        if not settings.CONSUMER_ZIP_EXTRACT:
            return False
        if self.metadata.archive_depth >= MAX_ARCHIVE_DEPTH:
            return False
        if not is_zip_mime_type(self.input_doc.mime_type):
            return False
        if Path(self.filename).suffix.lower() not in (".zip", ""):
            # A file format that happens to be a ZIP: .pages, .key, .cbz, .apk...
            return False
        try:
            with zipfile.ZipFile(self.input_doc.original_file) as archive:
                return not is_document_package(archive)
        except (zipfile.BadZipFile, OSError):
            # Not readable as an archive: stored as a plain file instead.
            return False

    def run(self) -> str | None:
        root_name = folder_name_for_archive(self.filename)
        self._send_unpacking(0, 0)
        try:
            with zipfile.ZipFile(self.input_doc.original_file) as archive:
                plan = plan_archive(
                    archive,
                    root_name=root_name,
                    max_files=settings.CONSUMER_ZIP_MAX_FILES,
                    max_total_bytes=settings.CONSUMER_ZIP_MAX_UNCOMPRESSED_MB
                    * 1024
                    * 1024,
                    max_ratio=settings.CONSUMER_ZIP_MAX_RATIO,
                )
                if not plan.files:
                    raise ZipImportError(
                        f"no files to import ({len(plan.skipped)} skipped)",
                        "archive_empty",
                    )
                self._check_free_space(plan.total_size)
                batch = batches.Batch(
                    id=self.task_id,
                    filename=self.filename,
                    total=len(plan.files),
                    owner_id=self.metadata.owner_id,
                    skipped=len(plan.skipped),
                )
                batches.start(batch)
                root = self._root_folder(root_name)
                extract_dir = Path(
                    tempfile.mkdtemp(
                        dir=settings.SCRATCH_DIR,
                        prefix=ZIP_DIRECTORY_PREFIX,
                    ),
                )
                # Not removed on failure: files already queued are read from it.
                queued, skipped = self._extract_and_queue(
                    archive,
                    plan,
                    root,
                    extract_dir,
                    batch,
                )
        except ZipImportError as e:
            self._fail(e.code, f"{self.filename}: {e}")
        except zipfile.BadZipFile as e:
            self._fail("archive_damaged", f"{self.filename}: {e}", exception=e)

        skipped += plan.skipped
        for name, reason in skipped:
            self.log.warning(f"{self.filename}: skipped {name} ({reason})")

        # The archive is now its files; it is not kept itself.
        self.input_doc.original_file.unlink(missing_ok=True)

        msg = f"Unpacked {queued} file(s) into folder «{root.name}»"
        if skipped:
            msg += f", {len(skipped)} skipped"
        # Unpacked, not finished: its files are still to be processed, and each
        # of them moves the archive's progress on.
        batches.send_progress(
            self.status_mgr,
            batch,
            batches.progress(batch.id, batch.total, batch.skipped),
        )
        raise StopConsumeTaskError(msg)

    def _send_unpacking(self, current: int, total: int) -> None:
        self._send_progress(
            int(batches.UNPACK_SHARE * current / total) if total else 0,
            100,
            ProgressStatusOptions.WORKING,
            "unpacking_archive",
            detail={"stage": "unpack", "current": current, "total": total}
            if total
            else None,
        )

    @staticmethod
    def _check_free_space(needed: int) -> None:
        free = shutil.disk_usage(settings.SCRATCH_DIR).free
        if free < needed + settings.UPLOAD_MIN_FREE_SPACE:
            raise ZipImportError(
                f"unpacking needs {needed // 1024**2} MB, only "
                f"{free // 1024**2} MB are free",
                "archive_no_space",
            )

    def _root_folder(self, name: str) -> Folder:
        """
        The archive's folder. The same archive uploaded again lands in the same
        folder (its files are then duplicates and skipped), not in a new copy.
        """
        parent = None
        if self.metadata.folder_id:
            parent = Folder.objects.filter(pk=self.metadata.folder_id).first()
        return get_or_create_folder(parent, name, self.metadata.owner_id)

    def _extract_and_queue(self, archive, plan, root, extract_dir, batch):
        from documents import tasks

        folders: dict[tuple[str, ...], Folder] = {(): root}
        room = Folder.MAX_NESTING_DEPTH - depth_of(root)
        written = 0
        limit = settings.CONSUMER_ZIP_MAX_UNCOMPRESSED_MB * 1024 * 1024
        queued = 0
        skipped: list[tuple[str, str]] = []

        for index, planned in enumerate(plan.files):
            # Deeper than folders may nest: the file goes in the deepest one.
            path = planned.folders[: max(room, 0)]
            folder = self._folder_at(folders, path)

            target_dir = extract_dir / f"{index:05d}"
            target_dir.mkdir()
            target = target_dir / planned.name
            try:
                written += extract_entry(
                    archive,
                    planned.info,
                    target,
                    limit - written,
                )
            except ENTRY_ERRORS as e:
                # Only this file is lost, the others are still imported.
                skipped.append((planned.name, str(e) or type(e).__name__))
                shutil.rmtree(target_dir, ignore_errors=True)
                batches.record(
                    batch,
                    f"entry-{index}",
                    failed=True,
                    filename=planned.name,
                    message="archive_entry_unreadable",
                )
                continue
            set_entry_time(target, planned.info.date_time)

            overrides = copy.deepcopy(self.metadata)
            overrides.filename = planned.name
            overrides.title = None
            overrides.asn = None
            overrides.folder_id = folder.pk
            overrides.archive_depth += 1
            # The archive was the file of the import, not each of its files.
            overrides.import_item_id = None
            overrides.replaces_id = None

            tasks.consume_file.delay(
                ConsumableDocument(
                    source=self.input_doc.source,
                    mailrule_id=self.input_doc.mailrule_id,
                    original_file=target.resolve(),
                    original_path=self.input_doc.original_file,
                    batch=batch,
                ),
                overrides,
            )
            queued += 1
            if index % 25 == 0:
                self._send_unpacking(index, len(plan.files))
        return queued, skipped

    def _folder_at(self, folders: dict, path: tuple[str, ...]) -> Folder:
        if path in folders:
            return folders[path]
        parent = self._folder_at(folders, path[:-1])
        folder = get_or_create_folder(parent, path[-1], self.metadata.owner_id)
        folders[path] = folder
        return folder
