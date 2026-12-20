import uuid
from unittest import mock

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.test import override_settings
from rest_framework.test import APIClient

from documents import filing
from documents.folders import folder_at_path
from documents.management.commands import setup_document_structure as structure
from documents.models import Document
from documents.models import DocumentType
from documents.models import Folder
from documents.models import MatchingModel
from documents.models import Tag
from documents.signals.handlers import set_correspondent
from documents.signals.handlers import set_document_type
from documents.signals.handlers import set_storage_path
from documents.signals.handlers import set_tags
from documents.tests.utils import DirectoriesMixin
from documents.tests.utils import DocumentConsumeDelayMixin

# Finds a word for nearly every rule, but only deep inside.
BOOK = "رواية طويلة عن رحلة في الصحراء. " * 200 + "عقد فاتورة تقرير موظف قانون بنك"


class TestFiling(TestCase):
    def setUp(self):
        call_command("setup_document_structure", stdout=mock.Mock())
        self.count = 0

    def classify(self, path: str, content="نص لا يدل على شيء"):
        *folders, name = path.split("/")
        self.count += 1
        document = Document.objects.create(
            title=name,
            original_filename=name,
            content=content,
            checksum=str(self.count),
            folder=folder_at_path(None, folders, None),
        )
        for handler in (
            set_correspondent,
            set_document_type,
            set_tags,
            set_storage_path,
        ):
            handler(None, document)
        document.refresh_from_db()
        return document

    def assert_type(self, path: str, expected: str | None, **kwargs):
        document = self.classify(path, **kwargs)
        name = document.document_type.name if document.document_type else None
        assert (name or "").startswith(expected or ""), (path, name)
        assert bool(name) == bool(expected), (path, name)
        return document

    def test_folder_names_decide(self):
        self.assert_type("العقود/مستند 1.pdf", "Contract")
        self.assert_type("فواتير 2025/001.pdf", "Invoice")
        self.assert_type("مشروع/التقارير/مرفق.pdf", "Report")
        self.assert_type("المراسلات/كتاب 12.pdf", "Letter")
        self.assert_type("Contracts/scan.pdf", "Contract")

    def test_nearest_place_wins(self):
        # The file name over the folder, the folder over the one above.
        self.assert_type("العقود/تقرير المتابعة.pdf", "Report")
        self.assert_type("العقود/الفواتير/5.pdf", "Invoice")
        # What the name starts with.
        self.assert_type("تقارير مالية/1.pdf", "Report")

    def test_place_over_text(self):
        self.assert_type("العقود/1.pdf", "Contract", content="تقرير سنوي عن فاتورة")

    def test_words_inside_words_do_not_count(self):
        self.assert_type("ملف معقد/1.pdf", None)
        self.assert_type("a/1.pdf", None, content="الكشف عن النظام المعقد في الحياة الاجتماعية")

    def test_a_book_is_not_everything(self):
        document = self.assert_type("كتب/خطة.pdf", None, content=BOOK)
        assert document.correspondent is None or document.correspondent.name.startswith(
            "Bank",
        )

    def test_text_decides_by_its_beginning(self):
        self.assert_type("x/1.pdf", "Letter", content="خطاب رسمي بخصوص العقد والفاتورة")

    def test_storage_path_follows_the_type(self):
        document = self.assert_type("العقود/1.pdf", "Contract", content="فاتورة موظف")
        assert document.storage_path.name.startswith("Contracts")

    def test_correspondent_and_own_types(self):
        own = DocumentType.objects.create(
            name="محاضر الاجتماعات",
            matching_algorithm=MatchingModel.MATCH_NONE,
        )
        document = self.classify("وزارة التجارة/محاضر اجتماعات/1.pdf")
        assert document.correspondent.name.startswith("Ministry of Commerce")
        assert document.document_type == own

    def test_tags(self):
        Tag.objects.create(name="مشروع المترو")
        tags = self.classify("مشروع المترو/المالية/تقارير 2025/1.pdf").tags
        names = set(tags.values_list("name", flat=True))
        assert {"مشروع المترو", "Finance / المالية", "2025"} <= names
        # "Public" and "Approved" are statements: only as a folder's whole name.
        names = self.classify("تقرير عام معتمد/1.pdf").tags.values_list("name", flat=True)
        assert not set(names)

    def test_does_not_replace_a_choice(self):
        chosen = DocumentType.objects.get(name__startswith="Letter")
        document = self.classify("x/1.pdf")
        document.document_type = chosen
        document.folder = folder_at_path(None, ["العقود"], None)
        document.save()
        set_document_type(None, document)
        assert document.document_type == chosen

    @override_settings(FILE_BY_PLACE=False)
    def test_can_be_switched_off(self):
        self.assert_type("العقود/1.pdf", None)

    def test_only_untouched_rules_are_updated(self):
        contract = DocumentType.objects.filter(name="Contract / عقد")
        letter = DocumentType.objects.filter(name="Letter / خطاب")
        contract.update(match=structure.FORMER_RULES["Contract / عقد"])
        letter.update(match="my own rule")
        call_command("setup_document_structure", stdout=mock.Mock())
        assert "عقود" in contract.get().match
        assert letter.get().match == "my own rule"


