import csv
import datetime
import io
import uuid
import zipfile
from pathlib import Path
from unittest import mock

from celery import states
from django.contrib.auth.models import Permission
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from documents import folder_import
from documents import tasks
from documents import upload_queue
from documents.models import Correspondent
from documents.models import Document
from documents.models import DocumentClassification
from documents.models import DocumentType
from documents.models import Folder
from documents.models import FolderImport
from documents.models import FolderImportItem
from documents.models import PaperlessTask
from documents.models import Tag
from documents.signals.handlers import before_task_publish_handler
from documents.tests.utils import DirectoriesMixin
from documents.zip_import import ZipImportError
from documents.zip_plugin import MAX_ARCHIVE_DEPTH

URL = "/api/folder_imports/"


def make_zip(entries: dict[str, bytes | None], *, symlink: str = "") -> bytes:
    """A zip archive; None stands for a folder."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            if data is None:
                archive.writestr(zipfile.ZipInfo(name.rstrip("/") + "/"), b"")
            else:
                archive.writestr(name, data)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = 0o120777 << 16
            archive.writestr(info, "/etc/passwd")
    return buffer.getvalue()


class ImportTestCase(DirectoriesMixin, APITestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.user = self.make_user("alice")
        self.client.force_authenticate(self.user)
        self.documents = Folder.objects.create(name="الوثائق", owner=self.user)
        self.contracts = Folder.objects.create(
            name="العقود",
            parent=self.documents,
            owner=self.user,
        )
        # What Celery would carry: (task id, input_doc, overrides)
        self.queue: list = []

        def publish(task_self, args=None, kwargs=None, task_id=None, **options):
            task_id = task_id or str(uuid.uuid4())
            before_task_publish_handler(
                headers={"task": "documents.tasks.consume_file", "id": task_id},
                body=(args, {}, {}),
                routing_key=options.get("queue", "fast"),
            )
            self.queue.append((task_id, *args))
            return mock.Mock(id=task_id)

        for target, replacement in (
            ("documents.tasks.consume_file.apply_async", None),
            (
                "documents.tasks.analyze_folder_import.delay",
                tasks.analyze_folder_import,
            ),
            ("documents.tasks.run_folder_import.delay", tasks.run_folder_import),
            ("documents.tasks.bulk_update_documents.delay", mock.Mock()),
            ("documents.bulk_edit.after_documents_deleted", mock.Mock()),
            ("documents.plugins.helpers.BaseStatusManager.send", mock.Mock()),
        ):
            if replacement is None:

                def replacement(args=None, kwargs=None, **options):
                    return publish(None, args, kwargs, **options)

            patcher = mock.patch(target, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def make_user(self, name):
        user = User.objects.create_user(name)
        user.user_permissions.add(
            *Permission.objects.filter(
                codename__in=["view_document", "add_document", "change_document"],
            ),
        )
        return user

    def call(self, method, path="", data=None, expect=200):
        with self.captureOnCommitCallbacks(execute=True):
            response = getattr(self.client, method)(
                f"{URL}{path}",
                data,
                format="json" if method != "get" else None,
            )
        self.assertEqual(response.status_code, expect, getattr(response, "data", ""))
        return response.data

    def upload(self, data: bytes, name="Project.zip") -> str:
        response = self.client.post(
            "/api/documents/upload_sessions/",
            {"filename": name, "size": len(data), "fingerprint": uuid.uuid4().hex},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        session = response.data["id"]
        response = self.client.put(
            f"/api/documents/upload_sessions/{session}/chunks/0/",
            data,
            content_type="application/octet-stream",
        )
        self.assertLess(response.status_code, 300)
        return session

    def start(self, entries, *, to="contracts", name="Project.zip", **options) -> int:
        archive = entries if isinstance(entries, bytes) else make_zip(entries)
        destination = getattr(self, to).pk if to else None
        data = self.call(
            "post",
            data={
                "upload_session": self.upload(archive, name),
                "destination": destination,
                **options,
            },
            expect=201,
        )
        return data["id"]

    def preview(self, pk):
        return self.call("get", f"{pk}/preview/")

    def files(self, pk, issue=""):
        rows = self.call("get", f"{pk}/files/?issue={issue}&page_size=1000")["results"]
        return {row["source"]: row for row in rows}

    def tree(self, pk):
        return {
            " > ".join(folder["path"]): folder["files"]
            for folder in self.preview(pk)["folders"]
            if folder["created"]
        }

    def work(self, *, fail=()):
        """The worker: consumes what is queued."""
        while self.queue:
            task_id, input_doc, overrides = self.queue.pop(0)
            with mock.patch(
                "documents.consumer.ConsumerPlugin.run_post_consume_script",
            ):
                tasks.consume_file.push_request(id=task_id)
                try:
                    if overrides.filename in fail:
                        with (
                            mock.patch(
                                "documents.tasks.ConsumerPlugin.run",
                                side_effect=RuntimeError("broken"),
                            ),
                            self.assertRaises(RuntimeError),
                        ):
                            tasks.consume_file.run(input_doc, overrides)
                        state = states.FAILURE
                    else:
                        tasks.consume_file.run(input_doc, overrides)
                        state = states.SUCCESS
                    PaperlessTask.objects.filter(task_id=task_id).update(status=state)
                finally:
                    tasks.consume_file.pop_request()

    def run_import(self, entries, **options) -> int:
        pk = self.start(entries, **options)
        self.call("post", f"{pk}/commit/")
        self.work()
        return pk

    def document(self, title, folder, content=b"", **kwargs):
        import hashlib

        return Document.objects.create(
            title=title,
            folder=folder,
            owner=kwargs.pop("owner", self.user),
            checksum=hashlib.md5(content or uuid.uuid4().bytes).hexdigest(),
            mime_type="text/plain",
            original_filename=f"{title}.txt",
            **kwargs,
        )


class TestPreview(ImportTestCase):
    def test_nothing_is_stored_before_commit(self):
        pk = self.start(
            {
                "Project/plans/a.txt": b"a",
                "Project/b.txt": b"b",
                "Project/empty/": None,
            },
        )
        data = self.preview(pk)
        self.assertEqual(data["status"], "ready")
        self.assertEqual(data["classification_path"], ["الوثائق", "العقود"])
        self.assertEqual(
            self.tree(pk),
            {"Project": 1, "Project > plans": 1, "Project > empty": 0},
        )
        self.assertEqual(data["summary"]["new_folders"], 3)
        self.assertEqual(data["summary"]["files"], 2)
        self.assertEqual(data["summary"]["bytes"], 2)
        self.assertEqual(data["summary"]["issues"], {"empty_folder": 1})
        self.assertEqual(Folder.objects.count(), 2)
        self.assertFalse(Document.objects.exists())
        self.assertEqual(self.queue, [])

    def test_destination_is_required(self):
        session = self.upload(make_zip({"a.txt": b"a"}))
        error = self.call("post", data={"upload_session": session}, expect=400)
        self.assertEqual(error["code"], "destination_required")
        # The upload is still there for the next try, also after a wrong folder.
        error = self.call(
            "post",
            data={"upload_session": session, "destination": 999999},
            expect=404,
        )
        self.assertEqual(error["code"], "destination_not_found")
        # The top level has to be chosen, too.
        data = self.call(
            "post",
            data={"upload_session": session, "destination": None},
            expect=201,
        )
        # The same request again, as after a lost response.
        again = self.call(
            "post",
            data={"upload_session": session, "destination": None},
            expect=201,
        )
        self.assertEqual(data["id"], again["id"])

    def test_root_folder_or_contents_only(self):
        one_top = {"Inner/x/a.txt": b"a", "__MACOSX/Inner/._a.txt": b"junk"}
        pk = self.start(one_top)
        self.assertEqual(set(self.tree(pk)), {"Inner", "Inner > x"})
        self.call("patch", f"{pk}/", {"keep_root": False})
        self.assertEqual(set(self.tree(pk)), {"x"})

        no_top = {"x/a.txt": b"a", "b.txt": b"b"}
        pk = self.start(no_top)
        self.assertEqual(set(self.tree(pk)), {"Project", "Project > x"})
        self.call("patch", f"{pk}/", {"keep_root": False})
        self.assertEqual(set(self.tree(pk)), {"x"})

    def test_what_is_left_out(self):
        archive = make_zip(
            {
                "ok.txt": b"fine",
                "../escape.txt": b"x",
                "/absolute.txt": b"x",
                "C:/drive.txt": b"x",
                "zero.txt": b"",
                ".DS_Store": b"junk",
                "a/b.zip": b"PK",
                "drawing.xyz": b"123",
                "what?.txt": b"name",
            },
            symlink="link.txt",
        )
        pk = self.start(archive)
        files = self.files(pk)
        self.assertEqual(
            {source: row["skip_reason"] for source, row in files.items()},
            {
                "ok.txt": "",
                "../escape.txt": "unsafe_path",
                "/absolute.txt": "unsafe_path",
                "C:/drive.txt": "unsafe_path",
                "zero.txt": "empty_file",
                ".DS_Store": "junk",
                "a/b.zip": "",
                "drawing.xyz": "",
                "what?.txt": "",
                "link.txt": "symlink",
            },
        )
        self.assertEqual(files["a/b.zip"]["issues"], ["nested_archive"])
        self.assertEqual(files["drawing.xyz"]["issues"], ["unsupported_type"])
        self.assertEqual(files["what?.txt"]["issues"], ["invalid_name"])
        self.assertEqual(files["what?.txt"]["name"], "what_.txt")
        self.assertEqual(set(self.files(pk, "empty_file")), {"zero.txt"})
        self.assertNotIn("ok.txt", self.files(pk, "any"))

        self.call("patch", f"{pk}/", {"include_junk": True})
        self.assertTrue(self.files(pk)[".DS_Store"]["imported"])

    def test_damaged_and_encrypted_files(self):
        data = make_zip({"good.txt": b"good", "bad.txt": b"UNIQUEDATA" * 3})
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = archive.getinfo("bad.txt")
            start = info.header_offset + 30 + len("bad.txt")
        damaged = bytearray(data)
        damaged[start + 2] ^= 0xFF
        pk = self.start(bytes(damaged))
        files = self.files(pk)
        self.assertEqual(files["bad.txt"]["skip_reason"], "unreadable")
        self.assertTrue(files["good.txt"]["imported"])

        encrypted = bytearray(make_zip({"secret.txt": b"secret", "a.txt": b"a"}))
        central = encrypted.index(b"PK\x01\x02")
        encrypted[central + 8] |= 1
        files = self.files(self.start(bytes(encrypted)))
        self.assertEqual(files["secret.txt"]["skip_reason"], "encrypted")

    def failed(self, archive, code, **kwargs):
        pk = self.start(archive, **kwargs)
        data = self.call("get", f"{pk}/")
        self.assertEqual((data["status"], data["error_code"]), ("failed", code))
        self.assertFalse(Path(FolderImport.objects.get(pk=pk).file).exists())
        self.call("get", f"{pk}/preview/", expect=409)

    def test_archives_that_are_refused(self):
        self.failed(b"PK\x03\x04 not really", "archive_damaged")
        self.failed(make_zip({}), "archive_empty")
        self.failed(
            make_zip({"[Content_Types].xml": b"x", "word/document.xml": b"x"}),
            "not_an_archive",
        )
        self.failed(
            make_zip({"zeros.bin": b"\0" * (11 * 1024 * 1024)}),
            "archive_suspicious",
        )
        with override_settings(CONSUMER_ZIP_MAX_FILES=1, FOLDER_IMPORT_MAX_FILES=1):
            self.failed(make_zip({"a": b"1", "b": b"2"}), "import_too_many_files")
        with override_settings(CONSUMER_ZIP_MAX_UNCOMPRESSED_MB=0):
            self.failed(make_zip({"a": b"1"}), "import_too_large")

    def test_large_single_files(self):
        with override_settings(CONSUMER_ZIP_MAX_FILE_MB=1):
            data = bytes(range(256)) * 4096 + b"x"
            pk = self.start({"big.bin": data, "small.txt": b"s"})
        self.assertEqual(self.files(pk)["big.bin"]["skip_reason"], "file_too_large")

    def test_names(self):
        decomposed = "cafe\u0301"
        pk = self.start(
            {
                "المشروع الأول/خطة العمل.txt": b"1",
                f"المشروع الأول/{decomposed}.txt": b"2",
                "المشروع الأول/Plans/a.txt": b"3",
                "المشروع الأول/PLANS/b.txt": b"4",
                "المشروع الأول/Plans/A.txt": b"5",
            },
        )
        data = self.preview(pk)
        # Two spellings of one folder become one folder.
        self.assertEqual(
            self.tree(pk),
            {"المشروع الأول": 2, "المشروع الأول > Plans": 3},
        )
        self.assertEqual(data["summary"]["issues"]["name_differs_by_case"], 1)
        names = {row["name"] for row in self.files(pk).values()}
        self.assertIn("caf\u00e9.txt", names)
        # Two files that differ by case only: the second gets a number.
        self.assertIn("A (2).txt", names)

    def test_files_of_programming_tools(self):
        pk = self.start(
            {
                "app/readme.txt": b"r",
                "app/node_modules/lib/a.txt": b"a",
                "app/.next/cache/": None,
                # A name people do give to folders.
                "app/build/plan.txt": b"p",
            },
        )
        self.assertEqual(set(self.files(pk, "junk")), {"app/node_modules/lib/a.txt"})
        self.assertEqual(set(self.tree(pk)), {"app", "app > build"})
        self.call("patch", f"{pk}/", {"include_junk": True})
        self.assertIn("app > node_modules > lib", self.tree(pk))

    def test_too_deep(self):
        with mock.patch.object(Folder, "MAX_NESTING_DEPTH", 4):
            pk = self.start({"1/2/3/4/a.txt": b"a"})
            self.assertEqual(set(self.tree(pk)), {"1", "1 > 2"})
            self.assertEqual(self.files(pk)["1/2/3/4/a.txt"]["issues"], ["too_deep"])

    def test_only_its_uploader(self):
        pk = self.start({"a.txt": b"a"})
        self.client.force_authenticate(self.make_user("bob"))
        for path in ("", "preview/", "files/", "report/"):
            self.call("get", f"{pk}/{path}", expect=404)
        for path in ("commit/", "cancel/", "rollback/"):
            self.call("post", f"{pk}/{path}", expect=404)
        self.assertEqual(self.call("get")["count"], 0)

    def test_permission(self):
        viewer = User.objects.create_user("viewer")
        self.client.force_authenticate(viewer)
        data = {"name": "x", "entries": [], "destination": None}
        self.assertEqual(
            self.call("post", data=data, expect=403)["code"],
            "permission_denied",
        )


class TestConflicts(ImportTestCase):
    def setUp(self):
        super().setUp()
        self.project = Folder.objects.create(
            name="project",
            parent=self.contracts,
            owner=self.user,
        )
        self.there = self.document("Plan", self.project)
        self.same = self.document("same", self.documents, b"same content")
        self.pk = self.start(
            {
                "Project/plan.txt": b"new plan",
                "Project/copy.txt": b"same content",
                "Project/twice 1.txt": b"twice",
                "Project/twice 2.txt": b"twice",
            },
        )

    def test_the_safe_defaults(self):
        data = self.preview(self.pk)
        # The existing folder goes on being used, though spelled differently.
        self.assertEqual(data["summary"]["new_folders"], 0)
        self.assertEqual(data["summary"]["existing_folders"], 1)
        files = self.files(self.pk)
        self.assertEqual(files["Project/plan.txt"]["name"], "plan (2).txt")
        self.assertEqual(files["Project/plan.txt"]["issues"], ["name_conflict"])
        self.assertEqual(files["Project/copy.txt"]["skip_reason"], "duplicate")
        self.assertEqual(files["Project/copy.txt"]["duplicate_of"], self.same.pk)
        self.assertEqual(
            files["Project/twice 2.txt"]["skip_reason"],
            "duplicate_in_archive",
        )
        # Each file counts once, though its remark is also the reason.
        self.assertEqual(data["summary"]["issues"]["duplicate_in_archive"], 1)

    def test_choices_for_all(self):
        for choice, expected in {
            "skip": ("plan.txt", "name_conflict", None),
            "rename": ("plan (2).txt", "", None),
            "keep_both": ("plan.txt", "", None),
            "overwrite": ("plan.txt", "", self.there.pk),
        }.items():
            self.call("patch", f"{self.pk}/", {"on_conflict": choice})
            row = self.files(self.pk)["Project/plan.txt"]
            self.assertEqual(
                (row["name"], row["skip_reason"], row["replaces"]),
                expected,
                choice,
            )
        self.call("patch", f"{self.pk}/", {"keep_duplicates": True})
        self.assertEqual(self.preview(self.pk)["summary"]["files"], 4)

    def test_choices_for_single_files(self):
        ids = {source: row["id"] for source, row in self.files(self.pk).items()}
        self.call(
            "post",
            f"{self.pk}/resolve/",
            {"items": [ids["Project/copy.txt"]], "resolution": "keep_both"},
        )
        self.call(
            "post",
            f"{self.pk}/resolve/",
            {"items": [ids["Project/twice 1.txt"]], "resolution": "skip"},
        )
        self.call(
            "post",
            f"{self.pk}/resolve/",
            {"items": [ids["Project/plan.txt"]], "mapped_to": ["Other", "2024"]},
        )
        files = self.files(self.pk)
        self.assertTrue(files["Project/copy.txt"]["imported"])
        self.assertEqual(
            files["Project/twice 1.txt"]["skip_reason"],
            "skipped_by_user",
        )
        # The other one of the two is no duplicate any more.
        self.assertTrue(files["Project/twice 2.txt"]["imported"])
        self.assertEqual(files["Project/plan.txt"]["folder"], ["Other", "2024"])
        self.assertEqual(files["Project/plan.txt"]["issues"], [])
        self.assertEqual(set(self.tree(self.pk)), {"Other", "Other > 2024"})

    def test_duplicates_of_documents_one_cannot_see(self):
        Document.objects.filter(pk=self.same.pk).update(owner=self.make_user("bob"))
        row = self.files(self.pk)["Project/copy.txt"]
        self.assertEqual(row["skip_reason"], "duplicate")
        self.assertIsNone(row["duplicate_of"])

    def test_overwriting_and_taking_it_back(self):
        self.call("patch", f"{self.pk}/", {"on_conflict": "overwrite"})
        self.call("post", f"{self.pk}/commit/")
        self.work()
        self.assertTrue(Document.deleted_objects.filter(pk=self.there.pk).exists())
        new = Document.objects.get(title="plan")
        self.assertEqual(new.folder, self.project)

        result = self.call("post", f"{self.pk}/rollback/")
        self.assertEqual((result["documents"], result["restored"]), (2, 1))
        self.assertTrue(Document.objects.filter(pk=self.there.pk).exists())
        self.assertFalse(Document.objects.filter(title="plan").exists())
        # It was there before the import.
        self.assertTrue(Folder.objects.filter(pk=self.project.pk).exists())

    def test_keeping_a_duplicate(self):
        self.call("patch", f"{self.pk}/", {"keep_duplicates": True})
        self.call("post", f"{self.pk}/commit/")
        self.work()
        copies = Document.objects.filter(checksum=self.same.checksum)
        self.assertEqual(
            sorted(copies.values_list("copy_number", flat=True)),
            [0, 1],
        )


class TestCommit(ImportTestCase):
    entries = {
        "Project/a.txt": b"file a",
        "Project/sub/b.txt": b"file b",
        "Project/sub/deeper/c.txt": b"file c",
    }

    def test_everything_arrives(self):
        pk = self.start(self.entries)
        file = Path(FolderImport.objects.get(pk=pk).file)
        self.assertTrue(file.exists())
        data = self.call("post", f"{pk}/commit/")
        self.assertEqual(data["status"], "processing")
        self.assertEqual(len(data["created_folders"]), 3)
        self.assertFalse(file.exists())
        self.work()
        data = self.call("get", f"{pk}/")
        self.assertEqual(data["status"], "done")
        self.assertEqual((data["files_done"], data["files_total"]), (3, 3))
        self.assertEqual(data["items"], {"done": 3})
        c = Document.objects.get(title="c")
        self.assertEqual(c.folder.name, "deeper")
        self.assertEqual(c.size, len(b"file c"))
        self.assertEqual(c.owner, self.user)
        item = FolderImportItem.objects.get(name="c.txt")
        self.assertEqual(item.document_id, c.pk)
        self.assertEqual(
            list(self.dirs.scratch_dir.glob("paperless-zip-import-*/*")),
            [],
        )
        # Only once.
        error = self.call("post", f"{pk}/commit/", expect=409)
        self.assertEqual(error["code"], "import_wrong_state")

    def test_path_is_created_only_when_confirmed(self):
        pk = self.start(self.entries, segments=["2024", "Q1"])
        data = self.preview(pk)
        self.assertEqual(data["new_segments"], ["2024", "Q1"])
        self.assertEqual(
            data["classification_path"],
            ["الوثائق", "العقود", "2024", "Q1"],
        )
        self.assertIn("2024 > Q1 > Project", self.tree(pk))
        error = self.call("post", f"{pk}/commit/", expect=409)
        self.assertEqual(error["code"], "destination_segments_missing")
        self.assertEqual(error["segments"], ["2024", "Q1"])
        self.assertEqual(Folder.objects.count(), 2)

        self.call("patch", f"{pk}/", {"create_segments": True})
        self.call("post", f"{pk}/commit/")
        self.work()
        way = Document.objects.get(title="a").folder
        self.assertEqual(way.name, "Project")
        self.assertEqual(way.parent.name, "Q1")
        self.assertEqual(way.parent.parent.parent, self.contracts)

    def test_destination_deleted_meanwhile(self):
        pk = self.start(self.entries)
        self.client.delete(f"/api/folders/{self.documents.pk}/")
        error = self.call("post", f"{pk}/commit/", expect=404)
        # Not to the top level instead.
        self.assertEqual(error["code"], "destination_not_found")
        self.assertFalse(Folder.objects.exists())

    def test_nothing_remains_when_unpacking_fails(self):
        pk = self.start(self.entries)
        with mock.patch(
            "documents.folder_import.extract_entry",
            side_effect=[1, OSError(28, "No space left on device")],
        ):
            self.client.raise_request_exception = False
            self.client.post(f"{URL}{pk}/commit/")
        data = self.call("get", f"{pk}/")
        self.assertEqual(
            (data["status"], data["error_code"]),
            ("failed", "archive_no_space"),
        )
        self.assertEqual(Folder.objects.count(), 2)
        self.assertEqual(self.queue, [])
        self.assertEqual(
            list(self.dirs.scratch_dir.glob("paperless-zip-import-*")),
            [],
        )

    def test_nothing_remains_when_the_queue_is_down(self):
        pk = self.start(self.entries)
        self.client.raise_request_exception = False
        with mock.patch(
            "documents.tasks.consume_file.delay",
            side_effect=ConnectionError("redis"),
        ):
            self.client.post(f"{URL}{pk}/commit/")
        self.assertEqual(self.call("get", f"{pk}/")["status"], "failed")
        self.assertEqual(Folder.objects.count(), 2)

    def test_not_enough_space(self):
        pk = self.start(self.entries)
        with mock.patch(
            "documents.folder_import.shutil.disk_usage",
            return_value=mock.Mock(free=5),
        ):
            self.call("post", f"{pk}/commit/")
        self.assertEqual(self.call("get", f"{pk}/")["error_code"], "archive_no_space")

    def test_one_failed_file_and_the_report(self):
        pk = self.start({**self.entries, "Project/=cmd.txt": b"x", "Project/0": b""})
        self.call("post", f"{pk}/commit/")
        self.work(fail=["b.txt"])
        data = self.call("get", f"{pk}/")
        self.assertEqual(data["status"], "done")
        self.assertEqual(data["items"], {"done": 3, "failed": 1, "skipped": 1})

        response = self.client.get(f"{URL}{pk}/report/")
        text = response.content.decode("utf-8")
        self.assertTrue(text.startswith("\ufeff"))
        rows = {row["path"]: row for row in csv.DictReader(io.StringIO(text[1:]))}
        self.assertEqual(rows["Project/sub/b.txt"]["status"], "failed")
        self.assertEqual(rows["Project/sub/b.txt"]["message"], "broken")
        self.assertEqual(
            rows["Project/a.txt"]["folder"],
            "الوثائق > العقود > Project",
        )
        self.assertEqual(rows["Project/0"]["code"], "empty_file")
        # Excel would run it.
        self.assertEqual(rows["Project/=cmd.txt"]["name"], "'=cmd.txt")

    def test_retrying_a_failed_file(self):
        pk = self.start(self.entries)
        self.call("post", f"{pk}/commit/")
        self.work(fail=["b.txt"])
        task = PaperlessTask.objects.get(status=states.FAILURE)
        self.assertEqual(upload_queue.retry([task]), 1)
        self.work()
        self.assertEqual(self.call("get", f"{pk}/")["items"], {"done": 3})
        self.assertEqual(Document.objects.get(title="b").folder.name, "sub")

    def test_rollback(self):
        pk = self.run_import(self.entries)
        result = self.call("post", f"{pk}/rollback/")
        self.assertEqual(result["documents"], 3)
        self.assertEqual(result["folders"], 3)
        self.assertFalse(Document.objects.exists())
        self.assertEqual(Folder.objects.count(), 2)
        self.assertEqual(self.call("get", f"{pk}/")["status"], "rolled_back")
        self.call("post", f"{pk}/rollback/", expect=409)

    def test_rollback_leaves_other_peoples_work(self):
        pk = self.run_import(self.entries)
        sub = Folder.objects.get(name="sub")
        mine = self.document("added later", sub)
        result = self.call("post", f"{pk}/rollback/")
        self.assertEqual(result["kept_folders"], 2)
        self.assertEqual(list(Document.objects.all()), [mine])
        self.assertEqual(Document.objects.get().folder, sub)
        self.assertFalse(Folder.objects.filter(name="deeper").exists())

    def test_importing_again_continues_in_the_same_folders(self):
        self.run_import(self.entries)
        pk = self.run_import({**self.entries, "Project/sub/d.txt": b"new"})
        self.assertEqual(Folder.objects.count(), 5)
        self.assertEqual(Document.objects.count(), 4)
        self.assertEqual(self.call("get", f"{pk}/")["items"], {"done": 1, "skipped": 3})

    def test_after_the_original_went_to_the_trash(self):
        self.run_import({"a.txt": b"file a"})
        Document.objects.get().delete()
        self.run_import({"a.txt": b"file a"})
        self.assertEqual(Document.objects.count(), 1)

    def test_archive_in_the_archive(self):
        self.run_import({"inner.zip": make_zip({"x/y.txt": b"y"}), "a.txt": b"a"})
        y = Document.objects.get(title="y")
        self.assertEqual(
            [y.folder.name, y.folder.parent.name, y.folder.parent.parent.name],
            ["x", "inner", "Project"],
        )

    def test_archives_do_not_nest_forever(self):
        data = make_zip({"a.txt": b"a"})
        for _ in range(MAX_ARCHIVE_DEPTH + 2):
            data = make_zip({"in.zip": data})
        self.run_import(data)
        # The one that is too deep is kept as a file.
        self.assertEqual(Document.objects.get().mime_type, "application/zip")


class TestCancel(ImportTestCase):
    entries = TestCommit.entries

    def test_before_commit(self):
        pk = self.start(self.entries)
        file = Path(FolderImport.objects.get(pk=pk).file)
        self.assertEqual(self.call("post", f"{pk}/cancel/")["status"], "cancelled")
        self.assertFalse(file.exists())
        self.call("post", f"{pk}/commit/", expect=409)

    def test_while_reading(self):
        original = folder_import._read_entry

        def cancel_meanwhile(archive, info, item, progress):
            FolderImport.objects.update(status="cancelled")
            progress.last = 0
            original(archive, info, item, progress)

        with mock.patch.object(folder_import, "_read_entry", cancel_meanwhile):
            pk = self.start(self.entries)
        self.assertEqual(self.call("get", f"{pk}/")["status"], "cancelled")
        self.assertFalse(Path(FolderImport.objects.get(pk=pk).file).exists())
        self.assertFalse(FolderImportItem.objects.exists())

    def test_while_unpacking(self):
        pk = self.start(self.entries)
        real = folder_import.extract_entry

        def cancel_meanwhile(*args):
            folder_import.cancel(self.user, pk)
            return real(*args)

        with mock.patch.object(folder_import, "extract_entry", cancel_meanwhile):
            self.call("post", f"{pk}/commit/")
        self.assertEqual(self.call("get", f"{pk}/")["status"], "cancelled")
        self.assertEqual(Folder.objects.count(), 2)
        self.assertEqual(self.queue, [])

    def test_while_processing(self):
        pk = self.start(self.entries)
        self.call("post", f"{pk}/commit/")
        rest = self.queue[1:]
        self.queue = self.queue[:1]
        self.work()
        self.assertEqual(self.call("post", f"{pk}/cancel/")["status"], "cancelled")
        # Messages in the queue find that they are not wanted any more.
        for task_id, *_ in rest:
            self.assertFalse(upload_queue.claim(task_id))
        data = self.call("get", f"{pk}/")
        self.assertEqual(data["items"], {"done": 1, "cancelled": 2})
        self.assertEqual(Document.objects.count(), 1)
        # And what did arrive can be removed as well.
        self.call("post", f"{pk}/rollback/")
        self.assertFalse(Document.objects.exists())

    def test_while_the_files_are_being_queued(self):
        pk = self.start(self.entries)
        real = tasks.consume_file.delay

        def cancel_after_the_first(*args):
            result = real(*args)
            if len(self.queue) == 1:
                FolderImportItem.objects.filter(
                    pk=args[1].import_item_id,
                ).update(task_id=result.id)
                folder_import.cancel(self.user, pk)
            return result

        with mock.patch.object(tasks.consume_file, "delay", cancel_after_the_first):
            self.call("post", f"{pk}/commit/")
        self.assertEqual(len(self.queue), 1)
        data = self.call("get", f"{pk}/")
        self.assertEqual(data["status"], "cancelled")
        self.assertEqual(data["items"], {"cancelled": 3})
        # Their files are gone from the disk.
        left = self.dirs.scratch_dir.glob("paperless-zip-import-*/*/*")
        self.assertEqual(list(left), [])

    def test_a_file_that_is_ready_after_the_rollback(self):
        pk = self.start({"a.txt": b"a"})
        self.call("post", f"{pk}/commit/")
        PaperlessTask.objects.update(claimed=True, status=states.STARTED)
        self.call("post", f"{pk}/rollback/")
        task_id, input_doc, overrides = self.queue.pop()
        overrides.folder_id = None
        with (
            mock.patch("documents.upload_queue.claim", return_value=True),
            mock.patch("documents.upload_queue.cancel_requested", return_value=False),
            mock.patch("documents.consumer.raise_if_cancelled"),
        ):
            tasks.consume_file.push_request(id=task_id)
            try:
                with self.assertRaises(Exception):
                    tasks.consume_file.run(input_doc, overrides)
            finally:
                tasks.consume_file.pop_request()
        self.assertFalse(Document.objects.exists())

    def test_finished_while_nobody_could_note_it(self):
        pk = self.start(self.entries)
        self.call("post", f"{pk}/commit/")
        tasks_of = PaperlessTask.objects.order_by("pk")
        for task, state in zip(
            tasks_of,
            (states.SUCCESS, states.FAILURE, states.SUCCESS),
            strict=True,
        ):
            PaperlessTask.objects.filter(pk=task.pk).update(
                status=state,
                date_done=timezone.now() - datetime.timedelta(minutes=5),
            )
        self.assertEqual(folder_import.settle_finished(), 3)
        data = self.call("get", f"{pk}/")
        self.assertEqual(data["status"], "done")
        self.assertEqual(data["items"], {"done": 2, "failed": 1})

    @override_settings(FOLDER_IMPORT_EXPIRY_HOURS=1)
    def test_abandoned(self):
        pk = self.start(self.entries)
        file = Path(FolderImport.objects.get(pk=pk).file)
        self.assertEqual(folder_import.close_abandoned(), 0)
        FolderImport.objects.update(
            modified=timezone.now() - datetime.timedelta(hours=2),
        )
        self.assertEqual(folder_import.close_abandoned(), 1)
        self.assertFalse(file.exists())
        self.assertEqual(self.call("get", f"{pk}/")["error_code"], "expired")


class TestUploadedFolder(ImportTestCase):
    """A folder chosen in the browser: the plan first, then file by file."""

    def start_folder(self, files, **options):
        self.contents = list(files.items())
        data = self.call(
            "post",
            data={
                "name": "Project",
                "entries": [{"path": p, "size": len(c)} for p, c in self.contents],
                "destination": self.contracts.pk,
                **options,
            },
            expect=201,
        )
        self.assertEqual(data["status"], "ready")
        return data["id"]

    def send(self, uploads, expect=200):
        for upload in uploads:
            path, content = self.contents[upload["position"]]
            file = io.BytesIO(content)
            file.name = path.rsplit("/", 1)[-1]
            response = self.client.post(
                "/api/documents/post_document/",
                {"document": file, "import_item": upload["import_item"]},
            )
            self.assertEqual(response.status_code, expect, response.data)

    def test_whole_way(self):
        pk = self.start_folder(
            {
                "Project/a.txt": b"a",
                "Project/sub/b.txt": b"b",
                "Project/Thumbs.db": b"junk",
            },
        )
        self.assertEqual(self.tree(pk), {"Project": 1, "Project > sub": 1})
        data = self.call("post", f"{pk}/commit/")
        self.assertEqual([u["position"] for u in data["uploads"]], [0, 1])
        # The folders are there at once, the files follow.
        self.assertEqual(Folder.objects.count(), 4)
        self.send(data["uploads"])
        self.work()
        self.assertEqual(Document.objects.get(title="b").folder.name, "sub")
        self.assertEqual(self.call("get", f"{pk}/")["status"], "done")
        # Each file once, and one that is refused does not stay on the disk.
        self.assertEqual(Document.objects.count(), 2)
        before = set(self.dirs.scratch_dir.rglob("*.txt"))
        self.send(data["uploads"][:1], expect=409)
        self.assertEqual(set(self.dirs.scratch_dir.rglob("*.txt")), before)

    def test_duplicates_are_found_when_they_arrive(self):
        self.document("known", self.documents, b"known")
        pk = self.start_folder({"Project/k.txt": b"known", "Project/n.txt": b"new"})
        self.send(self.call("post", f"{pk}/commit/")["uploads"])
        while self.queue:
            task_id, input_doc, overrides = self.queue.pop(0)
            tasks.consume_file.push_request(id=task_id)
            try:
                tasks.consume_file.run(input_doc, overrides)
            except Exception as e:
                self.assertIn("duplicate", str(e))
            finally:
                tasks.consume_file.pop_request()
        data = self.call("get", f"{pk}/")
        self.assertEqual(data["items"], {"done": 1, "skipped": 1})
        self.assertEqual(data["status"], "done")

    def test_somebody_elses_item(self):
        pk = self.start_folder({"Project/a.txt": b"a"})
        uploads = self.call("post", f"{pk}/commit/")["uploads"]
        self.client.force_authenticate(self.make_user("bob"))
        self.send(uploads, expect=404)

    @override_settings(FOLDER_IMPORT_EXPIRY_HOURS=1)
    def test_browser_closed(self):
        pk = self.start_folder({"Project/a.txt": b"a", "Project/b.txt": b"b"})
        self.send(self.call("post", f"{pk}/commit/")["uploads"][:1])
        self.work()
        self.assertEqual(self.call("get", f"{pk}/")["status"], "processing")
        FolderImport.objects.update(
            modified=timezone.now() - datetime.timedelta(hours=2),
        )
        folder_import.close_abandoned()
        data = self.call("get", f"{pk}/")
        self.assertEqual(data["status"], "done")
        self.assertEqual(data["items"], {"done": 1, "failed": 1})

    @override_settings(FOLDER_IMPORT_MAX_FILES=1)
    def test_too_many(self):
        data = {
            "name": "x",
            "destination": None,
            "entries": [{"path": "x/a", "size": 1}, {"path": "x/b", "size": 1}],
        }
        error = self.call("post", data=data, expect=400)
        # With the limit, so that the browser can split them up accordingly.
        self.assertEqual(
            (error["code"], error["files"], error["max"]),
            ("import_too_many_files", 2, 1),
        )

    def test_in_parts(self):
        """A large folder: several imports with the same name and destination."""
        first = self.start_folder({"Project/sub/a.txt": b"a"})
        second = self.start_folder({"Project/sub/b.txt": b"b", "Project/c.txt": b"c"})
        for pk, content in (
            (first, {"Project/sub/a.txt": b"a"}),
            (second, {"Project/sub/b.txt": b"b", "Project/c.txt": b"c"}),
        ):
            self.contents = list(content.items())
            self.send(self.call("post", f"{pk}/commit/")["uploads"])
        self.work()
        # One "Project", not two.
        self.assertEqual(Folder.objects.filter(name="Project").count(), 1)
        self.assertEqual(
            Document.objects.filter(folder__name="sub").count(),
            2,
        )
        # Taken back in reverse, nothing is left.
        self.call("post", f"{second}/rollback/")
        self.call("post", f"{first}/rollback/")
        self.assertFalse(Document.objects.exists())
        self.assertFalse(Folder.objects.filter(name="Project").exists())


class TestSharedClassification(ImportTestCase):
    """One choice for all files of a group."""

    def setUp(self):
        super().setUp()
        self.metadata = {
            "document_type": DocumentType.objects.create(name="Contract").pk,
            "correspondent": Correspondent.objects.create(name="Ministry").pk,
            "classification": DocumentClassification.objects.create(name="Secret").pk,
            "storage_path": None,
            "tags": [Tag.objects.create(name=n).pk for n in ("2024", "urgent")],
        }

    def check(self, count):
        documents = Document.objects.all()
        self.assertEqual(documents.count(), count)
        for document in documents:
            self.assertEqual(document.document_type.name, "Contract")
            self.assertEqual(document.correspondent.name, "Ministry")
            self.assertEqual(document.classification.name, "Secret")
            self.assertEqual(
                {tag.name for tag in document.tags.all()},
                {"2024", "urgent"},
            )

    def test_archive(self):
        pk = self.run_import(
            {"a.txt": b"a", "in.zip": make_zip({"b.txt": b"b"})},
            metadata=self.metadata,
        )
        stored = self.call("get", f"{pk}/")["metadata"]
        self.assertNotIn("storage_path", stored)
        self.check(2)

    def loose(self, files, **options):
        """Files without a folder of their own, sent as a group."""
        data = self.call(
            "post",
            data={
                "name": f"{len(files)} files",
                "entries": [{"path": n, "size": len(c)} for n, c in files.items()],
                "keep_root": False,
                "destination": self.contracts.pk,
                **options,
            },
            expect=201,
        )
        uploads = self.call("post", f"{data['id']}/commit/")["uploads"]
        contents = list(files.items())
        for upload in uploads:
            name, content = contents[upload["position"]]
            self.send(name, content, upload["import_item"])
        return data["id"], uploads

    def send(self, name, content, item):
        file = io.BytesIO(content)
        file.name = name
        response = self.client.post(
            "/api/documents/post_document/",
            {"document": file, "import_item": item},
        )
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def test_loose_files(self):
        files = {"a.txt": b"a", "b.txt": b"b", "c.txt": b"c"}
        pk, _ = self.loose(files, metadata=self.metadata)
        self.work()
        self.check(3)
        # Directly in the chosen folder, not in one named after the group.
        self.assertEqual(
            set(Document.objects.values_list("folder", flat=True)),
            {self.contracts.pk},
        )
        self.assertEqual(self.call("get", f"{pk}/")["status"], "done")

    def test_what_was_deleted_meanwhile_is_no_reason_to_fail(self):
        pk = self.start({"a.txt": b"a"}, metadata=self.metadata)
        Correspondent.objects.all().delete()
        self.call("post", f"{pk}/commit/")
        self.work()
        document = Document.objects.get()
        self.assertIsNone(document.correspondent)
        self.assertEqual(document.document_type.name, "Contract")

    def test_only_what_one_may_see(self):
        bob = self.make_user("bob")
        secret = DocumentType.objects.create(name="Bob's", owner=bob)
        tag = Tag.objects.create(name="Bob's", owner=bob)
        for metadata in ({"document_type": secret.pk}, {"tags": [tag.pk]}):
            error = self.call(
                "post",
                data={
                    "name": "x",
                    "entries": [{"path": "a.txt", "size": 1}],
                    "destination": None,
                    "metadata": metadata,
                },
                expect=400,
            )
            self.assertIn("metadata", error)

    def test_sent_again_because_the_answer_was_lost(self):
        _, uploads = self.loose({"a.txt": b"a"})
        before = set(self.dirs.scratch_dir.rglob("*.txt"))
        again = self.send("a.txt", b"a", uploads[0]["import_item"])
        # The same task, not a second one and no error.
        self.assertEqual(len(self.queue), 1)
        self.assertEqual(again, self.queue[0][0])
        self.assertEqual(set(self.dirs.scratch_dir.rglob("*.txt")), before)
        self.work()
        self.assertEqual(Document.objects.count(), 1)


class TestErrors(ImportTestCase):
    def test_errors_carry_codes(self):
        self.assertEqual(ZipImportError("x").code, "archive_damaged")
        self.assertEqual(
            self.call("get", "999999/", expect=404),
            {"code": "upload_not_found", "detail": "The upload does not exist."},
        )
