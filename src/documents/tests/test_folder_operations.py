import datetime
import importlib
import uuid
from unittest import mock

from django.apps import apps
from django.contrib.auth.models import Permission
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import IntegrityError
from django.db import connection
from django.db import transaction
from django.test import SimpleTestCase
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from guardian.shortcuts import assign_perm
from rest_framework import status
from rest_framework.test import APITestCase

from documents import folder_operations
from documents import tasks
from documents.folder_errors import FolderError
from documents.folder_names import InvalidNameError
from documents.folder_names import clean_name
from documents.folder_names import name_key
from documents.folder_names import numbered_name
from documents.folder_names import split_path_label
from documents.folders import rebuild_places
from documents.models import CustomField
from documents.models import CustomFieldInstance
from documents.models import Document
from documents.models import Folder
from documents.models import FolderOperation
from documents.models import Tag
from documents.tests.utils import DirectoriesMixin
from documents.utils import file_md5

URL = "/api/folders/"


class TestNames(SimpleTestCase):
    def test_clean(self):
        for given, expected in {
            "  New   folder ": "New folder",
            "العقود  ٢٠٢٤": "العقود ٢٠٢٤",
            # "é" as one and as two characters.
            "cafe\u0301": "caf\u00e9",
            # Invisible marks that turn the text around.
            "\u202eabc\u200f": "abc",
            "v1.2": "v1.2",
        }.items():
            self.assertEqual(clean_name(given), expected)

    def test_refused(self):
        for given, code in {
            "": "name_empty",
            " \u200f ": "name_empty",
            "a/b": "name_reserved_characters",
            "a\\b": "name_reserved_characters",
            "a:b": "name_reserved_characters",
            "what?": "name_reserved_characters",
            "a\x07b": "name_reserved_characters",
            "..": "name_reserved",
            "CON": "name_reserved",
            "lpt1.txt": "name_reserved",
            "ends with a dot.": "name_reserved",
            "x" * 256: "name_too_long",
        }.items():
            with self.assertRaises(InvalidNameError) as raised:
                clean_name(given)
            self.assertEqual(raised.exception.code, code, given)

    def test_same_name(self):
        self.assertEqual(name_key("Plans"), name_key(" PLANS "))
        self.assertEqual(name_key("cafe\u0301"), name_key("CAF\u00c9"))
        self.assertNotEqual(name_key("عقد"), name_key("عقود"))

    def test_numbered(self):
        taken = {name_key("Scan"), name_key("scan (2)")}
        self.assertEqual(numbered_name("Scan", taken), "Scan (3)")
        self.assertEqual(numbered_name("Other", taken), "Other")
        self.assertEqual(
            numbered_name("Scan", {name_key("Scan.pdf")}, suffix=".pdf"),
            "Scan (2)",
        )
        self.assertEqual(
            len(numbered_name("x" * 128, {"x" * 128}, max_length=128)),
            128,
        )

    def test_path_label(self):
        self.assertEqual(
            split_path_label(" الوثائق > العقود/2024 › يناير "),
            ["الوثائق", "العقود", "2024", "يناير"],
        )


