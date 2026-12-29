"""
The API for folders and for importing ZIP archives and folders.

What the requests do is in documents/folder_operations.py and
documents/folder_import.py; refusals are FolderErrors, see folder_errors.py.
"""

from __future__ import annotations

import logging

import pathvalidate
from django.core.cache import cache
from django.db.models import Count
from django.db.models import Q
from django.db.models.functions import Lower
from django.http import HttpResponse
from django.utils.encoding import iri_to_uri
from django.utils.http import content_disposition_header
from drf_spectacular.utils import OpenApiParameter
from drf_spectacular.utils import OpenApiTypes
from drf_spectacular.utils import extend_schema
from drf_spectacular.utils import extend_schema_view
from rest_framework import serializers
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet
from rest_framework.viewsets import ModelViewSet

from documents import folder_import
from documents import folder_operations
from documents import upload_sessions
from documents.folder_errors import FolderError
from documents.folder_names import MAX_NAME_LENGTH
from documents.folder_names import split_path_label
from documents.folders import label_of
from documents.folders import resolve_path
from documents.folders import search_folders
from documents.folders import trails
from documents.folders import visible_documents
from documents.folders import visible_folder
from documents.folders import visible_folders
from documents.folders import with_totals
from documents.models import Correspondent
from documents.models import Document
from documents.models import DocumentClassification
from documents.models import DocumentType
from documents.models import Folder
from documents.models import FolderImport
from documents.models import FolderImportItem
from documents.models import FolderOperation
from documents.models import StoragePath
from documents.models import Tag
from documents.permissions import get_objects_for_user_owner_aware
from documents.serialisers import FolderSerializer
from paperless.access.policy import is_system_admin
from paperless.views import StandardPagination

logger = logging.getLogger("paperless.folders")

# Folders or documents named in one request.
MAX_SELECTION = 10_000
# Ids in a query string.
MAX_LOOKUP = 500


def _id_or_none(value: str | None) -> int | None:
    """An id in the query string; nothing and "root" mean the top level."""
    if value in (None, "", "root", "null"):
        return None
    try:
        return int(value)
    except ValueError as e:
        raise FolderError("folder_not_found") from e


class _Selection(serializers.Serializer):
    folders = serializers.ListField(
        child=serializers.IntegerField(),
        default=list,
        max_length=MAX_SELECTION,
    )
    documents = serializers.ListField(
        child=serializers.IntegerField(),
        default=list,
        max_length=MAX_SELECTION,
    )
    # Must be given: leaving it out by mistake must not move things to the top.
    destination = serializers.IntegerField(allow_null=True)


class MoveSerializer(_Selection):
    on_conflict = serializers.ChoiceField(
        choices=FolderImport.Conflict.choices,
        required=False,
    )


class CopySerializer(_Selection):
    pass


class ResolvePathSerializer(serializers.Serializer):
    parent = serializers.IntegerField(allow_null=True, default=None)
    path = serializers.CharField(max_length=10_000)


class TrashActionSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=["restore", "empty"])
    # Without it, "empty" means the whole trash.
    folders = serializers.ListField(
        child=serializers.IntegerField(),
        required=False,
        max_length=MAX_SELECTION,
    )
    destination = serializers.IntegerField(required=False)

    def validate(self, attrs):
        if attrs["action"] == "restore" and not attrs.get("folders"):
            raise FolderError("nothing_selected")
        return attrs


class FolderOperationSerializer(serializers.ModelSerializer):
    can_undo = serializers.SerializerMethodField()

    class Meta:
        model = FolderOperation
        fields = (
            "id",
            "kind",
            "status",
            "user",
            "username",
            "created",
            "source",
            "destination",
            "summary",
            "undone_at",
            "can_undo",
        )

    def get_can_undo(self, operation) -> bool:
        return folder_operations.can_undo(self.context["request"].user, operation)


def _fill_sizes_if_needed(rows: list[dict]) -> None:
    """Older documents have no size yet: have them looked up, once in a while."""
    if all(row["size_complete"] for row in rows):
        return
    try:
        if cache.add("folders:filling-sizes", 1, 600):
            from documents.tasks import fill_document_sizes

            fill_document_sizes.delay()
    except Exception as e:
        # The daily upkeep does it too; looking at folders must not fail.
        logger.warning(f"Could not have the document sizes looked up: {e}")


