import logging
from pathlib import Path
from unittest import mock

import pytest
from billiard.einfo import ExceptionInfo
from billiard.exceptions import WorkerLostError
from celery import states
from django.core.cache import cache
from django.test import TestCase

from documents import tasks
from documents.batches import Batch
from documents.consumer import ConsumerStatusShortMessage
from documents.data_models import ConsumableDocument
from documents.data_models import DocumentMetadataOverrides
from documents.data_models import DocumentSource
from documents.file_handling import generate_filename
from documents.models import Document
from documents.models import PaperlessTask
from documents.models import StoragePath
from documents.parsers import is_mime_type_supported
from documents.plugins.base import StopConsumeTaskError
from documents.plugins.helpers import ProgressStatusOptions
from documents.tests.utils import DirectoriesMixin
from documents.tests.utils import DummyProgressManager
from documents.utils import fit_filename
from paperless.log_filters import RoutineOcrMessages
from paperless.worker_sizing import auto_task_workers
from paperless.worker_sizing import auto_threads_per_worker
from paperless.worker_sizing import peak_memory_gb
from paperless_tesseract import ocr_progress


class RecordingManager(DummyProgressManager):
    sent: list[dict] = []

    def send_progress(self, *args, **kwargs):
        super().send_progress(*args, **kwargs)
        RecordingManager.sent.append(
            {**self.defaults, **self.payloads[-1]["data"]},
        )