class FolderTestCase(DirectoriesMixin, APITestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.user = self.make_user("alice")
        self.other = self.make_user("bob")
        self.client.force_authenticate(self.user)
        # Project / plans / old      Archive
        self.root = self.folder("Project")
        self.plans = self.folder("plans", self.root)
        self.old = self.folder("old", self.plans)
        self.archive = self.folder("Archive")

        for target in (
            "documents.tasks.bulk_update_documents.delay",
            "documents.bulk_edit.after_documents_deleted",
        ):
            patcher = mock.patch(target)
            setattr(self, target.split(".")[-1], patcher.start())
            self.addCleanup(patcher.stop)

    def make_user(self, name):
        user = User.objects.create_user(name)
        user.user_permissions.add(
            *Permission.objects.filter(
                codename__in=["view_document", "add_document", "change_document"],
            ),
        )
        return user

    def folder(self, name, parent=None, owner=None):
        return Folder.objects.create(
            name=name,
            parent=parent,
            owner=owner or self.user,
        )

    def document(self, title, folder=None, owner=None, *, file=False, **kwargs):
        document = Document.objects.create(
            title=title,
            folder=folder,
            owner=owner or self.user,
            checksum=kwargs.pop("checksum", uuid.uuid4().hex),
            mime_type="application/pdf",
            original_filename=f"{title}.pdf",
            **kwargs,
        )
        if file:
            document.filename = f"{document.pk:07}.pdf"
            document.source_path.parent.mkdir(parents=True, exist_ok=True)
            document.source_path.write_bytes(f"%PDF {title}".encode())
            document.thumbnail_path.parent.mkdir(parents=True, exist_ok=True)
            document.thumbnail_path.write_bytes(b"thumbnail")
            document.checksum = file_md5(document.source_path)
            document.save()
        return document

    def post(self, path, data=None, expect=200):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f"{URL}{path}", data or {}, format="json")
        self.assertEqual(response.status_code, expect, response.data)
        return response.data

    def move(self, *, folders=(), documents=(), to=None, expect=200, **extra):
        return self.post(
            "move/",
            {
                "folders": [f.pk for f in folders],
                "documents": [d.pk for d in documents],
                "destination": to.pk if to else None,
                **extra,
            },
            expect,
        )

    def assertTreeSound(self):
        """Every folder's path, depth and key are what they would be afresh."""
        rows = {f.pk: f for f in Folder.all_objects.all()}
        for folder in rows.values():
            names, above, seen = [], folder, set()
            while above is not None:
                self.assertNotIn(above.pk, seen, "a circle")
                seen.add(above.pk)
                names.insert(0, above.pk)
                above = rows.get(above.parent_id)
            self.assertEqual(folder.path, "/" + "/".join(map(str, names)) + "/")
            self.assertEqual(folder.depth, len(names))
            self.assertEqual(folder.sibling_key is None, folder.deleted_at is not None)


