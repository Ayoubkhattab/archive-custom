import datetime
import logging
import shutil
import uuid
from contextlib import contextmanager
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

import tqdm
from billiard.exceptions import WorkerLostError
from celery import Task
from celery import shared_task
from celery import states
from celery.exceptions import Ignore
from celery.worker.request import Request
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.db import models
from django.db import transaction
from django.db.models.signals import post_save
from django.utils import timezone
from filelock import FileLock
from whoosh.writing import AsyncWriter

from documents import batches
from documents import folder_import
from documents import folder_operations
from documents import index
from documents import routing
from documents import sanity_checker
from documents import upload_queue
from documents.barcodes import BarcodePlugin
from documents.caching import clear_document_caches
from documents.classifier import DocumentClassifier
from documents.classifier import load_classifier
from documents.consumer import ConsumerPlugin
from documents.consumer import ConsumerPreflightPlugin
from documents.consumer import WorkflowTriggerPlugin
from documents.data_models import ConsumableDocument
from documents.data_models import DocumentMetadataOverrides
from documents.double_sided import CollatePlugin
from documents.file_handling import create_source_path_directory
from documents.file_handling import generate_unique_filename
from documents.matching import prefilter_documents_by_workflowtrigger
from documents.models import Correspondent
from documents.models import CustomFieldInstance
from documents.models import Document
from documents.models import DocumentType
from documents.models import PaperlessTask
from documents.models import StoragePath
from documents.models import Tag
from documents.models import WorkflowRun
from documents.models import WorkflowTrigger
from documents.pdf_layout import group_page_index
from documents.parsers import DocumentParser
from documents.parser_choice import choose_parser
from documents.plugins.base import ConsumeTaskPlugin
from documents.plugins.base import ProgressManager
from documents.plugins.base import StopConsumeTaskError
from documents.plugins.helpers import ProgressStatusOptions
from documents.sanity_checker import SanityCheckFailedException
from documents.signals import document_updated
from documents.signals.handlers import cleanup_document_deletion
from documents.signals.handlers import run_workflows
from documents.utils import file_md5
from documents.workflows.utils import get_workflows_for_trigger
from documents.zip_plugin import ZIP_DIRECTORY_PREFIX
from documents.zip_plugin import ZipArchivePlugin
from paperless.config import AIConfig

try:
    from paperless_ai.indexing import llm_index_add_or_update_document
    from paperless_ai.indexing import llm_index_remove_document
    AI_INDEXING_AVAILABLE = True
except ImportError:
    AI_INDEXING_AVAILABLE = False
    llm_index_add_or_update_document = None
    llm_index_remove_document = None
from paperless_ai.indexing import update_llm_index
from paperless_ai.indexing import vector_store_file_exists

if settings.AUDIT_LOG_ENABLED:
    from auditlog.models import LogEntry
logger = logging.getLogger("paperless.tasks")


@shared_task
def index_optimize():
    ix = index.open_index()
    writer = AsyncWriter(ix)
    writer.commit(optimize=True)


def index_reindex(*, progress_bar_disable=False):
    documents = Document.objects.all()

    ix = index.open_index(recreate=True)

    with AsyncWriter(ix) as writer:
        for document in tqdm.tqdm(documents, disable=progress_bar_disable):
            index.update_document(writer, document)


@shared_task
def train_classifier(*, scheduled=True):
    task = PaperlessTask.objects.create(
        type=PaperlessTask.TaskType.SCHEDULED_TASK
        if scheduled
        else PaperlessTask.TaskType.MANUAL_TASK,
        task_id=uuid.uuid4(),
        task_name=PaperlessTask.TaskName.TRAIN_CLASSIFIER,
        status=states.STARTED,
        date_created=timezone.now(),
        date_started=timezone.now(),
    )
    if (
        not Tag.objects.filter(matching_algorithm=Tag.MATCH_AUTO).exists()
        and not DocumentType.objects.filter(matching_algorithm=Tag.MATCH_AUTO).exists()
        and not Correspondent.objects.filter(matching_algorithm=Tag.MATCH_AUTO).exists()
        and not StoragePath.objects.filter(matching_algorithm=Tag.MATCH_AUTO).exists()
    ):
        result = "No automatic matching items, not training"
        logger.info(result)
        # Special case, items were once auto and trained, so remove the model
        # and prevent its use again
        if settings.MODEL_FILE.exists():
            logger.info(f"Removing {settings.MODEL_FILE} so it won't be used")
            settings.MODEL_FILE.unlink()
        task.status = states.SUCCESS
        task.result = result
        task.date_done = timezone.now()
        task.save()
        return

    classifier = load_classifier()

    if not classifier:
        classifier = DocumentClassifier()

    try:
        if classifier.train():
            logger.info(
                f"Saving updated classifier model to {settings.MODEL_FILE}...",
            )
            classifier.save()
            task.result = "Training completed successfully"
        else:
            logger.debug("Training data unchanged.")
            task.result = "Training data unchanged"

        task.status = states.SUCCESS

    except Exception as e:
        logger.warning("Classifier error: " + str(e))
        task.status = states.FAILURE
        task.result = str(e)

    task.date_done = timezone.now()
    task.save(update_fields=["status", "result", "date_done"])