@extend_schema_view(
    partial_update=extend_schema(description="Rename a folder, or move it."),
)
class FolderViewSet(ModelViewSet):
    """
    The folder tree. `GET /api/folders/` lists every folder the user can see,
    each with its parent. Large trees are better read level by level with
    `children/`.

    Deleting a folder moves it to the trash with its subfolders and all
    documents in them. It is refused as a whole when the user may not delete
    one of the documents.
    """

    model = Folder
    # Narrowed per user in get_queryset; named here for the API schema.
    queryset = Folder.objects.all()
    serializer_class = FolderSerializer
    permission_classes = (IsAuthenticated,)
    pagination_class = None

    def get_queryset(self):
        user = self.request.user
        visible_docs = visible_documents(user).values("pk")
        return (
            visible_folders(user)
            .annotate(
                document_count=Count(
                    "documents",
                    filter=Q(documents__in=visible_docs),
                    distinct=True,
                ),
            )
            .order_by(Lower("name"))
        )

    # ── One folder ───────────────────────────────────────────────────────────

    def retrieve(self, request, *args, **kwargs):
        """A folder with its numbers and the way to it."""
        folder = visible_folder(request.user, _id_or_none(kwargs["pk"]))
        if folder is None:
            raise FolderError("folder_not_found")
        row = with_totals(request.user, [folder], folder)[0]
        _fill_sizes_if_needed([row])
        return Response({**row, "path": trails([folder])[folder.pk]})

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        parent = serializer.validated_data.get("parent")
        folder = folder_operations.create_folder(
            request.user,
            serializer.validated_data["name"],
            parent.pk if parent else None,
        )
        return Response(
            self.get_serializer(folder).data,
            status=status.HTTP_201_CREATED,
        )

    def perform_update(self, serializer):
        """Checked by the serializer, done by the same code as everywhere."""
        user = self.request.user
        folder, data = serializer.instance, serializer.validated_data
        if "parent" in data and data["parent"] != folder.parent:
            parent = data["parent"]
            _, outcome = folder_operations.move(
                user,
                folder_ids=[folder.pk],
                destination_id=parent.pk if parent else None,
            )
            if outcome.failed:
                raise FolderError(outcome.failed[0]["code"])
        if "name" in data:
            folder_operations.rename_folder(user, folder.pk, data["name"])
        folder.refresh_from_db()

    def perform_destroy(self, instance):
        folder_operations.trash_folder(self.request.user, instance)

    # ── Looking around ───────────────────────────────────────────────────────

    @extend_schema(
        parameters=[
            OpenApiParameter("parent", OpenApiTypes.STR),
            OpenApiParameter("page", OpenApiTypes.INT),
            OpenApiParameter("page_size", OpenApiTypes.INT),
        ],
        responses=OpenApiTypes.OBJECT,
    )
    @action(detail=False)
    def children(self, request):
        """
        The folders directly in `parent` (nothing for the top level), with the
        number of documents and the size of each, subfolders included.
        """
        user = request.user
        visible = visible_folders(user)
        parent_id = _id_or_none(request.query_params.get("parent"))
        parent = visible.filter(pk=parent_id).first() if parent_id else None
        if parent_id and parent is None:
            raise FolderError("folder_not_found")
        queryset = visible.filter(parent=parent).order_by(Lower("name"), "pk")
        paginator = _ChildrenPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        rows = with_totals(user, page, parent, visible)
        _fill_sizes_if_needed(rows)
        return Response(
            {
                "count": paginator.page.paginator.count,
                "has_more": paginator.page.has_next(),
                "parent": parent.pk if parent else None,
                "results": rows,
            },
        )

    @extend_schema(
        parameters=[
            OpenApiParameter("query", OpenApiTypes.STR, required=True),
            OpenApiParameter("under", OpenApiTypes.STR),
            OpenApiParameter("limit", OpenApiTypes.INT),
        ],
        responses=OpenApiTypes.OBJECT,
    )
    @action(detail=False)
    def search(self, request):
        """Folders by name, anywhere or below `under`, each with its path."""
        params = request.query_params
        under = visible_folder(request.user, _id_or_none(params.get("under")))
        try:
            limit = min(max(int(params.get("limit", 50)), 1), 200)
        except ValueError:
            limit = 50
        found = search_folders(request.user, params.get("query", ""), under, limit)
        ways = trails(found)
        return Response(
            {
                "results": [
                    {
                        "id": folder.pk,
                        "name": folder.name,
                        "parent": folder.parent_id,
                        "depth": folder.depth,
                        "path": ways[folder.pk],
                    }
                    for folder in found
                ],
            },
        )

    @extend_schema(
        parameters=[OpenApiParameter("ids", OpenApiTypes.STR, required=True)],
        responses=OpenApiTypes.OBJECT,
    )
    @action(detail=False)
    def paths(self, request):
        """
        The way to each of the folders `ids=4,17`. Those that do not exist, or
        that the user can't see, are left out.
        """
        try:
            ids = [
                int(pk) for pk in request.query_params.get("ids", "").split(",") if pk
            ]
        except ValueError as e:
            raise FolderError("folder_not_found") from e
        folders = visible_folders(request.user).filter(pk__in=ids[:MAX_LOOKUP])
        return Response(trails(folders))

    @extend_schema(request=ResolvePathSerializer, responses=OpenApiTypes.OBJECT)
    @action(methods=["post"], detail=False)
    def resolve_path(self, request):
        """
        Follows a path such as "Documents > Contracts > 2024" and tells which of
        its folders exist. Nothing is created.
        """
        serializer = ResolvePathSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        parent = visible_folder(
            request.user,
            data["parent"],
            code="destination_not_found",
        )
        names = [
            folder_operations.checked_name(name)
            for name in split_path_label(data["path"])
        ]
        if len(names) + (parent.depth if parent else 0) > Folder.MAX_NESTING_DEPTH:
            raise FolderError("too_deep")
        segments = resolve_path(request.user, parent, names)
        return Response(
            {
                "segments": segments,
                "missing": sum(1 for s in segments if s["id"] is None),
            },
        )

    # ── Changing ─────────────────────────────────────────────────────────────

    @extend_schema(request=MoveSerializer, responses=OpenApiTypes.OBJECT)
    @action(methods=["post"], detail=False)
    def move(self, request):
        """
        Moves folders and documents. If a name is taken and `on_conflict` is not
        given, nothing is moved and the answer is 409 with the `conflicts`.
        """
        serializer = MoveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        operation, outcome = folder_operations.move(
            request.user,
            folder_ids=data["folders"],
            document_ids=data["documents"],
            destination_id=data["destination"],
            on_conflict=data.get("on_conflict"),
        )
        return Response(
            {"operation": operation.pk if operation else None, **outcome.summary()},
        )

    @extend_schema(request=CopySerializer, responses=FolderOperationSerializer)
    @action(methods=["post"], detail=False)
    def copy(self, request):
        """
        Starts copying folders (with everything in them) and documents. Follow
        the returned operation to see how far it is.
        """
        serializer = CopySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        operation = folder_operations.start_copy(
            request.user,
            folder_ids=data["folders"],
            document_ids=data["documents"],
            destination_id=data["destination"],
        )
        return Response(
            self._operation(operation),
            status=status.HTTP_202_ACCEPTED,
        )

    # ── The trash ────────────────────────────────────────────────────────────

    @extend_schema(
        methods=["get"],
        responses=OpenApiTypes.OBJECT,
    )
    @extend_schema(
        methods=["post"],
        request=TrashActionSerializer,
        responses=OpenApiTypes.OBJECT,
    )
    @action(methods=["get", "post"], detail=False)
    def trash(self, request):
        """
        The folders in the trash, each standing for what was deleted with it.
        `restore` brings them back, `empty` deletes them for good.
        """
        if request.method == "GET":
            return self._list_trash(request)
        serializer = TrashActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = request.user
        folders = data.get("folders")
        if folders is None:
            folders = list(
                folder_operations.trashed_folders(user).values_list("pk", flat=True),
            )
        done, failed = [], []
        for pk in folders:
            try:
                if data["action"] == "restore":
                    folder, result = folder_operations.restore_folder(
                        user,
                        pk,
                        destination_id=data.get("destination"),
                    )
                    result["path"] = label_of(folder)
                else:
                    result = folder_operations.purge_folder(
                        user,
                        folder_operations.trashed_folder(user, pk),
                    )
                done.append({"id": pk, **result})
            except FolderError as e:
                if len(folders) == 1:
                    raise
                failed.append({"id": pk, **e.detail})
        return Response({"results": done, "failed": failed})

    def _list_trash(self, request):
        paginator = StandardPagination()
        page = paginator.paginate_queryset(
            folder_operations.trashed_folders(request.user),
            request,
            view=self,
        )
        ids = [folder.trash_id for folder in page]
        folder_counts = dict(
            Folder.all_objects.filter(trash_id__in=ids)
            .order_by()
            .values_list("trash_id")
            .annotate(n=Count("pk")),
        )
        document_counts = dict(
            Document.deleted_objects.filter(
                folder__trash_id__in=ids,
                transaction_id__in=ids,
            )
            .order_by()
            .values_list("transaction_id")
            .annotate(n=Count("pk")),
        )
        ways = trails(page)
        results = [
            {
                "id": folder.pk,
                "name": folder.name,
                "path": ways[folder.pk],
                "deleted_at": folder.deleted_at,
                "deleted_by": folder.deleted_by.username if folder.deleted_by else None,
                "folders": folder_counts.get(folder.trash_id, 1) - 1,
                "documents": document_counts.get(folder.trash_id, 0),
            }
            for folder in page
        ]
        return Response({"count": paginator.page.paginator.count, "results": results})

    # ── What was done ────────────────────────────────────────────────────────

    def _operation(self, operation):
        return FolderOperationSerializer(
            operation,
            context=self.get_serializer_context(),
        ).data

    def _operations(self):
        user = self.request.user
        queryset = FolderOperation.objects.all()
        if not is_system_admin(user) and not user.has_perm("auditlog.view_logentry"):
            queryset = queryset.filter(user=user)
        return queryset

    @extend_schema(
        parameters=[OpenApiParameter("kind", OpenApiTypes.STR)],
        responses=FolderOperationSerializer(many=True),
    )
    @action(detail=False)
    def operations(self, request):
        """
        The log of folder operations: the user's own, or everybody's for those
        who may read the audit log.
        """
        queryset = self._operations()
        if kind := request.query_params.get("kind"):
            queryset = queryset.filter(kind=kind)
        paginator = StandardPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return Response(
            {
                "count": paginator.page.paginator.count,
                "results": [self._operation(operation) for operation in page],
            },
        )

    def _find_operation(self, operation_id):
        operation = self._operations().filter(pk=operation_id).first()
        if operation is None:
            raise FolderError("folder_not_found")
        return operation

    @extend_schema(responses=FolderOperationSerializer)
    @action(detail=False, url_path=r"operations/(?P<operation_id>\d+)")
    def operation(self, request, operation_id):
        return Response(self._operation(self._find_operation(operation_id)))

    @extend_schema(request=None, responses=OpenApiTypes.OBJECT)
    @action(
        methods=["post"],
        detail=False,
        url_path=r"operations/(?P<operation_id>\d+)/undo",
    )
    def undo(self, request, operation_id):
        """Takes a move, a new name or a deletion back."""
        self._find_operation(operation_id)
        return Response(folder_operations.undo(request.user, int(operation_id)))


