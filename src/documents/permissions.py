from paperless.access.policy import is_system_admin
from django.conf import settings
from django.contrib.auth.models import Group
from django.contrib.auth.models import Permission
from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q
from django.db.models import QuerySet
from guardian.core import ObjectPermissionChecker
from guardian.models import GroupObjectPermission
from guardian.shortcuts import assign_perm
from guardian.shortcuts import get_objects_for_user
from guardian.shortcuts import get_users_with_perms
from guardian.shortcuts import remove_perm
from rest_framework.permissions import BasePermission
from rest_framework.permissions import DjangoObjectPermissions

from documents.models import Document


class PaperlessObjectPermissions(DjangoObjectPermissions):
    """
    A permissions backend that checks for object-level permissions
    or for ownership.
    """

    perms_map = {
        "GET": ["%(app_label)s.view_%(model_name)s"],
        "OPTIONS": ["%(app_label)s.view_%(model_name)s"],
        "HEAD": ["%(app_label)s.view_%(model_name)s"],
        "POST": ["%(app_label)s.add_%(model_name)s"],
        "PUT": ["%(app_label)s.change_%(model_name)s"],
        "PATCH": ["%(app_label)s.change_%(model_name)s"],
        "DELETE": ["%(app_label)s.delete_%(model_name)s"],
    }

    def has_object_permission(self, request, view, obj):
        if hasattr(obj, "owner") and obj.owner is not None:
            if request.user == obj.owner:
                return True
            else:
                return super().has_object_permission(request, view, obj)
        else:
            return True  # no owner