def _progress_defaults(
    input_doc: ConsumableDocument,
    overrides: DocumentMetadataOverrides | None,
) -> dict[str, object]:
    """What every progress message about this file carries."""
    return {
        "owner_id": overrides.owner_id if overrides else None,
        "batch_id": input_doc.batch.id if input_doc.batch else None,
    }


@contextmanager
def _finishing(
    input_doc: ConsumableDocument,
    status_mgr: ProgressManager,
    task_id: str,
    import_item_id: int | None = None,
):
    """
    Whichever way the file ends: counts it towards the progress of its archive
    or folder and removes the directory it was waiting in.
    """
    failed, last, postponed = True, False, False
    try:
        yield
        failed = False
    except upload_queue.PostponedError:
        postponed = True
        raise
    finally:
        if input_doc.batch and not postponed:
            last = batches.finish_member(
                status_mgr,
                input_doc.batch,
                task_id,
                failed=failed,
            )
        if not postponed:
            folder_import.finish_item(
                import_item_id,
                failed=failed,
                reason=status_mgr.failure,
            )
        # Only empty ones: a file that could not be consumed is kept.
        directory = input_doc.original_file.parent
        with suppress(OSError):
            if directory.parent == settings.SCRATCH_DIR.resolve():
                directory.rmdir()
            elif directory.parent.name.startswith(ZIP_DIRECTORY_PREFIX):
                directory.rmdir()
                if last:
                    directory.parent.rmdir()


class ConsumeRequest(Request):
    """
    Reports files whose process was killed: over the time limit, or out of
    memory. The process can't report that itself, and Celery only notes it in
    its own result table, so the file would look "in progress" forever.

    Runs in the worker's main process.
    """

    def on_timeout(self, soft, timeout):
        super().on_timeout(soft, timeout)
        if not soft:
            self._report_killed(
                f"Processing took longer than the limit of {timeout} seconds "
                "(PAPERLESS_WORKER_TIMEOUT) and was stopped.",
                "processing_timeout",
            )

    def on_failure(self, exc_info, send_failed_event=True, return_ok=False):  # noqa: FBT002
        super().on_failure(exc_info, send_failed_event, return_ok)
        # billiard wraps the exception to carry its traceback along.
        exception = getattr(exc_info.exception, "exc", exc_info.exception)
        if isinstance(exception, WorkerLostError):
            self._report_killed(
                "Processing was stopped by the system, possibly because the "
                "server ran out of memory.",
                "processing_killed",
            )

    def _report_killed(self, reason: str, message_key: str) -> None:
        try:
            input_doc = self.args[0]
            overrides = self.args[1] if len(self.args) > 1 else None
            filename = (
                overrides.filename if overrides else None
            ) or input_doc.original_file.name
            logger.error(f"{filename}: {reason}")
            PaperlessTask.objects.filter(task_id=self.id).update(
                status=states.FAILURE,
                result=f"{filename}: {reason}",
                date_done=timezone.now(),
            )
            with ProgressManager(
                filename,
                self.id,
                _progress_defaults(input_doc, overrides),
            ) as status_mgr:
                status_mgr.send_progress(
                    ProgressStatusOptions.FAILED,
                    message_key,
                    100,
                    100,
                )
                if input_doc.batch:
                    batches.finish_member(
                        status_mgr,
                        input_doc.batch,
                        self.id,
                        failed=True,
                    )
                folder_import.finish_item(
                    overrides.import_item_id if overrides else None,
                    failed=True,
                    reason=message_key,
                )
        except Exception:  # pragma: no cover
            # Must not take the worker's main process down.
            logger.exception("Reporting a killed consume task failed")


