"""The API behind the upload management page, see documents/upload_queue.py."""

from __future__ import annotations

import re

from celery import states
from django.db.models import Case
from django.db.models import Count
from django.db.models import IntegerField
from django.db.models import Q
from django.db.models import Sum
from django.db.models import Value
from django.db.models import When
from drf_spectacular.utils import OpenApiParameter
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet

from documents import upload_queue
from documents.consumer import STORED_WITHOUT_TEXT
from documents.models import PaperlessTask
from documents.routing import FAST
from documents.routing import OCR
from documents.routing import PICTURES
from documents.routing import URGENT
from documents.serialisers import TasksViewSerializer
from paperless.access.policy import is_system_admin
from paperless.views import StandardPagination

_UNREAD = Q(status=states.SUCCESS, result__contains=STORED_WITHOUT_TEXT)

STATES: dict[str, Q] = {
    "waiting": Q(status=states.PENDING),
    "processing": Q(status=states.STARTED),
    "failed": Q(status=states.FAILURE),
    "done": Q(status=states.SUCCESS),
    "unread": _UNREAD,
    "cancelled": Q(status=states.REVOKED),
}

# An action loads its tasks; more than a user can mean in one click.
MAX_TASKS = 20_000


class QueuedFileSerializer(TasksViewSerializer):
    filename = serializers.SerializerMethodField()
    state = serializers.SerializerMethodField()
    needs_ocr = serializers.SerializerMethodField()
    batch_name = serializers.SerializerMethodField()
    message = serializers.SerializerMethodField()
    can_retry = serializers.SerializerMethodField()
    cancelling = serializers.SerializerMethodField()

    class Meta(TasksViewSerializer.Meta):
        fields = (
            "id",
            "task_id",
            "filename",
            "state",
            "file_size",
            "needs_ocr",
            "queue",
            "batch_id",
            "batch_name",
            "date_created",
            "date_started",
            "date_done",
            "related_document",
            "message",
            "can_retry",
            "cancelling",
            "owner",
        )

    def get_filename(self, obj) -> str:
        return upload_queue.display_name(obj)

    def get_state(self, obj) -> str:
        return {
            states.PENDING: "waiting",
            states.STARTED: "processing",
            states.SUCCESS: "done",
            states.REVOKED: "cancelled",
        }.get(obj.status, "failed")

    def get_needs_ocr(self, obj) -> bool | None:
        # Pictures with text are passed on, so one that is done there had none.
        if obj.queue == FAST or (
            obj.queue == PICTURES and obj.status == states.SUCCESS
        ):
            return False
        # Unknown once it was moved to the front, and for older tasks.
        return True if obj.queue == OCR else None

    def get_batch_name(self, obj) -> str | None:
        return (obj.arguments or {}).get("batch_name")

    def get_message(self, obj) -> str | None:
        """Why it failed, or why it was stored without text."""
        result = (obj.result or "").strip()
        if not result:
            return None
        if obj.status == states.SUCCESS:
            _, found, reason = result.partition(f"{STORED_WITHOUT_TEXT}: ")
            return reason[:300] if found else None
        if obj.status != states.FAILURE:
            return None
        # A stack trace ends with the error; its class says nothing to a user.
        last = re.sub(r"^[\w.]+(Error|Exception): ", "", result.splitlines()[-1])
        # "a.pdf: Error occurred while consuming document a.pdf: <reason>"
        _, found, reason = last.partition(f"consuming document {self.get_filename(obj)}: ")
        return (reason if found else last)[:300]

    def get_can_retry(self, obj) -> bool:
        return upload_queue.can_retry(obj)

    def get_cancelling(self, obj) -> bool:
        return obj.status == states.STARTED and upload_queue.cancel_requested(
            obj.task_id,
        )


class QueueActionSerializer(serializers.Serializer):
    """Which files: these, those of an archive or folder, or all in a state."""

    task_ids = serializers.ListField(
        child=serializers.CharField(max_length=255),
        required=False,
        max_length=MAX_TASKS,
    )
    batch_id = serializers.CharField(max_length=64, required=False)
    state = serializers.ChoiceField(choices=list(STATES), required=False)

    def validate(self, attrs):
        # An empty request must not mean everything.
        if not attrs:
            raise serializers.ValidationError("Say which files are meant.")
        return attrs


