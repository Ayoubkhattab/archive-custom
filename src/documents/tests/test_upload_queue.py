import datetime
import subprocess
import threading
import uuid
from pathlib import Path
from unittest import mock

import httpx
import pikepdf
from celery import states
from celery.exceptions import Ignore
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import OperationalError
from django.test import TestCase
from django.test import override_settings
from django.utils import timezone
from PIL import Image
from PIL import ImageFilter
from rest_framework.test import APIClient

from documents import batches
from documents import routing
from documents import tasks
from documents import upload_queue
from documents.consumer import ConsumerError
from documents.consumer import can_store_unread
from documents.data_models import ConsumableDocument
from documents.data_models import DocumentMetadataOverrides
from documents.data_models import DocumentSource
from documents.generic_parser import GenericDocumentParser
from documents.models import Document
from documents.models import PaperlessTask
from documents.parser_choice import choose_parser
from documents.parsers import ParseError
from documents.signals.handlers import before_task_publish_handler
from documents.signals.handlers import task_postrun_handler
from documents.signals.handlers import task_prerun_handler
from documents.tests.utils import DirectoriesMixin
from documents.tests.utils import DummyProgressManager
from paperless_text.parsers import TextDocumentParser
from paperless_text.parsers import decode_text
from paperless_tika.parsers import TikaTextParser

SAMPLES = Path(__file__).parent / "samples"


def fail_as(function):
    """As a method of a plugin, which a mock would not be."""

    def run(self):
        return function(self)

    return run


URL = "/api/upload_queue/"


