"""
What can go wrong with folders, with codes the web UI translates.

Every refusal has the form {"code": "name_conflict", "detail": "...", ...}. The
codes are part of the API (docs/api.md): add new ones, don't rename old ones.
"""

from __future__ import annotations

from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import APIException

MESSAGES = {
    # code: (HTTP status, message)
    "folder_not_found": (404, _("The folder does not exist.")),
    "document_not_found": (404, _("The document does not exist.")),
    "destination_not_found": (404, _("The destination folder does not exist.")),
    "destination_required": (400, _("Choose where the files go first.")),
    "destination_segments_missing": (
        409,
        _("Some folders of the path do not exist. Confirm that they be created."),
    ),
    "permission_denied": (403, _("You do not have permission to do this.")),
    "documents_not_deletable": (
        403,
        _("The folder holds documents you may not delete. Nothing was deleted."),
    ),
    "into_itself": (400, _("A folder cannot be moved into itself.")),
    "already_there": (400, _("It is already there.")),
    "too_deep": (400, _("Maximum nesting depth exceeded.")),
    "name_conflict": (409, _("Something of this name already exists there.")),
    "nothing_selected": (400, _("Nothing was selected.")),
    "not_undoable": (409, _("This can no longer be undone.")),
    "changed_since": (409, _("It was changed in the meantime.")),
    "copy_failed": (500, _("The copy could not be made.")),
    "purge_failed": (500, _("Not everything could be deleted.")),
    "import_wrong_state": (409, _("This is not possible at this stage.")),
    "import_nothing_to_do": (400, _("There is no file to import.")),
    "import_too_many_files": (400, _("There are too many files.")),
    "import_too_large": (400, _("The files are too large in total.")),
    "upload_not_found": (404, _("The upload does not exist.")),
    "upload_incomplete": (409, _("The file has not been uploaded completely.")),
    "not_an_archive": (400, _("The file is not a ZIP archive.")),
}


class FolderError(APIException):
    """Raised by the services, turned into a response by REST framework."""

    def __init__(self, code: str, message=None, **extra) -> None:
        status, default = MESSAGES.get(code, (400, code))
        self.status_code = status
        self.code = code
        self.message = str(message or default)
        self.extra = extra
        super().__init__(self.message, code)
        # Set directly: APIException would turn every number into text.
        self.detail = {"code": code, "detail": self.message, **extra}

    def __str__(self) -> str:
        return self.message