def test_rules_fit_their_column():
    for entry in (
        *structure.DOCUMENT_TYPES,
        *structure.CORRESPONDENTS,
        *structure.STORAGE_PATHS,
    ):
        assert len(entry["match"]) <= MatchingModel._meta.get_field("match").max_length


class TestFolderUpload(DirectoriesMixin, DocumentConsumeDelayMixin, TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.consume_file_mock.return_value.id = "task"
        self.user = User.objects.create_superuser("uploader")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def upload(self, **data):
        return self.client.post(
            "/api/documents/post_document/",
            {"document": SimpleUploadedFile("a.txt", b"hello"), **data},
        )

    def test_structure_and_batch(self):
        batch_id = str(uuid.uuid4())
        batch = {"batch_id": batch_id, "batch_name": "Project", "batch_total": 2}
        for path in ("Project/plans", "Project"):
            assert self.upload(folder_path=path, **batch).status_code == 200
        plans = Folder.objects.get(name="plans")
        assert plans.parent.name == "Project"
        assert plans.parent.owner == self.user
        assert Folder.objects.count() == 2

        first, second = self.get_all_consume_delay_call_args()
        assert first[1].folder_id == plans.pk
        assert second[1].folder_id == plans.parent_id
        assert first[0].batch == second[0].batch
        assert first[0].batch.id == batch_id
        assert first[0].batch.owner_id == self.user.pk
        state = self.client.get(f"/api/tasks/batch/?task_id={batch_id}").data
        assert state["total"] == 2

    def test_inside_the_open_folder(self):
        target = Folder.objects.create(name="Target", owner=self.user)
        self.upload(folder=target.pk, folder_path="New")
        assert Folder.objects.get(name="New").parent == target

    def test_refuses_to_leave_the_folder(self):
        for path in ("../x", "/etc", "a/../../b"):
            assert self.upload(folder_path=path).status_code == 400
        assert self.upload(batch_id=str(uuid.uuid4())).status_code == 400
        assert not Folder.objects.exists()

    def test_not_in_the_batch_of_someone_else(self):
        batch = {
            "batch_id": str(uuid.uuid4()),
            "batch_name": "x",
            "batch_total": 1,
        }
        self.upload(**batch)
        self.client.force_authenticate(User.objects.create_superuser("other"))
        assert self.upload(**batch).status_code == 200
        _, second = self.get_all_consume_delay_call_args()
        assert second[0].batch is None


@pytest.mark.parametrize(
    ("name", "words"),
    [("الموارد البشرية", ["موارد", "بشريه"]), ("HR_Files 2024", ["hr", "files", "2024"])],
)
def test_words(name, words):
    assert filing._words(name) == words