class _ChildrenPagination(StandardPagination):
    page_size = 200
    max_page_size = 1000


# ── Imports ──────────────────────────────────────────────────────────────────


class _DestinationSerializer(serializers.Serializer):
    destination = serializers.IntegerField(allow_null=True, required=False)
    # Names below the destination, e.g. ["Contracts", "2024"].
    segments = serializers.ListField(
        child=serializers.CharField(max_length=MAX_NAME_LENGTH),
        required=False,
        max_length=Folder.MAX_NESTING_DEPTH,
    )
    create_segments = serializers.BooleanField(required=False)


class _VisibleField(serializers.PrimaryKeyRelatedField):
    """Something the user may see and so may give to documents."""

    def __init__(self, model, **kwargs):
        self.model = model
        super().__init__(queryset=model.objects.all(), **kwargs)

    def get_queryset(self):
        return get_objects_for_user_owner_aware(
            self.context["request"].user,
            f"documents.view_{self.model._meta.model_name}",
            self.model,
        )


class SharedMetadataSerializer(serializers.Serializer):
    """What every file of the import gets, instead of being classified."""

    document_type = _VisibleField(DocumentType, allow_null=True, required=False)
    correspondent = _VisibleField(Correspondent, allow_null=True, required=False)
    storage_path = _VisibleField(StoragePath, allow_null=True, required=False)
    classification = _VisibleField(
        DocumentClassification,
        allow_null=True,
        required=False,
    )
    skip_ocr = serializers.BooleanField(required=False)
    created_on_upload = serializers.BooleanField(required=False)
    # One date for all of them.
    created = serializers.DateField(required=False, allow_null=True)
    # One query for all of them.
    tags = serializers.ListField(
        child=serializers.IntegerField(),
        required=False,
        max_length=100,
    )

    def validate_tags(self, tags):
        visible = get_objects_for_user_owner_aware(
            self.context["request"].user,
            "documents.view_tag",
            Tag,
        )
        if set(tags) - set(
            visible.filter(pk__in=tags).values_list("pk", flat=True),
        ):
            raise serializers.ValidationError("Unknown tag.")
        return list(dict.fromkeys(tags))

    def validate(self, attrs):
        # As stored in FolderImport.metadata.
        return {
            key: value.pk
            if hasattr(value, "pk")
            else value.isoformat()
            if hasattr(value, "isoformat")
            else value
            for key, value in attrs.items()
            if value
        }