@mock.patch("documents.tasks.ProgressManager", RecordingManager)
class TestConsumeTaskReporting(DirectoriesMixin, TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        RecordingManager.sent = []
        unpacked = self.dirs.scratch_dir / "paperless-zip-x" / "00000"
        unpacked.mkdir(parents=True)
        self.file = unpacked / "a.txt"
        self.file.write_text("hello")
        self.input_doc = ConsumableDocument(
            source=DocumentSource.WebUI,
            original_file=self.file,
            batch=Batch(id="zip-task", filename="x.zip", total=1, owner_id=7),
        )
        self.overrides = DocumentMetadataOverrides(filename="تقرير.txt", owner_id=7)

    def run_task(self, outcome):
        plugin = mock.Mock(able_to_run=True, NAME="fake")
        plugin.return_value = plugin
        plugin.run.side_effect = outcome
        with mock.patch("documents.tasks.ConsumerPreflightPlugin", plugin):
            return tasks.consume_file(self.input_doc, self.overrides)

    def test_finished_file_moves_its_archive_on(self):
        def consumed():
            self.file.unlink()
            raise StopConsumeTaskError("done")

        self.run_task(consumed)
        last = RecordingManager.sent[-1]
        assert last["task_id"] == "zip-task"
        assert last["status"] == "SUCCESS"
        assert last["batch"]["done"] == 1
        assert last["batch"]["failures"] == []
        # Nothing is left of the unpacked archive.
        assert not self.file.parent.parent.exists()

    def test_failed_file_is_counted_shown_to_its_owner_and_kept(self):
        with pytest.raises(ValueError, match="broken"):
            self.run_task(ValueError("broken"))
        own, archive = RecordingManager.sent[-2:]
        assert own["status"] == "FAILED"
        assert own["owner_id"] == 7
        assert own["batch_id"] == "zip-task"
        assert archive["batch"]["failed"] == 1
        assert archive["batch"]["failures"] == [
            {"filename": "تقرير.txt", "message": "broken"},
        ]
        assert self.file.exists()

    def test_reason_is_a_key_the_web_ui_translates(self):
        status_mgr = RecordingManager("a.txt", "t")
        status_mgr.send_progress(
            ProgressStatusOptions.FAILED,
            ConsumerStatusShortMessage.DOCUMENT_ALREADY_EXISTS,
            100,
            100,
        )
        assert status_mgr.failure == "document_already_exists"

    def test_directory_of_an_uploaded_file_is_removed(self):
        directory = self.dirs.scratch_dir / "tmp1234"
        directory.mkdir()
        self.file = directory / "a.txt"
        self.file.write_text("hello")
        self.input_doc = ConsumableDocument(
            source=DocumentSource.WebUI,
            original_file=self.file,
        )
        with pytest.raises(ValueError, match="broken"):
            self.run_task(ValueError("broken"))
        assert self.file.exists()

        def consumed():
            self.file.unlink()
            raise StopConsumeTaskError("done")

        self.run_task(consumed)
        assert not directory.exists()
        assert self.dirs.scratch_dir.exists()

    def make_request(self):
        request = object.__new__(tasks.ConsumeRequest)
        request.id = "killed"
        request._args = (self.input_doc, self.overrides)
        PaperlessTask.objects.create(task_id="killed", status=states.STARTED)
        return request

    @staticmethod
    def exception_info(exception):
        """As the worker pool hands it over, with the exception wrapped."""
        try:
            raise exception
        except Exception:
            return ExceptionInfo()

    def assert_reported(self, message):
        task = PaperlessTask.objects.get(task_id="killed")
        assert task.status == states.FAILURE
        assert task.date_done is not None
        own, archive = RecordingManager.sent
        assert own["task_id"] == "killed"
        assert own["status"] == "FAILED"
        assert own["message"] == message
        assert own["filename"] == "تقرير.txt"
        assert own["owner_id"] == 7
        assert archive["batch"]["failed"] == 1

    def test_time_limit_is_reported(self):
        request = self.make_request()
        with mock.patch("documents.tasks.Request.on_timeout"):
            request.on_timeout(soft=False, timeout=60)
        self.assert_reported("processing_timeout")

    def test_killed_process_is_reported(self):
        request = self.make_request()
        with mock.patch("documents.tasks.Request.on_failure"):
            request.on_failure(self.exception_info(ValueError()))
            assert not RecordingManager.sent
            request.on_failure(self.exception_info(WorkerLostError("SIGKILL")))
        self.assert_reported("processing_killed")

    def test_task_uses_the_reporting_request(self):
        assert tasks.consume_file.Request is tasks.ConsumeRequest


class TestLongNames(TestCase):
    def test_fit_filename(self):
        assert fit_filename("قصير.pdf") == "قصير.pdf"
        fitted = fit_filename("م" * 200 + ".pdf")
        assert fitted.endswith("م.pdf")
        assert len(fitted.encode()) <= 240
        assert len(fit_filename("a." + "م" * 200).encode()) <= 255

    def test_stored_under_a_long_arabic_title(self):
        path = StoragePath.objects.create(name="p", path="{{ title }}/{{ title }}")
        document = Document.objects.create(
            title="م" * 128,
            mime_type="application/pdf",
            storage_path=path,
        )
        generated = generate_filename(document, counter=1)
        assert all(len(part.encode()) <= 255 for part in generated.parts)
        assert generated.name.endswith("_01.pdf")


class TestScratchDirectory(DirectoriesMixin, TestCase):
    def test_file_type_checks_leave_nothing_behind(self):
        before = set(self.dirs.scratch_dir.iterdir())
        assert is_mime_type_supported("application/pdf")
        assert set(self.dirs.scratch_dir.iterdir()) == before


class TestOcrProgress:
    def test_pages_are_reported(self):
        sent = []
        with ocr_progress.report_to(lambda *args: sent.append(args)):
            with ocr_progress.ConsumerProgressBar(total=4, desc="OCR") as bar:
                for _ in range(8):
                    bar.update(0.5)
        # The steps in between are too close together to be sent.
        assert sent == [
            (2, 100, {"stage": "ocr", "current": 0, "total": 4}),
            (90, 100, {"stage": "ocr", "current": 4, "total": 4}),
        ]

    def test_silent_without_a_listener(self):
        with ocr_progress.ConsumerProgressBar(total=None, desc="other") as bar:
            bar.update(completed=3)


class TestWorkerSizing:
    @pytest.mark.parametrize(
        ("cores", "memory", "workers", "threads"),
        [
            (64, 128, 8, 12),
            (50, 128, 8, 12),
            # The server whose workers the kernel killed with 4 x 30 threads.
            (64, 61.25, 4, 11),
            (24, 71, 4, 12),
            (32, 32, 4, 4),
            (24, 16, 2, 4),
            (8, 8, 1, 4),
            (1, 1, 1, 1),
            (16, None, 4, 8),
        ],
    )
    def test_auto(self, cores, memory, workers, threads):
        assert auto_task_workers(cores, memory) == workers
        assert auto_threads_per_worker(cores, workers, memory) == threads

    @pytest.mark.parametrize("cores", [2, 4, 8, 16, 24, 32, 64, 128])
    @pytest.mark.parametrize("memory", [8, 12, 16, 32, 61.25, 64, 128, 256])
    def test_ocr_stays_within_half_the_memory(self, cores, memory):
        workers = auto_task_workers(cores, memory)
        threads = auto_threads_per_worker(cores, workers, memory)
        assert 1 <= threads <= cores
        assert peak_memory_gb(workers, threads) <= memory / 2

    def test_workers_set_by_hand_get_threads_that_fit(self):
        # Upstream gave 64 / 2 = 32 threads each: about 52 GB at most.
        threads = auto_threads_per_worker(64, 2, 61.25)
        assert threads == 26
        assert peak_memory_gb(2, threads) <= 61.25 / 2


class TestLogFilter:
    @pytest.mark.parametrize(
        ("name", "message", "kept"),
        [
            ("ocrmypdf._exec.tesseract", "[tesseract] Error during processing.", False),
            ("ocrmypdf._pipeline", "page is facing ⇧, confidence 9 - no change", False),
            ("ocrmypdf._pipeline", "page is facing ⇨, confidence 20 - will rotate", True),
            ("ocrmypdf._exec.tesseract", "[tesseract] took too long to OCR - skipping", True),
            ("paperless.consumer", "Error during processing.", True),
        ],
    )
    def test_filter(self, name, message, kept):
        record = logging.LogRecord(name, logging.INFO, "", 0, message, None, None)
        assert RoutineOcrMessages().filter(record) is kept


def test_documents_queued_by_an_older_version():
    doc = ConsumableDocument.__new__(ConsumableDocument)
    doc.__dict__.update(original_file=Path("x"), source=DocumentSource.WebUI)
    assert doc.batch is None