class QueueTestCase(DirectoriesMixin, TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.user = User.objects.create_user("alice")
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        for target in ("documents.upload_queue.ProgressManager",):
            patcher = mock.patch(target, DummyProgressManager)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch("documents.tasks.ProgressManager", DummyProgressManager)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch("documents.tasks.consume_file.apply_async")
        self.published = patcher.start()
        self.addCleanup(patcher.stop)

    def queue(self, name="a.txt", *, batch=None, owner=None, queue="celery", **changes):
        """A file as it is after an upload, with the row its message created."""
        directory = self.dirs.scratch_dir / uuid.uuid4().hex
        directory.mkdir()
        path = directory / name
        path.write_text("hello")
        input_doc = ConsumableDocument(
            source=DocumentSource.WebUI,
            original_file=path,
            batch=batch,
        )
        overrides = DocumentMetadataOverrides(
            filename=name,
            owner_id=(owner or self.user).pk,
            created=datetime.datetime(2024, 5, 6),  # noqa: DTZ001
            custom_fields={3: "x"},
        )
        task_id = str(uuid.uuid4())
        before_task_publish_handler(
            headers={"id": task_id, "task": routing.CONSUME_TASK},
            body=((input_doc, overrides), {}, {}),
            routing_key=queue,
        )
        task = PaperlessTask.objects.get(task_id=task_id)
        for field, value in changes.items():
            setattr(task, field, value)
        task.save()
        return task

    def post(self, action, **data):
        response = self.client.post(f"{URL}{action}/", data, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data["count"]

    def file_of(self, task) -> Path:
        return Path(task.arguments["file"])


class TestQueueManagement(QueueTestCase):
    def test_row_describes_the_file(self):
        task = self.queue("تقرير.txt")
        self.assertEqual(task.file_size, 5)
        self.assertEqual(task.queue, "celery")
        input_doc, overrides = upload_queue.load_arguments(task.arguments)
        self.assertEqual(input_doc.original_file, self.file_of(task))
        self.assertEqual(input_doc.source, DocumentSource.WebUI)
        self.assertEqual(overrides.created, datetime.datetime(2024, 5, 6))  # noqa: DTZ001
        self.assertEqual(overrides.custom_fields, {3: "x"})

    def test_cancel_waiting(self):
        task = self.queue()
        self.assertEqual(self.post("cancel", task_ids=[task.task_id]), 1)
        task.refresh_from_db()
        self.assertEqual(task.status, states.REVOKED)
        self.assertFalse(self.file_of(task).parent.exists())
        # Its message still arrives at a worker, which drops it.
        task_prerun_handler(task_id=task.task_id)
        self.assertFalse(upload_queue.claim(task.task_id))
        task_postrun_handler(task_id=task.task_id, state=states.IGNORED, retval=None)
        task.refresh_from_db()
        self.assertEqual(task.status, states.REVOKED)

    def test_cancel_keeps_files_of_the_consumption_folder(self):
        task = self.queue()
        own = self.dirs.consumption_dir / "mine.txt"
        own.write_text("x")
        task.arguments["file"] = str(own)
        task.save()
        self.post("cancel", task_ids=[task.task_id])
        self.assertTrue(own.exists())

    def test_cancel_while_processing(self):
        task = self.queue()
        self.assertTrue(upload_queue.claim(task.task_id))
        self.post("cancel", task_ids=[task.task_id])
        task.refresh_from_db()
        self.assertEqual(task.status, states.STARTED)
        self.assertTrue(self.client.get(URL).data["results"][0]["cancelling"])
        with self.assertRaises(upload_queue.ConsumeCancelledError):
            upload_queue.raise_if_cancelled(task.task_id)

        PaperlessTask.objects.filter(pk=task.pk).update(claimed=False)
        input_doc, overrides = upload_queue.load_arguments(task.arguments)
        tasks.consume_file.push_request(id=task.task_id)
        self.addCleanup(tasks.consume_file.pop_request)
        with self.assertRaises(Ignore):
            tasks.consume_file.run(input_doc, overrides)
        task.refresh_from_db()
        self.assertEqual(task.status, states.REVOKED)
        self.assertFalse(self.file_of(task).exists())
        self.assertFalse(Document.objects.exists())

    def test_cancelling_ends_the_programs_it_waits_for(self):
        with upload_queue.stop_when_cancelled("t", interval=0.05):
            program = subprocess.Popen(["sleep", "60"])
            self.addCleanup(program.kill)
            with self.assertRaises(subprocess.TimeoutExpired):
                program.wait(0.3)
            cache.set(upload_queue._cancel_key("t"), 1)
            self.assertEqual(program.wait(10), -9)
        self.assertNotIn("cancel-watch", [t.name for t in threading.enumerate()])

    def test_cancel_an_archive(self):
        batch = batches.Batch("zip", "x.zip", total=3, owner_id=self.user.pk)
        batches.start(batch)
        files = [self.queue(f"{i}.txt", batch=batch) for i in range(3)]
        other = self.queue("other.txt")
        files[0].status = states.SUCCESS
        files[0].save()
        batches.record(batch, files[0].task_id, failed=False)
        self.assertEqual(self.post("cancel", batch_id="zip"), 2)
        state = batches.progress("zip", 3)
        self.assertTrue(state.finished)
        self.assertEqual(state.failed, 2)
        self.assertEqual(state.failures[0]["message"], "cancelled")
        other.refresh_from_db()
        self.assertEqual(other.status, states.PENDING)

    def test_claimed_once(self):
        task = self.queue()
        self.assertTrue(upload_queue.claim(task.task_id))
        self.assertFalse(upload_queue.claim(task.task_id))
        # Tasks without a row, such as those of older versions, run as ever.
        self.assertTrue(upload_queue.claim("unknown"))
        self.assertTrue(upload_queue.claim(None))

    def test_move_to_front(self):
        task = self.queue()
        running = self.queue(status=states.STARTED, claimed=True)
        count = self.post("move_to_front", task_ids=[task.task_id, running.task_id])
        self.assertEqual(count, 1)
        self.published.assert_called_once()
        self.assertEqual(self.published.call_args.kwargs["queue"], "urgent")
        self.assertEqual(self.published.call_args.kwargs["task_id"], task.task_id)
        # Already there.
        self.assertEqual(self.post("move_to_front", task_ids=[task.task_id]), 0)

    def test_retry(self):
        failed = self.queue(
            status=states.FAILURE,
            claimed=True,
            result="Traceback\ndocuments.consumer.ConsumerError: a.txt: Error "
            "occurred while consuming document a.txt: no service",
        )
        gone = self.queue("gone.txt", status=states.FAILURE, claimed=True)
        self.file_of(gone).unlink()
        rows = {r["filename"]: r for r in self.client.get(URL).data["results"]}
        self.assertEqual(rows["a.txt"]["message"], "no service")
        self.assertTrue(rows["a.txt"]["can_retry"])
        self.assertFalse(rows["gone.txt"]["can_retry"])

        self.assertEqual(self.post("retry", state="failed"), 1)
        failed.refresh_from_db()
        self.assertEqual(failed.status, states.PENDING)
        self.assertIsNone(failed.result)
        self.assertEqual(self.published.call_args.kwargs["task_id"], failed.task_id)
        self.assertEqual(self.published.call_args.kwargs["queue"], "fast")
        # Publishing it again must not complain about the existing row.
        before_task_publish_handler(
            headers={"id": failed.task_id, "task": routing.CONSUME_TASK},
            body=(self.published.call_args.args[0], {}, {}),
        )
        self.assertTrue(upload_queue.claim(failed.task_id))

    def test_clear(self):
        failed = self.queue(status=states.FAILURE)
        waiting = self.queue()
        self.assertEqual(
            self.post("clear", task_ids=[failed.task_id, waiting.task_id]),
            1,
        )
        self.assertFalse(self.file_of(failed).exists())
        self.assertTrue(self.file_of(waiting).exists())
        self.assertEqual(self.client.get(URL).data["count"], 1)

    def test_only_the_users_own(self):
        bob = User.objects.create_user("bob")
        theirs = self.queue("secret.txt", owner=bob)
        self.assertEqual(self.client.get(URL).data["count"], 0)
        for action in ("cancel", "retry", "move_to_front", "clear"):
            self.assertEqual(self.post(action, task_ids=[theirs.task_id]), 0)
        self.assertEqual(self.client.post(f"{URL}cancel/", {}).status_code, 400)
        self.assertIn(APIClient().get(URL).status_code, (401, 403))
        self.client.force_authenticate(User.objects.create_superuser("root"))
        self.assertEqual(self.client.get(URL).data["count"], 1)

    def test_list(self):
        self.queue("done.pdf", status=states.SUCCESS, result="New document id 7 created")
        self.queue(
            "damaged.docx",
            status=states.SUCCESS,
            result="Success. New document id 8 created. Stored without text: bad file",
        )
        self.queue("waits.pdf")
        self.queue("small.txt", queue="fast")
        self.queue("runs.pdf", status=states.STARTED)
        self.queue("first.pdf", queue="urgent")
        data = self.client.get(URL).data
        names = [row["filename"] for row in data["results"]]
        self.assertEqual(
            names[:4],
            ["runs.pdf", "first.pdf", "small.txt", "waits.pdf"],
        )
        self.assertEqual(data["summary"]["waiting"], 3)
        self.assertEqual(data["summary"]["done"], 2)
        self.assertEqual(data["summary"]["unread"], 1)
        (row,) = self.client.get(f"{URL}?state=unread").data["results"]
        self.assertEqual(row["message"], "bad file")
        self.assertEqual(row["related_document"], "8")
        self.assertEqual(self.client.get(f"{URL}?search=SMALL").data["count"], 1)


@override_settings(CONSUMER_AUTO_RETRIES=3, CONSUMER_AUTO_RETRY_DELAY=15)
class TestTryingAgain(QueueTestCase):
    """Faults of the server are no reason to give a file up."""

    def run_with(self, error, *, attempts=0, batch=None, gone=False):
        self.task = self.queue("a.txt")
        input_doc, overrides = upload_queue.load_arguments(self.task.arguments)
        input_doc.batch = batch
        overrides.attempts = attempts
        self.published.reset_mock()

        def fail(plugin):
            if gone:
                input_doc.original_file.unlink()
            plugin._fail("broken", exception=error)

        managers = []

        def manager(*args):
            managers.append(DummyProgressManager(*args))
            return managers[-1]

        tasks.consume_file.push_request(id=self.task.task_id)
        try:
            with (
                mock.patch("documents.tasks.ConsumerPlugin.run", fail_as(fail)),
                mock.patch("documents.tasks.ProgressManager", manager),
            ):
                tasks.consume_file.run(input_doc, overrides)
        finally:
            tasks.consume_file.pop_request()
            self.sent = [p["data"] for m in managers for p in m.payloads]
            self.task.refresh_from_db()

    def test_passing_faults(self):
        lost = OperationalError("server closed the connection")
        wrapped = ParseError("Could not parse")
        wrapped.__cause__ = httpx.ConnectError("tika")
        busy = httpx.HTTPStatusError(
            "busy",
            request=httpx.Request("POST", "http://tika"),
            response=httpx.Response(503),
        )
        for error in (lost, wrapped, busy, ConnectionResetError(), MemoryError()):
            self.assertTrue(upload_queue.is_passing_fault(error), error)
        wrong = httpx.HTTPStatusError(
            "wrong",
            request=httpx.Request("POST", "http://tika"),
            response=httpx.Response(422),
        )
        for error in (wrong, ParseError("damaged"), ValueError(), None):
            self.assertFalse(upload_queue.is_passing_fault(error), error)

    def test_it_waits_and_is_not_reported_as_failed(self):
        batch = batches.Batch(id="b", filename="b", total=1)
        batches.start(batch)
        with self.assertRaises(upload_queue.PostponedError):
            self.run_with(OperationalError("gone"), batch=batch)
        self.assertEqual(self.task.status, states.PENDING)
        (_, overrides), options = (
            self.published.call_args.args[0],
            self.published.call_args.kwargs,
        )
        self.assertEqual(overrides.attempts, 1)
        self.assertEqual(options["countdown"], 15)
        self.assertEqual(options["task_id"], self.task.task_id)
        self.assertNotIn("FAILED", {message["status"] for message in self.sent})
        self.assertEqual(self.sent[-1]["message"], "waiting_to_retry")
        self.assertEqual(batches.progress("b", 1).done, 0)
        # The message that comes later finds it waiting, once.
        self.assertTrue(upload_queue.claim(self.task.task_id))
        self.assertFalse(upload_queue.claim(self.task.task_id))

    def test_longer_each_time_and_not_for_ever(self):
        with self.assertRaises(upload_queue.PostponedError):
            self.run_with(OperationalError("gone"), attempts=2)
        self.assertEqual(self.published.call_args.kwargs["countdown"], 240)
        with self.assertRaises(ConsumerError):
            self.run_with(OperationalError("gone"), attempts=3)
        self.published.assert_not_called()
        self.assertIn("FAILED", {message["status"] for message in self.sent})

    def test_its_own_fault(self):
        with self.assertRaises(ConsumerError):
            self.run_with(ValueError("damaged"))
        self.published.assert_not_called()

    def test_without_its_file_there_is_nothing_to_try(self):
        with self.assertRaises(ConsumerError):
            self.run_with(OperationalError("gone"), gone=True)
        self.published.assert_not_called()

    def test_when_the_queue_is_down_as_well(self):
        self.published.side_effect = ConnectionError("redis")
        with self.assertRaises(ConsumerError):
            self.run_with(OperationalError("gone"))

    def test_when_the_database_is_away_as_the_message_arrives(self):
        task = self.queue("a.txt")
        input_doc, overrides = upload_queue.load_arguments(task.arguments)
        arguments = (task.task_id, input_doc, overrides)
        real, gone = upload_queue.claim, [OperationalError("restarting")]

        def claim(task_id):
            if gone:
                raise gone.pop()
            return real(task_id)

        with mock.patch("documents.upload_queue.claim", claim):
            # It comes back while the worker waits.
            self.assertTrue(upload_queue.claim_when_possible(*arguments))
            # It doesn't: the message is sent again, not lost.
            gone.append(OperationalError("still away"))
            with (
                mock.patch(
                    "documents.upload_queue.wait_for_database",
                    return_value=False,
                ),
                self.assertRaises(upload_queue.PostponedError),
            ):
                upload_queue.claim_when_possible(*arguments)
        self.assertEqual(self.published.call_args.kwargs["task_id"], task.task_id)

    def test_it_can_be_cancelled_while_it_waits(self):
        with self.assertRaises(upload_queue.PostponedError):
            self.run_with(OperationalError("gone"))
        self.assertEqual(upload_queue.cancel([self.task]), 1)
        self.assertFalse(upload_queue.claim(self.task.task_id))


class TestRescue(QueueTestCase):
    """Files a restart of the server has interrupted."""

    def setUp(self):
        super().setUp()
        self.known = set()
        self.empty = True
        for name, value in (
            ("_known_to_workers", lambda: self.known),
            ("_queues_are_empty", lambda: self.empty),
        ):
            patcher = mock.patch(f"documents.upload_queue.{name}", value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def old(self, name, **values):
        task = self.queue(name)
        long_ago = timezone.now() - datetime.timedelta(minutes=20)
        values = {"date_created": long_ago, **values}
        if values.get("status") == states.STARTED:
            values = {"date_started": long_ago, "claimed": True, **values}
        PaperlessTask.objects.filter(pk=task.pk).update(**values)
        task.refresh_from_db()
        return task

    def test_interrupted_files_are_processed_again(self):
        started = self.old("a.txt", status=states.STARTED)
        waiting = self.old("b.txt")
        self.queue("new.txt")
        self.published.reset_mock()
        # Seen once it may only be between two workers.
        self.assertEqual(upload_queue.rescue(), 0)
        self.published.assert_not_called()
        self.assertEqual(upload_queue.rescue(), 2)
        self.assertEqual(
            {call.kwargs["task_id"] for call in self.published.call_args_list},
            {started.task_id, waiting.task_id},
        )
        self.assertTrue(upload_queue.claim(started.task_id))

    def test_what_is_at_work_or_waiting_is_left_alone(self):
        book = self.old("book.txt", status=states.STARTED)
        self.old("behind it.txt")
        self.known, self.empty = {book.task_id}, False
        for _ in range(3):
            self.assertEqual(upload_queue.rescue(), 0)
        # No worker answers: they are starting, so nothing is lost.
        self.known = None
        for _ in range(3):
            self.assertEqual(upload_queue.rescue(), 0)

    def test_not_for_ever(self):
        """A file that brings the server down each time."""
        task = self.old("bomb.txt", status=states.STARTED)
        for _ in range(upload_queue.MAX_RESCUES):
            upload_queue.rescue()
            self.assertEqual(upload_queue.rescue(), 1)
            PaperlessTask.objects.filter(pk=task.pk).update(
                status=states.STARTED,
                claimed=True,
                date_started=timezone.now() - datetime.timedelta(minutes=20),
            )
        upload_queue.rescue()
        self.assertEqual(upload_queue.rescue(), 0)
        task.refresh_from_db()
        self.assertEqual(task.status, states.FAILURE)
        # Still there to be started by hand.
        self.assertTrue(upload_queue.can_retry(task))

    def test_stored_but_not_noted(self):
        task = self.old("a.txt", status=states.STARTED)
        self.file_of(task).unlink()
        with mock.patch(
            "documents.folder_import.stored_document",
            return_value=7,
        ):
            upload_queue.rescue()
            upload_queue.rescue()
        task.refresh_from_db()
        self.assertEqual(task.status, states.SUCCESS)
        self.assertIn("7", task.result)


class TestRouting(DirectoriesMixin, TestCase):
    def queue_of(self, sample: Path, mime=None):
        doc = ConsumableDocument(source=DocumentSource.WebUI, original_file=sample)
        return routing.route(routing.CONSUME_TASK, (doc, None), {}, {})["queue"]

    def test_queues(self):
        text = self.dirs.scratch_dir / "a.txt"
        text.write_text("hello")
        self.assertEqual(self.queue_of(text), "fast")
        self.assertEqual(self.queue_of(SAMPLES / "simple.png"), "celery")
        with override_settings(OCR_SKIP_PICTURES=True):
            self.assertEqual(self.queue_of(SAMPLES / "simple.png"), "pictures")
            self.assertEqual(self.queue_of(SAMPLES / "simple.pdf"), "celery")
        self.assertEqual(
            routing.route("documents.tasks.llmindex_index", (), {}, {}),
            {"queue": "index"},
        )
        self.assertIsNone(routing.route("documents.tasks.sanity_check", (), {}, {}))

    def test_pdfs_by_their_text(self):
        ocr = SAMPLES.parents[2] / "paperless_tesseract" / "tests" / "samples"
        with override_settings(OCR_SKIP_TEXT_PDF=True):
            self.assertEqual(self.queue_of(ocr / "simple-digital.pdf"), "fast")
            self.assertEqual(self.queue_of(ocr / "multi-page-images.pdf"), "celery")
            self.assertEqual(self.queue_of(ocr / "multi-page-mixed.pdf"), "celery")
            damaged = self.dirs.scratch_dir / "damaged.pdf"
            damaged.write_bytes(b"%PDF-1.7\nnot really")
            self.assertEqual(self.queue_of(damaged), "fast")
            protected = self.dirs.scratch_dir / "protected.pdf"
            with pikepdf.open(ocr / "simple-digital.pdf") as pdf:
                pdf.save(protected, encryption=pikepdf.Encryption(user="a", owner="b"))
            self.assertEqual(self.queue_of(protected), "fast")
        with override_settings(OCR_SKIP_TEXT_PDF=False):
            self.assertEqual(self.queue_of(ocr / "simple-digital.pdf"), "celery")

    def test_no_file_is_reserved_behind_another(self):
        self.assertTrue(tasks.consume_file.acks_late)


    def test_only_scans_need_recognition(self):
        """Every other kind of file must stay out of the slow queue."""
        file = self.dirs.scratch_dir / "file"
        file.write_bytes(b"x")
        recognized = {
            "image/png",
            "image/jpeg",
            "image/tiff",
            "image/gif",
            "image/bmp",
            "image/webp",
            "image/heic",
        }
        others = {
            "image/svg+xml",
            "image/vnd.dwg",
            "image/vnd.adobe.photoshop",
            "image/x-icon",
            "image/x-canon-cr2",
            "video/mp4",
            "audio/mpeg",
            "text/plain",
            "text/html",
            "message/rfc822",
            "application/zip",
            "application/json",
            "application/octet-stream",
            "application/msword",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        }
        for mime in recognized:
            self.assertTrue(routing.needs_ocr(file, mime), mime)
            self.assertTrue(routing.is_picture(mime), mime)
        for mime in others:
            self.assertFalse(routing.needs_ocr(file, mime), mime)
            self.assertFalse(routing.is_picture(mime), mime)
        self.assertFalse(routing.is_picture("application/pdf"))


@override_settings(OCR_SKIP_PICTURES=True, OCR_MODE="skip", OCR_LANGUAGE="eng")
class TestPictures(QueueTestCase):
    def consume(self, name, *, queue="pictures"):
        task = self.queue(name, queue=queue)
        path = self.file_of(task)
        if name.startswith("scan"):
            path.write_bytes((SAMPLES / "simple.png").read_bytes())
        else:
            photo = Image.effect_noise((900, 600), 90).convert("RGB")
            photo.filter(ImageFilter.GaussianBlur(6)).save(path)
        input_doc, overrides = upload_queue.load_arguments(task.arguments)
        tasks.consume_file.push_request(
            id=task.task_id,
            delivery_info={"routing_key": queue},
        )
        try:
            tasks.consume_file.run(input_doc, overrides)
        finally:
            tasks.consume_file.pop_request()
            task.refresh_from_db()
            self.task = task

    def test_photograph_is_stored_as_it_is(self):
        with mock.patch("ocrmypdf.ocr") as ocr:
            self.consume("photo.png")
        ocr.assert_not_called()
        self.published.assert_not_called()
        document = Document.objects.get()
        self.assertEqual(document.content, "")
        self.assertIsNone(document.archive_filename)
        self.assertTrue(document.thumbnail_path.is_file())

    def test_scan_is_handed_over(self):
        with self.assertRaises(Ignore):
            self.consume("scan.png")
        self.assertFalse(Document.objects.exists())
        self.assertEqual(self.task.queue, "celery")
        self.assertEqual(self.task.status, states.PENDING)
        self.assertTrue(self.file_of(self.task).exists())
        (input_doc, _), options = (
            self.published.call_args.args[0],
            self.published.call_args.kwargs,
        )
        self.assertEqual(options, {"task_id": self.task.task_id, "queue": "celery"})
        # Known by now, so it is not looked at a second time.
        self.assertTrue(input_doc.picture_has_text)
        self.assertTrue(upload_queue.claim(self.task.task_id))

    def test_reprocessing_recognizes_it_all_the_same(self):
        with mock.patch("ocrmypdf.ocr"):
            self.consume("photo.png")
        with mock.patch("ocrmypdf.ocr") as ocr:
            tasks.update_document_content_maybe_archive_file(Document.objects.get().pk)
        ocr.assert_called()

    @override_settings(OCR_SKIP_PICTURES=False)
    def test_can_be_switched_off(self):
        with (
            mock.patch("ocrmypdf.ocr", side_effect=RuntimeError("ran OCR")),
            override_settings(CONSUMER_STORE_UNREADABLE=False),
            self.assertRaisesRegex(Exception, "ran OCR"),
        ):
            self.consume("photo.png")


class TestParserChoice(DirectoriesMixin, TestCase):
    def choose(self, name: str, content: bytes, mime: str):
        path = self.dirs.scratch_dir / "file"
        path.write_bytes(content)
        return choose_parser(mime, path, name)

    @override_settings(TIKA_ENABLED=True)
    def test_choice(self):
        for name, content, mime, expected in (
            ("a.json", b"{}", "application/json", TextDocumentParser),
            ("a.py", b"print(1)", "text/x-script.python", TextDocumentParser),
            ("a.srt", b"1\n00:00", "application/x-unknown", TextDocumentParser),
            ("a.epub", b"PK", "application/epub+zip", TikaTextParser),
            ("a.msg", b"x", "application/vnd.ms-outlook", TikaTextParser),
            ("a.HTML", b"<p>", "text/html", TikaTextParser),
            ("a.mp4", b"\0\1", "video/mp4", GenericDocumentParser),
            ("a.xyz", b"\0\1", "application/octet-stream", GenericDocumentParser),
            ("noext", b"\0\1", "application/x-thing", GenericDocumentParser),
        ):
            self.assertIs(self.choose(name, content, mime), expected, name)

    @override_settings(TIKA_ENABLED=False, CONSUMER_STORE_UNSUPPORTED=False)
    def test_without_tika(self):
        self.assertIs(self.choose("a.html", b"<p>", "text/html"), TextDocumentParser)
        self.assertIsNone(self.choose("a.mp4", b"\0\1", "video/mp4"))

    def test_text_encodings(self):
        arabic = "عقد صيانة رقم ١٢ بين الطرفين"
        for encoding in ("utf-8", "utf-8-sig", "utf-16", "cp1256", "cp720"):
            raw = arabic.replace("١٢", "12").encode(encoding)
            self.assertEqual(decode_text(raw), arabic.replace("١٢", "12"), encoding)
        for text in ("Größe für Übergänge", "déjà reçu à l'été"):
            self.assertEqual(decode_text(text.encode("cp1252")), text)
        cut = (arabic * 5).encode()[:-1]
        self.assertTrue(decode_text(cut).startswith(arabic))

    def test_whose_fault(self):
        def failure(cause):
            try:
                try:
                    raise cause
                except Exception as e:
                    raise ParseError("x") from e
            except ParseError as e:
                return e

        parser = mock.Mock()
        self.assertTrue(can_store_unread(failure(ValueError("damaged")), parser))
        self.assertFalse(can_store_unread(failure(httpx.ConnectError("down")), parser))
        self.assertFalse(can_store_unread(failure(MemoryError()), parser))
        generic = mock.Mock(spec=GenericDocumentParser)
        self.assertFalse(can_store_unread(failure(ValueError()), generic))


def test_entrypoint_serves_every_queue():
    script = Path(__file__).parents[3] / "docker/compose/entrypoint-celery.sh"
    served = {
        queue
        for line in script.read_text().splitlines()
        if line.startswith("start_worker ")
        for queue in line.split()[2].split(",")
    }
    assert served == set(routing.QUEUES)
    subprocess.run(["bash", "-n", str(script)], check=True)