class _OptionsSerializer(_DestinationSerializer):
    keep_root = serializers.BooleanField(required=False)
    include_junk = serializers.BooleanField(required=False)
    include_empty_folders = serializers.BooleanField(required=False)
    on_conflict = serializers.ChoiceField(
        choices=FolderImport.Conflict.choices,
        required=False,
    )
    keep_duplicates = serializers.BooleanField(required=False)
    metadata = SharedMetadataSerializer(required=False)


class CreateImportSerializer(_OptionsSerializer):
    """Either an uploaded archive or the list of a folder's files."""

    upload_session = serializers.RegexField(r"^[0-9a-f]{32}$", required=False)
    name = serializers.CharField(max_length=255, required=False)
    entries = serializers.ListField(child=serializers.DictField(), required=False)

    def validate_entries(self, entries):
        # Checked by hand: a serializer per file takes seconds for a big folder.
        result = []
        for entry in entries:
            path, size = entry.get("path"), entry.get("size")
            if (
                not isinstance(path, str)
                or not path
                or len(path) > 4096
                or not isinstance(size, int)
                or size < 0
            ):
                raise serializers.ValidationError("Invalid entry.")
            result.append({"path": path, "size": size})
        return result

    def validate(self, attrs):
        if "destination" not in attrs:
            raise FolderError("destination_required")
        if ("upload_session" in attrs) == ("entries" in attrs):
            raise serializers.ValidationError(
                "Give either an upload session or the entries of a folder.",
            )
        if "entries" in attrs and not attrs.get("name"):
            raise serializers.ValidationError({"name": ["This field is required."]})
        return attrs