class ConsumeTask(Task):
    Request = ConsumeRequest


# Acknowledged when done: a worker then reserves no file while all of its slots
# are busy, and a small one is not held up behind the books it is reading. Should
# the message be delivered again, claim() drops it.
@shared_task(bind=True, base=ConsumeTask, acks_late=True)
def consume_file(
    self: Task,
    input_doc: ConsumableDocument,
    overrides: DocumentMetadataOverrides | None = None,
):
    if not upload_queue.claim_when_possible(self.request.id, input_doc, overrides):
        # Cancelled while it waited, or already run from another queue.
        logger.info(f"Skipping {input_doc.original_file.name}: no longer wanted")
        raise Ignore

    # Default no overrides
    if overrides is None:
        overrides = DocumentMetadataOverrides()

    if (self.request.delivery_info or {}).get("routing_key") == routing.PICTURES:
        input_doc.picture_has_text = routing.picture_has_text(input_doc)
        if input_doc.picture_has_text:
            # A scan after all: it waits with the others, not before them.
            upload_queue.hand_over(self.request.id, input_doc, overrides, routing.OCR)
            raise Ignore

    plugins: list[type[ConsumeTaskPlugin]] = [
        ConsumerPreflightPlugin,
        ZipArchivePlugin,
        CollatePlugin,
        BarcodePlugin,
        WorkflowTriggerPlugin,
        ConsumerPlugin,
    ]

    with (
        ProgressManager(
            overrides.filename or input_doc.original_file.name,
            self.request.id,
            _progress_defaults(input_doc, overrides),
        ) as status_mgr,
        _finishing(
            input_doc,
            status_mgr,
            self.request.id,
            overrides.import_item_id,
        ),
        upload_queue.stop_when_cancelled(self.request.id),
        TemporaryDirectory(dir=settings.SCRATCH_DIR) as tmp_dir,
    ):
        tmp_dir = Path(tmp_dir)
        for plugin_class in plugins:
            plugin_name = plugin_class.NAME

            plugin = plugin_class(
                input_doc,
                overrides,
                status_mgr,
                tmp_dir,
                self.request.id,
            )

            if not plugin.able_to_run:
                logger.debug(f"Skipping plugin {plugin_name}")
                continue

            try:
                logger.debug(f"Executing plugin {plugin_name}")
                plugin.setup()

                msg = plugin.run()

                if msg is not None:
                    logger.info(f"{plugin_name} completed with: {msg}")
                else:
                    logger.info(f"{plugin_name} completed with no message")

                overrides = plugin.metadata

            except StopConsumeTaskError as e:
                logger.info(f"{plugin_name} requested task exit: {e.message}")
                return e.message

            except upload_queue.ConsumeCancelledError:
                logger.info(f"{input_doc.original_file.name} was cancelled")
                upload_queue.finish_cancelled(self.request.id, input_doc)
                status_mgr.send_progress(
                    ProgressStatusOptions.FAILED,
                    upload_queue.CANCELLED,
                    100,
                    100,
                )
                raise Ignore from None

            except Exception as e:
                if upload_queue.postpone(self.request.id, input_doc, overrides, e):
                    status_mgr.send_progress(
                        ProgressStatusOptions.WORKING,
                        "waiting_to_retry",
                        0,
                        100,
                    )
                    raise upload_queue.PostponedError from None
                logger.exception(f"{plugin_name} failed: {e}")
                status_mgr.send_progress(ProgressStatusOptions.FAILED, f"{e}", 100, 100)
                raise

            finally:
                plugin.cleanup()

    return msg


@shared_task
def sanity_check(*, scheduled=True, raise_on_error=True):
    messages = sanity_checker.check_sanity(scheduled=scheduled)

    messages.log_messages()

    if messages.has_error:
        message = "Sanity check exited with errors. See log."
        if raise_on_error:
            raise SanityCheckFailedException(message)
        return message
    elif messages.has_warning:
        return "Sanity check exited with warnings. See log."
    elif len(messages) > 0:
        return "Sanity check exited with infos. See log."
    else:
        return "No issues detected."


@shared_task
def bulk_update_documents(document_ids):
    documents = Document.objects.filter(id__in=document_ids)

    ix = index.open_index()

    for doc in documents:
        clear_document_caches(doc.pk)
        document_updated.send(
            sender=None,
            document=doc,
            logging_group=uuid.uuid4(),
        )
        post_save.send(Document, instance=doc, created=False)

    with AsyncWriter(ix) as writer:
        for doc in documents:
            index.update_document(writer, doc)

    ai_config = AIConfig()
    if ai_config.llm_index_enabled:
        update_llm_index(
            progress_bar_disable=True,
            rebuild=False,
        )