class UploadQueueViewSet(GenericViewSet):
    """
    The user's files that wait, are processed or are finished and not yet
    cleared; administrators see everyone's.
    """

    permission_classes = (IsAuthenticated,)
    serializer_class = QueuedFileSerializer
    pagination_class = StandardPagination
    queryset = PaperlessTask.objects.all()

    def get_queryset(self):
        queryset = PaperlessTask.objects.filter(
            task_name=PaperlessTask.TaskName.CONSUME_FILE,
            acknowledged=False,
        )
        if not is_system_admin(self.request.user):
            queryset = queryset.filter(owner=self.request.user)
        return queryset

    @extend_schema(
        parameters=[
            OpenApiParameter(name="state", enum=list(STATES)),
            OpenApiParameter(name="search", type=str),
            OpenApiParameter(name="batch_id", type=str),
        ],
    )
    def list(self, request):
        queryset = self.get_queryset()
        summary = queryset.aggregate(
            **{name: Count("pk", filter=q) for name, q in STATES.items()},
            waiting_bytes=Sum("file_size", filter=STATES["waiting"]),
        )
        params = request.query_params
        if (state := params.get("state")) in STATES:
            queryset = queryset.filter(STATES[state])
        if batch_id := params.get("batch_id"):
            queryset = queryset.filter(batch_id=batch_id)
        if search := params.get("search", "").strip():
            queryset = queryset.filter(
                Q(task_file_name__icontains=search)
                | Q(arguments__overrides__filename__icontains=search)
                | Q(arguments__batch_name__icontains=search),
            )
        # What is going on first, then what comes next, then what is over.
        queryset = queryset.annotate(
            rank=Case(
                When(status=states.STARTED, then=Value(0)),
                When(status=states.PENDING, queue=URGENT, then=Value(1)),
                When(status=states.PENDING, queue=FAST, then=Value(2)),
                When(status=states.PENDING, queue=PICTURES, then=Value(3)),
                When(status=states.PENDING, then=Value(4)),
                default=Value(5),
                output_field=IntegerField(),
            ),
            waiting_since=Case(
                When(status=states.PENDING, then="pk"),
                default=Value(0),
                output_field=IntegerField(),
            ),
        ).order_by("rank", "waiting_since", "-date_done", "-pk")
        page = self.paginate_queryset(queryset)
        response = self.get_paginated_response(self.get_serializer(page, many=True).data)
        # Listing every id on every refresh is of no use here.
        response.data.pop("all", None)
        response.data["summary"] = summary
        return response

    def _selected(self, request):
        serializer = QueueActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        queryset = self.get_queryset()
        if "task_ids" in data:
            queryset = queryset.filter(task_id__in=data["task_ids"])
        if "batch_id" in data:
            # The archive itself may still be being unpacked.
            queryset = queryset.filter(
                Q(batch_id=data["batch_id"]) | Q(task_id=data["batch_id"]),
            )
        if "state" in data:
            queryset = queryset.filter(STATES[data["state"]])
        return queryset.order_by("pk")[:MAX_TASKS]

    @extend_schema(request=QueueActionSerializer)
    @action(methods=["post"], detail=False)
    def cancel(self, request):
        return Response({"count": upload_queue.cancel(self._selected(request))})

    @extend_schema(request=QueueActionSerializer)
    @action(methods=["post"], detail=False)
    def retry(self, request):
        return Response({"count": upload_queue.retry(self._selected(request))})

    @extend_schema(request=QueueActionSerializer)
    @action(methods=["post"], detail=False)
    def move_to_front(self, request):
        return Response({"count": upload_queue.move_to_front(self._selected(request))})

    @extend_schema(request=QueueActionSerializer)
    @action(methods=["post"], detail=False)
    def clear(self, request):
        return Response({"count": upload_queue.clear(self._selected(request))})