class ItemChoiceSerializer(serializers.Serializer):
    """What becomes of some files; leave out what is not to change."""

    items = serializers.ListField(
        child=serializers.IntegerField(),
        min_length=1,
        max_length=MAX_SELECTION,
    )
    # Empty: as chosen for the whole import.
    resolution = serializers.ChoiceField(
        choices=FolderImport.Conflict.choices,
        allow_blank=True,
        required=False,
    )
    # A folder below the destination; null for the file's own place.
    mapped_to = serializers.ListField(
        child=serializers.CharField(max_length=MAX_NAME_LENGTH),
        allow_null=True,
        required=False,
        max_length=Folder.MAX_NESTING_DEPTH,
    )


class FolderImportSerializer(serializers.ModelSerializer):
    destination_path = serializers.SerializerMethodField()

    class Meta:
        model = FolderImport
        fields = (
            "id",
            "kind",
            "status",
            "source_name",
            "source_size",
            "destination",
            "destination_path",
            "new_segments",
            "create_segments",
            "classification_path",
            "keep_root",
            "include_junk",
            "include_empty_folders",
            "on_conflict",
            "keep_duplicates",
            "metadata",
            "created_folders",
            "files_total",
            "files_done",
            "bytes_total",
            "bytes_done",
            "current_file",
            "error_code",
            "error",
            "created",
            "started",
            "finished",
        )

    def get_destination_path(self, obj) -> list[dict]:
        """The existing part of the way there."""
        if obj.destination is None:
            return []
        return trails([obj.destination])[obj.destination_id]


_OPTIONS = (
    "keep_root",
    "include_junk",
    "include_empty_folders",
    "on_conflict",
    "keep_duplicates",
    "metadata",
)