@shared_task
def update_document_content_maybe_archive_file(document_id):
    """
    Re-creates OCR content and thumbnail for a document, and archive file if
    it exists.
    """
    document = Document.objects.get(id=document_id)

    mime_type = document.mime_type

    parser_class: type[DocumentParser] | None = choose_parser(
        mime_type,
        document.source_path,
        document.original_filename,
    )

    if not parser_class:
        logger.error(
            f"No parser found for mime type {mime_type}, cannot "
            f"archive document {document} (ID: {document_id})",
        )
        return

    parser: DocumentParser = parser_class(logging_group=uuid.uuid4())
    # Asked for by the user: recognize the text even where the quick look found
    # none.
    parser.picture_has_text = True

    try:
        parser.parse(document.source_path, mime_type, document.get_public_filename())

        thumbnail = parser.get_thumbnail(
            document.source_path,
            mime_type,
            document.get_public_filename(),
        )

        if parser.get_archive_path():
            group_page_index(parser.get_archive_path())

        with transaction.atomic():
            oldDocument = Document.objects.get(pk=document.pk)
            if parser.get_archive_path():
                checksum = file_md5(parser.get_archive_path())
                # I'm going to save first so that in case the file move
                # fails, the database is rolled back.
                # We also don't use save() since that triggers the filehandling
                # logic, and we don't want that yet (file not yet in place)
                document.archive_filename = generate_unique_filename(
                    document,
                    archive_filename=True,
                )
                Document.objects.filter(pk=document.pk).update(
                    archive_checksum=checksum,
                    content=parser.get_text(),
                    archive_filename=document.archive_filename,
                )
                newDocument = Document.objects.get(pk=document.pk)
                if settings.AUDIT_LOG_ENABLED:
                    LogEntry.objects.log_create(
                        instance=oldDocument,
                        changes={
                            "content": [oldDocument.content, newDocument.content],
                            "archive_checksum": [
                                oldDocument.archive_checksum,
                                newDocument.archive_checksum,
                            ],
                            "archive_filename": [
                                oldDocument.archive_filename,
                                newDocument.archive_filename,
                            ],
                        },
                        additional_data={
                            "reason": "Update document content",
                        },
                        action=LogEntry.Action.UPDATE,
                    )
            else:
                Document.objects.filter(pk=document.pk).update(
                    content=parser.get_text(),
                )

                if settings.AUDIT_LOG_ENABLED:
                    LogEntry.objects.log_create(
                        instance=oldDocument,
                        changes={
                            "content": [oldDocument.content, parser.get_text()],
                        },
                        additional_data={
                            "reason": "Update document content",
                        },
                        action=LogEntry.Action.UPDATE,
                    )

            with FileLock(settings.MEDIA_LOCK):
                if parser.get_archive_path():
                    create_source_path_directory(document.archive_path)
                    shutil.move(parser.get_archive_path(), document.archive_path)
                shutil.move(thumbnail, document.thumbnail_path)

        document.refresh_from_db()
        logger.info(
            f"Updating index for document {document_id} ({document.archive_checksum})",
        )
        with index.open_index_writer() as writer:
            index.update_document(writer, document)

        ai_config = AIConfig()
        if ai_config.llm_index_enabled:
            llm_index_add_or_update_document(document)

        clear_document_caches(document.pk)

    except Exception:
        logger.exception(
            f"Error while parsing document {document} (ID: {document_id})",
        )
    finally:
        parser.cleanup()


@shared_task
def empty_trash(doc_ids=None):
    if doc_ids is None:
        logger.info("Emptying trash of all expired documents")
    documents = (
        Document.deleted_objects.filter(id__in=doc_ids)
        if doc_ids is not None
        else Document.deleted_objects.filter(
            deleted_at__lt=timezone.localtime(timezone.now())
            - datetime.timedelta(
                days=settings.EMPTY_TRASH_DELAY,
            ),
        )
    )

    try:
        deleted_document_ids = list(documents.values_list("id", flat=True))
        # Temporarily connect the cleanup handler
        models.signals.post_delete.connect(cleanup_document_deletion, sender=Document)
        documents.delete()  # this is effectively a hard delete
        logger.info(f"Deleted {len(deleted_document_ids)} documents from trash")

        if settings.AUDIT_LOG_ENABLED:
            # Delete the audit log entries for documents that dont exist anymore
            LogEntry.objects.filter(
                content_type=ContentType.objects.get_for_model(Document),
                object_id__in=deleted_document_ids,
            ).delete()
    except Exception as e:  # pragma: no cover
        logger.exception(f"Error while emptying trash: {e}")
    finally:
        models.signals.post_delete.disconnect(
            cleanup_document_deletion,
            sender=Document,
        )