class TestTree(FolderTestCase):
    def test_places_follow_a_move(self):
        self.assertEqual(
            self.old.path, f"/{self.root.pk}/{self.plans.pk}/{self.old.pk}/"
        )
        self.assertEqual(self.old.depth, 3)
        self.move(folders=[self.plans], to=self.archive)
        self.assertTreeSound()
        self.old.refresh_from_db()
        self.assertEqual(self.old.depth, 3)
        self.move(folders=[self.old])
        self.assertTreeSound()

    def test_one_name_per_place_even_without_the_checks(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Folder.objects.create(name="PLANS", parent=self.root, owner=self.user)
        # Another owner's, whom one doesn't know of.
        self.folder("Project", owner=self.other)

    def test_backfill(self):
        """Folders from before the migration, some with the same name."""
        Folder.all_objects.update(path="", depth=1, sibling_key=None)
        Folder.objects.bulk_create(
            [Folder(name="project", owner=self.user), Folder(name="x", owner=None)],
        )
        migration = importlib.import_module(
            "documents.migrations.1082_folder_backfill",
        )
        editor = mock.Mock(connection=connection)
        # Interrupted after one folder: it goes on with the others.
        migration.fill_places(apps, editor)
        Folder.all_objects.filter(pk=self.old.pk).update(path="", sibling_key=None)
        migration.fill_places(apps, editor)

        self.old.refresh_from_db()
        self.assertEqual(
            self.old.path, f"/{self.root.pk}/{self.plans.pk}/{self.old.pk}/"
        )
        self.assertEqual(self.old.depth, 3)
        without = Folder.objects.filter(sibling_key=None)
        self.assertEqual(without.count(), 1)
        duplicate = without.get()
        # It still works, and has a key once its name is its own.
        duplicate.save()
        self.assertIsNone(duplicate.sibling_key)
        duplicate.name = "Project 2"
        duplicate.save()
        self.assertTreeSound()

    def test_an_imported_backup_of_an_earlier_version(self):
        """Its folders have no path; the importer writes rows as they are."""
        before = dict(Folder.objects.values_list("pk", "path"))
        Folder.all_objects.update(path="", depth=1, sibling_key=None)
        rebuild_places()
        self.assertEqual(dict(Folder.objects.values_list("pk", "path")), before)
        self.assertTreeSound()

    def test_backfill_cuts_circles(self):
        Folder.all_objects.filter(pk=self.root.pk).update(parent=self.old)
        Folder.all_objects.update(path="", sibling_key=None)
        importlib.import_module(
            "documents.migrations.1082_folder_backfill",
        ).fill_places(apps, mock.Mock(connection=connection))
        self.assertTreeSound()

    def test_children(self):
        self.document("a", self.plans, size=100)
        self.document("b", self.old, size=23)
        self.document("hidden", self.old, owner=self.other, size=1000)
        rows = self.client.get(f"{URL}children/").data
        self.assertEqual([r["name"] for r in rows["results"]], ["Archive", "Project"])
        project = rows["results"][1]
        self.assertEqual(project["document_count"], 0)
        self.assertEqual(project["total_documents"], 2)
        self.assertEqual(project["total_folders"], 2)
        self.assertEqual(project["child_count"], 1)
        self.assertEqual(project["size"], 123)
        self.assertTrue(project["size_complete"])

        rows = self.client.get(f"{URL}children/?parent={self.root.pk}").data
        self.assertEqual(rows["results"][0]["total_documents"], 2)
        self.assertEqual(rows["results"][0]["document_count"], 1)

        page = self.client.get(f"{URL}children/?page_size=1").data
        self.assertEqual((page["count"], page["has_more"]), (2, True))

    def test_counts_follow_every_change(self):
        document = self.document("a", self.old, size=5)

        def totals():
            return {
                row["name"]: (row["total_documents"], row["size"])
                for row in self.client.get(f"{URL}children/").data["results"]
            }

        self.assertEqual(totals(), {"Project": (1, 5), "Archive": (0, 0)})
        self.move(documents=[document], to=self.archive)
        self.assertEqual(totals(), {"Project": (0, 0), "Archive": (1, 5)})
        document.refresh_from_db()
        document.delete()
        self.assertEqual(totals(), {"Project": (0, 0), "Archive": (0, 0)})

    def test_children_takes_the_same_queries_for_many_folders(self):
        def count():
            with CaptureQueriesContext(connection) as queries:
                self.client.get(f"{URL}children/")
            return len(queries)

        count()  # fills the caches of permissions and content types
        before = count()
        for n in range(30):
            self.document(f"d{n}", self.folder(f"f{n}"), size=1)
        self.assertEqual(count(), before)

    def test_missing_sizes_are_looked_up(self):
        document = self.document("a", self.root, file=True)
        missing = self.document("gone", self.root)
        with mock.patch("documents.tasks.fill_document_sizes.delay") as delay:
            row = self.client.get(f"{URL}{self.root.pk}/").data
            self.assertFalse(row["size_complete"])
            delay.assert_called_once()
            tasks.fill_document_sizes()
        document.refresh_from_db()
        missing.refresh_from_db()
        self.assertEqual(document.size, len(b"%PDF a"))
        self.assertEqual(missing.size, 0)
        self.assertEqual(folder_operations.fill_document_sizes(), 0)

    def test_browsing_works_without_the_queue(self):
        self.document("a", self.root, file=True)
        with mock.patch(
            "documents.tasks.fill_document_sizes.delay",
            side_effect=ConnectionError("redis"),
        ):
            self.assertEqual(self.client.get(f"{URL}children/").status_code, 200)

    def test_retrieve(self):
        data = self.client.get(f"{URL}{self.old.pk}/").data
        self.assertEqual(
            [step["name"] for step in data["path"]],
            ["Project", "plans", "old"],
        )
        secret = self.folder("Secret", owner=self.other)
        response = self.client.get(f"{URL}{secret.pk}/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data["code"], "folder_not_found")

    def test_search(self):
        self.folder("إدارة المشاريع", self.old)
        self.folder("Secret plans", owner=self.other)
        # Written without the hamza, as most people type it.
        found = self.client.get(f"{URL}search/", {"query": "ادارة"}).data["results"]
        self.assertEqual(len(found), 1)
        self.assertEqual(
            [step["name"] for step in found[0]["path"]],
            ["Project", "plans", "old", "إدارة المشاريع"],
        )
        found = self.client.get(f"{URL}search/", {"query": "plan"}).data["results"]
        self.assertEqual([f["name"] for f in found], ["plans"])
        params = {"query": "plan", "under": self.archive.pk}
        self.assertEqual(
            self.client.get(f"{URL}search/", params).data["results"],
            [],
        )

    def test_paths(self):
        secret = self.folder("Secret", owner=self.other)
        data = self.client.get(
            f"{URL}paths/",
            {"ids": f"{self.old.pk},{secret.pk},999999"},
        ).data
        self.assertEqual(list(data), [self.old.pk])

    def test_resolve_path(self):
        data = self.post("resolve_path/", {"path": "project > Plans > 2024 > Q1"})
        self.assertEqual(
            data["segments"],
            [
                {"name": "Project", "id": self.root.pk},
                {"name": "plans", "id": self.plans.pk},
                {"name": "2024", "id": None},
                {"name": "Q1", "id": None},
            ],
        )
        self.assertEqual(data["missing"], 2)
        # Only looked at.
        self.assertFalse(Folder.objects.filter(name="2024").exists())
        error = self.post("resolve_path/", {"path": "a > b?"}, expect=400)
        self.assertEqual(error["code"], "name_reserved_characters")


class TestMove(FolderTestCase):
    def test_documents_and_folders_at_once(self):
        a, b = self.document("a", self.root), self.document("b", self.old)
        result = self.move(
            folders=[self.plans, self.old],
            documents=[a, b],
            to=self.archive,
        )
        # "old" comes along with "plans" and is not taken out of it.
        self.old.refresh_from_db()
        self.assertEqual(self.old.parent, self.plans)
        self.assertEqual(result["moved"], 3)
        self.assertEqual(
            set(Document.objects.filter(folder=self.archive)),
            {a, b},
        )
        self.assertTreeSound()

    def test_not_into_itself(self):
        for target in (self.root, self.old):
            result = self.move(folders=[self.root], to=target)
            self.assertEqual(result["moved"], 0)
            self.assertEqual(result["failed"][0]["code"], "into_itself")
        self.assertTreeSound()

    def test_already_there(self):
        result = self.move(folders=[self.plans], to=self.root)
        self.assertEqual(result["skipped"][0]["code"], "already_there")
        self.assertIsNone(result["operation"])

    def test_depth(self):
        with mock.patch.object(Folder, "MAX_NESTING_DEPTH", 3):
            result = self.move(folders=[self.root], to=self.archive)
        self.assertEqual(result["failed"][0]["code"], "too_deep")

    def test_destination_must_be_said(self):
        data = self.post("move/", {"folders": [self.plans.pk]}, expect=400)
        self.assertIn("destination", data)

    def test_nothing_moves_before_the_user_has_decided(self):
        self.folder("PLANS", self.archive)
        a = self.document("a", self.root)
        free = self.document("free", self.root)
        self.document("A", self.archive)
        error = self.move(
            folders=[self.plans],
            documents=[a, free],
            to=self.archive,
            expect=409,
        )
        self.assertEqual(error["code"], "name_conflict")
        self.assertEqual({c["id"] for c in error["conflicts"]}, {self.plans.pk, a.pk})
        free.refresh_from_db()
        self.plans.refresh_from_db()
        self.assertEqual(free.folder, self.root)
        self.assertEqual(self.plans.parent, self.root)
        self.assertFalse(FolderOperation.objects.exists())

    def conflict(self, policy):
        self.mine = self.document("Scan", self.root)
        self.there = self.document("scan", self.archive)
        result = self.move(
            documents=[self.mine],
            to=self.archive,
            on_conflict=policy,
        )
        self.mine.refresh_from_db()
        return result

    def test_conflict_skip(self):
        result = self.conflict("skip")
        self.assertEqual(result["skipped_count"], 1)
        self.assertEqual(self.mine.folder, self.root)

    def test_conflict_rename(self):
        result = self.conflict("rename")
        self.assertEqual(result["renamed"], 1)
        self.assertEqual(self.mine.title, "Scan (2)")
        self.assertEqual(self.mine.folder, self.archive)
        # The file name and the search follow once it is stored.
        self.delay.assert_called_once_with(document_ids=[self.mine.pk])

    def test_conflict_keep_both(self):
        self.conflict("keep_both")
        self.assertEqual(self.mine.title, "Scan")
        self.assertEqual(Document.objects.filter(folder=self.archive).count(), 2)

    def test_conflict_overwrite_and_undo(self):
        result = self.conflict("overwrite")
        self.assertEqual(result["overwritten"], 1)
        # Not gone: in the trash.
        self.assertTrue(Document.deleted_objects.filter(pk=self.there.pk).exists())
        self.after_documents_deleted.assert_called_once_with([self.there.pk])

        self.post(f"operations/{result['operation']}/undo/")
        self.mine.refresh_from_db()
        self.assertEqual(self.mine.folder, self.root)
        self.assertEqual(Document.objects.get(pk=self.there.pk).folder, self.archive)

    def test_overwriting_needs_the_right_to_delete(self):
        theirs = self.document("Scan", self.archive, owner=self.other)
        assign_perm("view_document", self.user, theirs)
        mine = self.document("Scan", self.root)
        result = self.move(
            documents=[mine],
            to=self.archive,
            on_conflict="overwrite",
        )
        self.assertEqual(result["failed"][0]["code"], "permission_denied")
        self.assertTrue(Document.objects.filter(pk=theirs.pk).exists())

    def test_selected_documents_do_not_overwrite_each_other(self):
        a, b = self.document("Scan", self.root), self.document("Scan", self.plans)
        self.move(documents=[a, b], to=self.archive, on_conflict="overwrite")
        self.assertEqual(
            set(Document.objects.values_list("title", flat=True)),
            {"Scan", "Scan (2)"},
        )

    def test_merge_and_undo(self):
        target = self.folder("plans", self.archive)
        target_old = self.folder("OLD", target)
        there = self.document("there", target_old)
        here = self.document("here", self.old)
        top = self.document("top", self.plans)
        result = self.move(
            folders=[self.plans],
            to=self.archive,
            on_conflict="overwrite",
        )
        self.assertEqual(result["merged"], 2)
        self.assertEqual(
            set(Document.objects.filter(folder=target_old)),
            {there, here},
        )
        self.assertFalse(Folder.objects.filter(pk=self.plans.pk).exists())
        # An empty shell is nothing to show in the trash.
        self.assertEqual(self.client.get(f"{URL}trash/").data["count"], 0)

        self.post(f"operations/{result['operation']}/undo/")
        here.refresh_from_db()
        top.refresh_from_db()
        there.refresh_from_db()
        self.assertEqual(
            (here.folder, top.folder, there.folder),
            (self.old, self.plans, target_old),
        )
        self.assertTreeSound()

    def test_permissions(self):
        theirs = self.folder("Theirs", owner=self.other)
        shared = self.document("shared", theirs, owner=self.other)
        hidden = self.document("hidden", theirs, owner=self.other)
        assign_perm("view_document", self.user, shared)
        result = self.move(
            folders=[theirs],
            documents=[shared, hidden],
            to=self.archive,
        )
        self.assertEqual(result["moved"], 0)
        self.assertEqual(
            {(f["id"], f["code"], f["name"]) for f in result["failed"]},
            {
                (theirs.pk, "permission_denied", "Theirs"),
                (shared.pk, "permission_denied", "shared.pdf"),
                # Not even its name is told.
                (hidden.pk, "document_not_found", ""),
            },
        )
        secret = self.folder("Secret", owner=self.other)
        error = self.move(folders=[self.plans], to=secret, expect=404)
        self.assertEqual(error["code"], "destination_not_found")

    def test_all_or_nothing_when_it_fails(self):
        document = self.document("a", self.root)
        self.client.raise_request_exception = False
        with mock.patch.object(
            folder_operations,
            "record",
            side_effect=RuntimeError("db"),
        ):
            response = self.client.post(
                f"{URL}move/",
                {
                    "folders": [self.plans.pk],
                    "documents": [document.pk],
                    "destination": self.archive.pk,
                },
                format="json",
            )
        self.assertEqual(response.status_code, 500)
        document.refresh_from_db()
        self.plans.refresh_from_db()
        self.assertEqual(document.folder, self.root)
        self.assertEqual(self.plans.parent, self.root)
        self.assertTreeSound()

    def test_undo_leaves_later_changes_alone(self):
        a, b = self.document("a", self.root), self.document("b", self.root)
        result = self.move(documents=[a, b], to=self.archive)
        self.move(documents=[a], to=self.old)
        undone = self.post(f"operations/{result['operation']}/undo/")
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual((a.folder, b.folder), (self.old, self.root))
        self.assertEqual(undone["failed"][0]["code"], "changed_since")
        # Only once.
        error = self.post(f"operations/{result['operation']}/undo/", expect=409)
        self.assertEqual(error["code"], "not_undoable")

    def test_somebody_elses_operation(self):
        result = self.move(folders=[self.plans], to=self.archive)
        self.client.force_authenticate(self.other)
        self.post(f"operations/{result['operation']}/undo/", expect=404)
        self.assertEqual(self.client.get(f"{URL}operations/").data["count"], 0)
        with self.assertRaises(FolderError):
            folder_operations.undo(self.other, result["operation"])

    def test_log(self):
        document = self.document("a", self.plans)
        self.move(documents=[document], to=self.archive)
        entry = self.client.get(f"{URL}operations/?kind=move").data["results"][0]
        self.assertEqual(entry["username"], "alice")
        self.assertEqual(entry["destination"], "Archive")
        self.assertEqual(entry["source"], "a.pdf")
        self.assertTrue(entry["can_undo"])
        history = self.client.get(f"/api/documents/{document.pk}/history/")
        if history.status_code == status.HTTP_200_OK:
            self.assertIn("folder", history.data[0]["changes"])


class TestRename(FolderTestCase):
    def rename(self, folder, name):
        return self.client.patch(f"{URL}{folder.pk}/", {"name": name}, format="json")

    def test_rename_and_undo(self):
        self.assertEqual(self.rename(self.plans, " Plans  2 ").data["name"], "Plans 2")
        operation = FolderOperation.objects.get()
        self.assertEqual(
            (operation.kind, operation.source, operation.destination),
            ("rename", "Project > plans", "Project > Plans 2"),
        )
        self.post(f"operations/{operation.pk}/undo/")
        self.plans.refresh_from_db()
        self.assertEqual(self.plans.name, "plans")

    def test_only_the_case(self):
        self.assertEqual(self.rename(self.plans, "PLANS").data["name"], "PLANS")

    def test_refused(self):
        self.folder("new", self.root)
        for name in ("NEW", "a|b", "  ", "nul"):
            self.assertEqual(self.rename(self.plans, name).status_code, 400, name)
        theirs = self.folder("Theirs", owner=self.other)
        self.document("shared", theirs, owner=self.user)
        self.assertEqual(self.rename(theirs, "x").status_code, 403)


class TestTrash(FolderTestCase):
    def setUp(self):
        super().setUp()
        self.earlier = self.document("earlier", self.plans)
        self.earlier.delete()
        self.inside = self.document("inside", self.plans, file=True)
        self.deep = self.document("deep", self.old, file=True)

    def delete(self, folder):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(f"{URL}{folder.pk}/")
        self.assertEqual(response.status_code, 204, response.data)

    def test_restore(self):
        self.delete(self.plans)
        listed = self.client.get(f"{URL}trash/").data
        self.assertEqual(listed["count"], 1)
        entry = listed["results"][0]
        self.assertEqual(
            (entry["name"], entry["folders"], entry["documents"], entry["deleted_by"]),
            ("plans", 1, 2, "alice"),
        )
        self.assertFalse(Document.objects.exists())

        self.post("trash/", {"action": "restore", "folders": [self.plans.pk]})
        self.deep.refresh_from_db()
        self.assertEqual(self.deep.folder, self.old)
        self.assertEqual(Document.objects.count(), 2)
        # What was deleted before, by itself, stays deleted.
        self.assertTrue(Document.deleted_objects.filter(pk=self.earlier.pk).exists())
        self.delay.assert_called_once()
        self.assertTreeSound()

    def test_restore_when_the_place_is_taken(self):
        self.delete(self.plans)
        self.folder("Plans", self.root)
        data = self.post("trash/", {"action": "restore", "folders": [self.plans.pk]})
        self.assertTrue(data["results"][0]["renamed"])
        self.assertEqual(data["results"][0]["path"], "Project > plans (2)")

    def test_restore_when_the_place_is_gone(self):
        self.delete(self.plans)
        self.delete(self.root)
        # Two entries: each comes back by itself.
        self.assertEqual(self.client.get(f"{URL}trash/").data["count"], 2)
        data = self.post("trash/", {"action": "restore", "folders": [self.plans.pk]})
        self.assertTrue(data["results"][0]["moved_to_root"])
        self.assertTreeSound()
        self.post("trash/", {"action": "restore", "folders": [self.root.pk]})
        self.assertFalse(Folder.objects.filter(parent=self.root).exists())

    def test_restore_elsewhere(self):
        self.delete(self.plans)
        self.post(
            "trash/",
            {
                "action": "restore",
                "folders": [self.plans.pk],
                "destination": self.archive.pk,
            },
        )
        self.plans.refresh_from_db()
        self.assertEqual(self.plans.parent, self.archive)
        self.assertTreeSound()

    def test_undo_a_deletion(self):
        self.delete(self.plans)
        operation = FolderOperation.objects.get(kind="delete")
        self.assertEqual(operation.summary, {"folders": 2, "documents": 2})
        self.post(f"operations/{operation.pk}/undo/")
        self.assertEqual(Document.objects.count(), 2)

    def test_empty(self):
        path = self.deep.source_path
        self.delete(self.plans)
        data = self.post("trash/", {"action": "empty"})
        self.assertEqual(data["results"][0]["documents"], 2)
        self.assertFalse(path.exists())
        self.assertFalse(Folder.all_objects.filter(name="plans").exists())
        # Deleted by itself, so it is still in the trash by itself.
        self.earlier = Document.deleted_objects.get(pk=self.earlier.pk)
        self.assertIsNone(self.earlier.folder_id)

    def test_folders_deleted_earlier_survive_emptying(self):
        self.delete(self.old)
        self.delete(self.plans)
        self.post("trash/", {"action": "empty", "folders": [self.plans.pk]})
        self.old.refresh_from_db()
        self.post("trash/", {"action": "restore", "folders": [self.old.pk]})
        self.deep.refresh_from_db()
        self.assertIsNone(self.deep.deleted_at)
        self.assertTreeSound()

    def test_nothing_disappears_when_files_cannot_be_deleted(self):
        self.delete(self.plans)
        with mock.patch("documents.tasks.empty_trash"):
            error = self.post("trash/", {"action": "empty"}, expect=500)
        self.assertEqual(error["code"], "purge_failed")
        self.assertEqual(self.client.get(f"{URL}trash/").data["count"], 1)

    def test_somebody_elses_trash(self):
        self.delete(self.plans)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(f"{URL}trash/").data["count"], 0)
        for action in ("restore", "empty"):
            self.post(
                "trash/",
                {"action": action, "folders": [self.plans.pk]},
                expect=404,
            )
        self.assertEqual(self.post("trash/", {"action": "empty"})["results"], [])
        self.assertTrue(Document.deleted_objects.filter(pk=self.deep.pk).exists())

    @override_settings(EMPTY_TRASH_DELAY=30)
    def test_expiry(self):
        self.delete(self.plans)
        self.delete(self.archive)
        long_ago = timezone.now() - datetime.timedelta(days=31)
        Folder.all_objects.filter(name__in=["plans", "old"]).update(
            deleted_at=long_ago,
        )
        self.assertEqual(folder_operations.purge_expired(), 1)
        self.assertFalse(Document.global_objects.filter(title="deep").exists())
        self.assertTrue(Folder.all_objects.filter(pk=self.archive.pk).exists())

    def test_a_single_document_is_restored_outside(self):
        self.delete(self.plans)
        Document.deleted_objects.get(pk=self.deep.pk).restore(strict=False)
        self.assertIsNone(Document.objects.get(pk=self.deep.pk).folder_id)


class TestCopy(FolderTestCase):
    def copy(self, *, folders=(), documents=(), to=None, expect=202):
        with mock.patch("documents.tasks.copy_folders.delay", tasks.copy_folders):
            data = self.post(
                "copy/",
                {
                    "folders": [f.pk for f in folders],
                    "documents": [d.pk for d in documents],
                    "destination": to.pk if to else None,
                },
                expect,
            )
        if expect != 202:
            return data
        return self.client.get(f"{URL}operations/{data['id']}/").data

    def test_copy_a_tree(self):
        tag = Tag.objects.create(name="t")
        field = CustomField.objects.create(name="f", data_type="string")
        original = self.document("deep", self.old, file=True, archive_serial_number=7)
        original.tags.add(tag)
        CustomFieldInstance.objects.create(
            document=original,
            field=field,
            value_text="v",
        )
        self.document("hidden", self.old, owner=self.other, file=True)

        operation = self.copy(folders=[self.root])
        self.assertEqual(operation["status"], "done")
        self.assertEqual(
            (operation["summary"]["done"], operation["summary"]["failed"]),
            (1, []),
        )
        top = Folder.objects.get(name="Project (2)")
        copy = Document.objects.get(folder__path__startswith=top.path)
        self.assertEqual(copy.title, "deep")
        self.assertEqual(copy.copy_number, 1)
        self.assertIsNone(copy.archive_serial_number)
        self.assertEqual(list(copy.tags.all()), [tag])
        self.assertEqual(copy.custom_fields.get().value_text, "v")
        # A file of its own, so that deleting one leaves the other.
        self.assertNotEqual(copy.source_path, original.source_path)
        self.assertEqual(
            copy.source_path.read_bytes(),
            original.source_path.read_bytes(),
        )
        self.assertTrue(copy.thumbnail_path.is_file())
        self.assertTreeSound()

    def test_copies_are_numbered(self):
        original = self.document("a", self.root, file=True)
        for _ in range(2):
            self.copy(documents=[original], to=self.archive)
        self.assertEqual(
            set(Document.objects.values_list("copy_number", flat=True)),
            {0, 1, 2},
        )

    def test_a_damaged_copy_is_not_kept(self):
        original = self.document("a", self.root, file=True)
        original.source_path.write_bytes(b"something else")
        files = set(original.source_path.parent.iterdir())
        operation = self.copy(documents=[original], to=self.archive)
        self.assertEqual(operation["summary"]["failed"][0]["code"], "copy_failed")
        self.assertEqual(Document.objects.count(), 1)
        self.assertEqual(set(original.source_path.parent.iterdir()), files)

    def test_refused(self):
        error = self.copy(folders=[self.root], to=self.old, expect=400)
        self.assertEqual(error["code"], "into_itself")
        secret = self.folder("Secret", owner=self.other)
        self.copy(folders=[secret], expect=404)

    def test_the_same_file_twice_is_still_refused(self):
        self.document("a", checksum="1" * 32)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.document("b", checksum="1" * 32)


class TestDocumentFilters(FolderTestCase):
    def test_type_and_size(self):
        small = self.document("small", self.root, size=1)
        big = self.document("big", self.root, size=100)
        Document.objects.filter(pk=big.pk).update(mime_type="image/png")
        url = f"/api/documents/?folder__id={self.root.pk}&fields=id,size"
        ids = [
            d["id"] for d in self.client.get(f"{url}&ordering=-size").data["results"]
        ]
        self.assertEqual(ids, [big.pk, small.pk])
        for types, expected in {
            "pdf": [small.pk],
            "image": [big.pk],
            "pdf,image": [big.pk, small.pk],
            "other": [],
        }.items():
            data = self.client.get(f"{url}&ordering=-size&file_type={types}").data
            self.assertEqual([d["id"] for d in data["results"]], expected, types)
        self.assertEqual(self.client.get(f"{url}&file_type=x").status_code, 400)