@extend_schema_view(
    retrieve=extend_schema(responses=OpenApiTypes.OBJECT),
)
class FolderImportViewSet(GenericViewSet):
    """
    Importing a ZIP archive or a folder: create it, look at the `preview`,
    change the options with PATCH, then `commit`.
    """

    permission_classes = (IsAuthenticated,)
    serializer_class = FolderImportSerializer
    pagination_class = StandardPagination
    queryset = FolderImport.objects.all()
    lookup_value_regex = r"\d+"

    def get_queryset(self):
        return FolderImport.objects.filter(
            owner=self.request.user,
        ).select_related("destination")

    def _get(self, pk) -> FolderImport:
        return folder_import.own_import(self.request.user, int(pk))

    def _answer(self, instance: FolderImport, **more) -> Response:
        return Response({**self.get_serializer(instance).data, **more})

    @extend_schema(
        parameters=[OpenApiParameter("active", OpenApiTypes.BOOL)],
        responses=FolderImportSerializer(many=True),
    )
    def list(self, request):
        """The user's imports, the latest first."""
        queryset = self.get_queryset()
        if request.query_params.get("active") in ("true", "1"):
            queryset = queryset.filter(
                status__in=(
                    folder_import.Status.ANALYZING,
                    folder_import.Status.READY,
                    folder_import.Status.IMPORTING,
                    folder_import.Status.PROCESSING,
                    folder_import.Status.CANCELLING,
                ),
            )
        page = self.paginate_queryset(queryset)
        return Response(
            {
                "count": self.paginator.page.paginator.count,
                "results": self.get_serializer(page, many=True).data,
            },
        )

    def retrieve(self, request, pk):
        """How far it is, with the number of files in each state."""
        instance = self._get(pk)
        counts = dict(
            instance.items.order_by().values_list("status").annotate(n=Count("pk")),
        )
        return self._answer(instance, items=counts)

    @extend_schema(request=CreateImportSerializer, responses=FolderImportSerializer)
    def create(self, request):
        """
        Starts an import. `destination` must be given; null is the top level.
        Nothing is stored in the archive before `commit`.
        """
        if not request.user.has_perm("documents.add_document"):
            raise FolderError("permission_denied")
        serializer = CreateImportSerializer(
            data=request.data,
            context=self.get_serializer_context(),
        )
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        options = {key: data[key] for key in _OPTIONS if key in data}
        destination = {
            "destination_id": data["destination"],
            "segments": data.get("segments", []),
            "create_segments": data.get("create_segments", False),
        }
        if "entries" in data:
            instance = folder_import.create_folder_import(
                request.user,
                data["name"],
                data["entries"],
                options=options,
                **destination,
            )
        else:
            instance = self._from_session(request, data, options, destination)
        return Response(
            self.get_serializer(instance).data,
            status=status.HTTP_201_CREATED,
        )

    def _from_session(self, request, data, options, destination) -> FolderImport:
        from documents.views import new_upload_path

        try:
            session = upload_sessions.get_session(
                data["upload_session"],
                request.user.id,
            )
            if done := session.completed_task_id():
                # A retry after a lost response.
                return self._get(done.removeprefix("import-"))
            if upload_sessions.missing_chunks(session):
                raise FolderError("upload_incomplete")
            path = new_upload_path(session.filename)
            upload_sessions.claim_file(session, path)
        except upload_sessions.UploadError as e:
            if e.status == status.HTTP_404_NOT_FOUND:
                raise FolderError("upload_not_found") from e
            raise FolderError("upload_incomplete", e.message) from e
        try:
            instance = folder_import.create_zip_import(
                request.user,
                path,
                session.filename,
                options=options,
                **destination,
            )
        except Exception:
            # The destination is gone, say: put the file back, so that another
            # try does not mean sending gigabytes again.
            path.rename(session.data_path)
            raise
        upload_sessions.mark_completed(session, f"import-{instance.pk}")
        return instance

    @extend_schema(request=_OptionsSerializer, responses=FolderImportSerializer)
    def partial_update(self, request, pk):
        """Changes the destination or the options, as long as it isn't started."""
        serializer = _OptionsSerializer(
            data=request.data,
            context=self.get_serializer_context(),
        )
        serializer.is_valid(raise_exception=True)
        instance = folder_import.change(
            request.user,
            int(pk),
            dict(serializer.validated_data),
        )
        return self._answer(instance)

    @extend_schema(responses=OpenApiTypes.OBJECT)
    @action(detail=True)
    def preview(self, request, pk):
        """
        What importing it would do: the folders, and the totals. The files are
        listed by `files`.
        """
        instance = self._get(pk)
        plan = folder_import.ready_plan(instance, request.user)
        folders = sorted(
            (f for f in plan.folders.values() if f.path and (f.used or f.new)),
            key=lambda f: [name.casefold() for name in f.path],
        )
        return self._answer(
            instance,
            summary=plan.summary(),
            folders=[
                {
                    "path": list(folder.path),
                    "id": folder.folder.pk if folder.folder else None,
                    "new": folder.new,
                    "created": folder.new and folder.used,
                    "files": folder.files,
                    "size": folder.size,
                    "name_differs_by_case": folder.case_merged,
                }
                for folder in folders
            ],
        )

    @extend_schema(
        parameters=[
            OpenApiParameter("issue", OpenApiTypes.STR),
            OpenApiParameter("page", OpenApiTypes.INT),
            OpenApiParameter("page_size", OpenApiTypes.INT),
        ],
        responses=OpenApiTypes.OBJECT,
    )
    @action(detail=True)
    def files(self, request, pk):
        """
        The files and what happens to each. `issue=any` lists those that need a
        look, `issue=name_conflict` those with that one.
        """
        plan = folder_import.ready_plan(self._get(pk), request.user)
        issue = request.query_params.get("issue")
        files = [
            planned
            for planned in plan.files
            if not issue
            or (issue == "any" and (planned.issues or planned.skip))
            or issue == planned.skip
            or issue in planned.issues
        ]
        paginator = StandardPagination()
        page = paginator.paginate_queryset(files, request, view=self)
        return Response(
            {
                "count": len(files),
                "results": [
                    {
                        "id": planned.item.pk,
                        "source": planned.item.source_path,
                        "folder": list(planned.folder.path) if planned.folder else None,
                        "name": planned.name,
                        "original_name": planned.item.name,
                        "size": planned.item.size,
                        "imported": not planned.skip,
                        "skip_reason": planned.skip,
                        "issues": planned.issues,
                        "resolution": planned.item.resolution,
                        "mapped_to": planned.item.mapped_to,
                        "blocked": bool(planned.item.blocked),
                        "duplicate_of": planned.duplicate_of
                        if planned.duplicate_visible
                        else None,
                        "replaces": planned.replaces,
                    }
                    for planned in page
                ],
            },
        )

    @extend_schema(request=ItemChoiceSerializer, responses=OpenApiTypes.OBJECT)
    @action(methods=["post"], detail=True)
    def resolve(self, request, pk):
        """Decides about single files: skip, overwrite, rename, keep, or where."""
        serializer = ItemChoiceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        count = folder_import.choose(request.user, int(pk), data.pop("items"), **data)
        return Response({"count": count})

    @extend_schema(request=None, responses=FolderImportSerializer)
    @action(methods=["post"], detail=True)
    def commit(self, request, pk):
        """
        Carries it out. An archive is unpacked in the background. For a folder
        the answer lists the `uploads`: each file is now sent like any other
        document, with its `import_item`.
        """
        instance = folder_import.commit(request.user, int(pk))
        more = {}
        if instance.kind == FolderImport.Kind.FOLDER:
            more["uploads"] = [
                {"position": position, "import_item": item_id}
                for position, item_id in instance.items.filter(
                    status=FolderImportItem.Status.AWAITING,
                ).values_list("position", "pk")
            ]
        return self._answer(instance, **more)

    @extend_schema(request=None, responses=FolderImportSerializer)
    @action(methods=["post"], detail=True)
    def cancel(self, request, pk):
        """Stops it. What is stored already stays; see `rollback`."""
        return self._answer(folder_import.cancel(request.user, int(pk)))

    @extend_schema(request=None, responses=OpenApiTypes.OBJECT)
    @action(methods=["post"], detail=True)
    def rollback(self, request, pk):
        """Moves what it has added to the trash, and cancels the rest."""
        return Response(folder_import.rollback(request.user, int(pk)))

    @extend_schema(responses={(200, "text/csv"): OpenApiTypes.STR})
    @action(detail=True)
    def report(self, request, pk):
        """What became of every file, as a CSV table."""
        instance = self._get(pk)
        response = HttpResponse(
            folder_import.report(instance),
            content_type="text/csv; charset=utf-8",
        )
        name = pathvalidate.sanitize_filename(f"{instance.source_name}-report.csv")
        response["Content-Disposition"] = iri_to_uri(
            content_disposition_header(as_attachment=True, filename=name),
        )
        return response