@shared_task
def analyze_folder_import(import_id: int):
    folder_import.analyze(import_id)


@shared_task
def run_folder_import(import_id: int):
    folder_import.run(import_id)


@shared_task
def copy_folders(operation_id: int):
    folder_operations.run_copy(operation_id)


@shared_task
def fill_document_sizes():
    """
    For documents stored before their size was kept. In portions, each a task of
    its own: it can be interrupted at any time and goes on where it was.
    """
    if folder_operations.fill_document_sizes():
        fill_document_sizes.delay()


@shared_task
def rescue_files():
    """Every few minutes: files a restart has interrupted."""
    rescued = upload_queue.rescue()
    settled = folder_import.settle_finished()
    return f"{rescued} file(s) put back into the queue, {settled} noted as finished"


@shared_task
def folder_upkeep():
    """Daily: expired folders in the trash and uploads nobody finished."""
    purged = folder_operations.purge_expired()
    closed = folder_import.close_abandoned()
    fill_document_sizes()
    return f"{purged} folder(s) deleted from the trash, {closed} import(s) closed"


@shared_task
def check_scheduled_workflows():
    """
    Check and run all enabled scheduled workflows.

    Scheduled triggers are evaluated based on a target date field (e.g. added, created, modified, or a custom date field),
    combined with a day offset:
        - Positive offsets mean the workflow should trigger AFTER the specified date (e.g., offset = +7 → trigger 7 days after)
        - Negative offsets mean the workflow should trigger BEFORE the specified date (e.g., offset = -7 → trigger 7 days before)

    Once a document satisfies this condition, and recurring/non-recurring constraints are met, the workflow is run.
    """
    scheduled_workflows = get_workflows_for_trigger(
        WorkflowTrigger.WorkflowTriggerType.SCHEDULED,
    )
    if scheduled_workflows.count() > 0:
        logger.debug(f"Checking {len(scheduled_workflows)} scheduled workflows")
        now = timezone.now()
        for workflow in scheduled_workflows:
            schedule_triggers = workflow.triggers.filter(
                type=WorkflowTrigger.WorkflowTriggerType.SCHEDULED,
            )
            trigger: WorkflowTrigger
            for trigger in schedule_triggers:
                documents = Document.objects.none()
                offset_td = datetime.timedelta(days=trigger.schedule_offset_days)
                threshold = now - offset_td
                logger.debug(
                    f"Trigger {trigger.id}: checking if (date + {offset_td}) <= now ({now})",
                )

                match trigger.schedule_date_field:
                    case WorkflowTrigger.ScheduleDateField.ADDED:
                        documents = Document.objects.filter(added__lte=threshold)

                    case WorkflowTrigger.ScheduleDateField.CREATED:
                        documents = Document.objects.filter(created__lte=threshold)

                    case WorkflowTrigger.ScheduleDateField.MODIFIED:
                        documents = Document.objects.filter(modified__lte=threshold)

                    case WorkflowTrigger.ScheduleDateField.CUSTOM_FIELD:
                        # cap earliest date to avoid massive scans
                        earliest_date = now - datetime.timedelta(days=365)
                        if offset_td.days < -365:
                            logger.warning(
                                f"Trigger {trigger.id} has large negative offset ({offset_td.days}), "
                                f"limiting earliest scan date to {earliest_date}",
                            )

                        cf_filter_kwargs = {
                            "field": trigger.schedule_date_custom_field,
                            "value_date__isnull": False,
                            "value_date__lte": threshold,
                            "value_date__gte": earliest_date,
                        }

                        recent_cf_instances = CustomFieldInstance.objects.filter(
                            **cf_filter_kwargs,
                        )

                        matched_ids = [
                            cfi.document_id
                            for cfi in recent_cf_instances
                            if cfi.value_date
                            and (
                                timezone.make_aware(
                                    datetime.datetime.combine(
                                        cfi.value_date,
                                        datetime.time.min,
                                    ),
                                )
                                + offset_td
                                <= now
                            )
                        ]

                        documents = Document.objects.filter(id__in=matched_ids)

                if documents.count() > 0:
                    documents = prefilter_documents_by_workflowtrigger(
                        documents,
                        trigger,
                    )

                if documents.count() > 0:
                    logger.debug(
                        f"Found {documents.count()} documents for trigger {trigger}",
                    )
                    for document in documents:
                        workflow_runs = WorkflowRun.objects.filter(
                            document=document,
                            type=WorkflowTrigger.WorkflowTriggerType.SCHEDULED,
                            workflow=workflow,
                        ).order_by("-run_at")
                        if not trigger.schedule_is_recurring and workflow_runs.exists():
                            logger.debug(
                                f"Skipping document {document} for non-recurring workflow {workflow} as it has already been run",
                            )
                            continue

                        if (
                            trigger.schedule_is_recurring
                            and workflow_runs.exists()
                            and (
                                workflow_runs.first().run_at
                                > now
                                - datetime.timedelta(
                                    days=trigger.schedule_recurring_interval_days,
                                )
                            )
                        ):
                            # schedule is recurring but the last run was within the number of recurring interval days
                            logger.debug(
                                f"Skipping document {document} for recurring workflow {workflow} as the last run was within the recurring interval",
                            )
                            continue
                        run_workflows(
                            trigger_type=WorkflowTrigger.WorkflowTriggerType.SCHEDULED,
                            workflow_to_run=workflow,
                            document=document,
                        )