class PaperlessAdminPermissions(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_staff


def get_groups_with_only_permission(obj, codename):
    ctype = ContentType.objects.get_for_model(obj)
    permission = Permission.objects.get(content_type=ctype, codename=codename)
    group_object_perm_group_ids = (
        GroupObjectPermission.objects.filter(
            object_pk=obj.pk,
            content_type=ctype,
        )
        .filter(permission=permission)
        .values_list("group_id")
    )
    return Group.objects.filter(id__in=group_object_perm_group_ids).distinct()


def set_permissions_for_object(permissions: dict, object, *, merge: bool = False):
    """
    Set permissions for an object. The permissions are given as a mapping of actions
    to a dict of user / group id lists, e.g.
    {"view": {"users": [1], "groups": [2]}, "change": {"users": [], "groups": []}}.

    If merge is True, the permissions are merged with the existing permissions and
    no users or groups are removed. If False, the permissions are set to exactly
    the given list of users and groups.
    """

    audit_changes = {}

    for action, entry in permissions.items():
        permission = f"{action}_{object.__class__.__name__.lower()}"
        if "users" in entry:
            # users
            users_to_add = User.objects.filter(id__in=entry["users"])
            users_to_remove = (
                get_users_with_perms(
                    object,
                    only_with_perms_in=[permission],
                    with_group_users=False,
                )
                if not merge
                else User.objects.none()
            )
            if users_to_add.exists() and users_to_remove.exists():
                users_to_remove = users_to_remove.exclude(id__in=users_to_add)

            # Collect audit data before applying changes
            if settings.AUDIT_LOG_ENABLED:
                granted = list(users_to_add.values_list("username", flat=True))
                revoked = list(users_to_remove.values_list("username", flat=True)) if users_to_remove.exists() else []
                if granted or revoked:
                    audit_changes[f"object_perm_{action}_users"] = {
                        "type": "permission",
                        "action": action,
                        "granted": granted,
                        "revoked": revoked,
                    }

            if users_to_remove.exists():
                for user in users_to_remove:
                    remove_perm(permission, user, object)
            if users_to_add.exists():
                for user in users_to_add:
                    assign_perm(permission, user, object)
                    if action == "change":
                        # change gives view too
                        assign_perm(
                            f"view_{object.__class__.__name__.lower()}",
                            user,
                            object,
                        )
                    if action == "delete":
                        # delete gives view and change too
                        assign_perm(
                            f"view_{object.__class__.__name__.lower()}",
                            user,
                            object,
                        )
                        assign_perm(
                            f"change_{object.__class__.__name__.lower()}",
                            user,
                            object,
                        )
        if "groups" in entry:
            # groups
            groups_to_add = Group.objects.filter(id__in=entry["groups"])
            groups_to_remove = (
                get_groups_with_only_permission(
                    object,
                    permission,
                )
                if not merge
                else Group.objects.none()
            )
            if groups_to_add.exists() and groups_to_remove.exists():
                groups_to_remove = groups_to_remove.exclude(id__in=groups_to_add)

            # Collect audit data before applying changes
            if settings.AUDIT_LOG_ENABLED:
                granted = list(groups_to_add.values_list("name", flat=True))
                revoked = list(groups_to_remove.values_list("name", flat=True)) if groups_to_remove.exists() else []
                if granted or revoked:
                    audit_changes[f"object_perm_{action}_groups"] = {
                        "type": "permission",
                        "action": action,
                        "granted": granted,
                        "revoked": revoked,
                    }

            if groups_to_remove.exists():
                for group in groups_to_remove:
                    remove_perm(permission, group, object)
            if groups_to_add.exists():
                for group in groups_to_add:
                    assign_perm(permission, group, object)
                    if action == "change":
                        # change gives view too
                        assign_perm(
                            f"view_{object.__class__.__name__.lower()}",
                            group,
                            object,
                        )
                    if action == "delete":
                        # delete gives view and change too
                        assign_perm(
                            f"view_{object.__class__.__name__.lower()}",
                            group,
                            object,
                        )
                        assign_perm(
                            f"change_{object.__class__.__name__.lower()}",
                            group,
                            object,
                        )

    # Log all permission changes as a single audit entry on the target object
    if settings.AUDIT_LOG_ENABLED and audit_changes:
        from auditlog.models import LogEntry

        LogEntry.objects.log_create(
            instance=object,
            changes=audit_changes,
            action=LogEntry.Action.UPDATE,
        )


def get_document_count_filter_for_user(user, relation: str = "documents"):
    """
    Return the Q object used to filter document counts for the given user.

    ``relation`` is the reverse accessor to count over, which lets the same
    visibility rules be reused for relations other than the default
    ``documents`` one (e.g. ``sent_documents`` / ``received_documents``).
    """

    if user is None or not getattr(user, "is_authenticated", False):
        return Q(
            **{
                f"{relation}__deleted_at__isnull": True,
                f"{relation}__owner__isnull": True,
            },
        )
    if is_system_admin(user):
        return Q(**{f"{relation}__deleted_at__isnull": True})
    return Q(
        **{
            f"{relation}__deleted_at__isnull": True,
            f"{relation}__id__in": get_objects_for_user_owner_aware(
                user,
                "documents.view_document",
                Document,
            ).values_list("id", flat=True),
        },
    )


def get_objects_for_user_owner_aware(user, perms, Model) -> QuerySet:
    if is_system_admin(user):
        return Model.objects.all()
    objects_owned = Model.objects.filter(owner=user)
    objects_unowned = Model.objects.filter(owner__isnull=True)
    objects_with_perms = get_objects_for_user(
        user=user,
        perms=perms,
        klass=Model,
        accept_global_perms=False,
    )
    return objects_owned | objects_unowned | objects_with_perms


def has_perms_owner_aware(user, perms, obj):
    if is_system_admin(user):
        return True
    checker = ObjectPermissionChecker(user)
    return obj.owner is None or obj.owner == user or checker.has_perm(perms, obj)


def undeletable_documents(user, documents) -> list:
    """
    Those of the documents (a queryset) the user may not delete. The global
    permission allows deleting any document the user can view; without it, a
    document must be the user's own or be shared for deletion.
    """
    if is_system_admin(user):
        return []
    permission = (
        "view_document"
        if user.has_perm("documents.delete_document")
        else "delete_document"
    )
    others = documents.exclude(owner=user).exclude(owner=None).select_related("owner")
    return [
        document
        for document in others
        if not has_perms_owner_aware(user, permission, document)
    ]


class ViewDocumentsPermissions(BasePermission):
    """
    Permissions class that checks for model permissions for only viewing Documents.
    """

    perms_map = {
        "OPTIONS": ["documents.view_document"],
        "GET": ["documents.view_document"],
        "POST": ["documents.view_document"],
    }

    def has_permission(self, request, view):
        if not request.user or (not request.user.is_authenticated):  # pragma: no cover
            return False

        return request.user.has_perms(self.perms_map.get(request.method, []))


class PaperlessNotePermissions(BasePermission):
    """
    Permissions class that checks for model permissions for Notes.
    """

    perms_map = {
        "OPTIONS": ["documents.view_note"],
        "GET": ["documents.view_note"],
        "POST": ["documents.add_note"],
        "DELETE": ["documents.delete_note"],
    }

    def has_permission(self, request, view):
        if not request.user or (not request.user.is_authenticated):  # pragma: no cover
            return False

        perms = self.perms_map[request.method]

        return request.user.has_perms(perms)


class AcknowledgeTasksPermissions(BasePermission):
    """
    Permissions class that checks for model permissions for acknowledging tasks.
    """

    perms_map = {
        "POST": ["documents.change_paperlesstask"],
    }

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:  # pragma: no cover
            return False

        perms = self.perms_map.get(request.method, [])

        return request.user.has_perms(perms)