def update_document_parent_tags(tag: Tag, new_parent: Tag) -> None:
    """
    When a tag's parent changes, ensure all documents containing the tag also have
    the parent tag (and its ancestors) applied.
    """
    doc_tag_relationship = Document.tags.through

    doc_ids: list[int] = list(
        Document.objects.filter(tags=tag).values_list("pk", flat=True),
    )

    if not doc_ids:
        return

    parent_ids = [new_parent.id, *new_parent.get_ancestors_pks()]

    parent_ids = list(dict.fromkeys(parent_ids))

    existing_pairs = set(
        doc_tag_relationship.objects.filter(
            document_id__in=doc_ids,
            tag_id__in=parent_ids,
        ).values_list("document_id", "tag_id"),
    )

    to_create: list = []
    affected: set[int] = set()

    for doc_id in doc_ids:
        for parent_id in parent_ids:
            if (doc_id, parent_id) in existing_pairs:
                continue

            to_create.append(
                doc_tag_relationship(document_id=doc_id, tag_id=parent_id),
            )
            affected.add(doc_id)

    if to_create:
        doc_tag_relationship.objects.bulk_create(
            to_create,
            ignore_conflicts=True,
        )

    if affected:
        bulk_update_documents.delay(document_ids=list(affected))


@shared_task
def llmindex_index(
    *,
    progress_bar_disable=True,
    rebuild=False,
    scheduled=True,
    auto=False,
):
    ai_config = AIConfig()
    if ai_config.llm_index_enabled:
        task = PaperlessTask.objects.create(
            type=PaperlessTask.TaskType.SCHEDULED_TASK
            if scheduled
            else PaperlessTask.TaskType.AUTO
            if auto
            else PaperlessTask.TaskType.MANUAL_TASK,
            task_id=uuid.uuid4(),
            task_name=PaperlessTask.TaskName.LLMINDEX_UPDATE,
            status=states.STARTED,
            date_created=timezone.now(),
            date_started=timezone.now(),
        )
        from paperless_ai.indexing import update_llm_index

        try:
            result = update_llm_index(
                progress_bar_disable=progress_bar_disable,
                rebuild=rebuild,
            )
            task.status = states.SUCCESS
            task.result = result
        except Exception as e:
            logger.error("LLM index error: " + str(e))
            task.status = states.FAILURE
            task.result = str(e)

        task.date_done = timezone.now()
        task.save(update_fields=["status", "result", "date_done"])
    else:
        logger.info("LLM index is disabled, skipping update.")


@shared_task
def update_document_in_llm_index(document):
    if not vector_store_file_exists():
        # The first document since the AI was set up: build the index now. It
        # covers every document, this one included. Until then the nightly task
        # would have been the first to do it, with no answers from the archive.
        if cache.add("llm-index-first-build", 1, 3600):
            llmindex_index(scheduled=False, auto=True)
        return
    llm_index_add_or_update_document(document)


@shared_task
def remove_document_from_llm_index(document):
    llm_index_remove_document(document)
