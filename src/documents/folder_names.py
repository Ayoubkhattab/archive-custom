"""
What a folder may be called, and when two names are the same name.

Kept free of Django models: the migrations, the ZIP import and the API share
these rules. The web UI mirrors them in src-ui/src/app/utils/folder-names.ts.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import TYPE_CHECKING

from django.utils.translation import gettext_lazy as _

if TYPE_CHECKING:
    from collections.abc import Container
    from collections.abc import Iterable

MAX_NAME_LENGTH = 255

# Not possible in a file name on Windows, or on any system.
RESERVED_CHARACTERS = '/\\:*?"<>|'
_RESERVED = re.compile(r'[/\\:*?"<>|\x00-\x1f\x7f]')
_DEVICE_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"{device}{n}" for device in ("com", "lpt") for n in range(1, 10)},
)
# Invisible marks that change the reading direction: with them one name can be
# made to look like another.
_DIRECTION_MARKS = re.compile("[\u200e\u200f\u061c\u202a-\u202e\u2066-\u2069\ufeff]")


class InvalidNameError(ValueError):
    def __init__(self, code: str, message) -> None:
        super().__init__(str(message))
        self.code = code
        self.message = message


def normalize_name(name: str) -> str:
    """One spelling for what looks the same: NFC, single spaces, no marks."""
    name = unicodedata.normalize("NFC", _DIRECTION_MARKS.sub("", name))
    return " ".join(name.split())


def clean_name(name: str) -> str:
    """The normalized name, or InvalidNameError if a folder can't be called that."""
    name = normalize_name(name)
    if not name:
        raise InvalidNameError("name_empty", _("The name cannot be empty."))
    if _RESERVED.search(name):
        raise InvalidNameError(
            "name_reserved_characters",
            _('A name cannot contain any of / \\ : * ? " < > |'),
        )
    if name in (".", "..") or name.split(".")[0].casefold() in _DEVICE_NAMES:
        raise InvalidNameError("name_reserved", _("This name is reserved."))
    if name.endswith("."):
        raise InvalidNameError(
            "name_reserved",
            _("A name cannot end with a dot."),
        )
    if len(name) > MAX_NAME_LENGTH:
        raise InvalidNameError(
            "name_too_long",
            _("A name can have at most %(max)d characters.") % {"max": MAX_NAME_LENGTH},
        )
    return name


def name_key(name: str) -> str:
    """Equal for names a file system that ignores case would not keep apart."""
    return unicodedata.normalize("NFC", normalize_name(name).casefold())


def sibling_key(parent_id: int | None, owner_id: int | None, name: str) -> str:
    """
    Unique among the folders that are not in the trash: an owner has no two
    folders of the same name in one place. A hash because the name alone may be
    longer than what every database can index.
    """
    text = f"{parent_id or 0}/{owner_id or 0}/{name_key(name)}"
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def numbered_name(
    name: str,
    taken: Container[str],
    *,
    max_length: int = MAX_NAME_LENGTH,
    suffix: str = "",
) -> str:
    """
    `name`, or "name (2)", "name (3)"... until its key is not in `taken`.
    `suffix` is a file extension, which belongs behind the number.
    """
    candidate, number = name, 1
    while name_key(candidate + suffix) in taken:
        number += 1
        tail = f" ({number})"
        candidate = name[: max_length - len(tail)].rstrip() + tail
    return candidate


_SEPARATORS = re.compile(r"\s*[>/\\›»]\s*")


def split_path_label(path: str) -> list[str]:
    """The names in "Documents > Contracts > 2024" (or with slashes)."""
    return [part for part in _SEPARATORS.split(path.strip()) if part.strip()]


def path_label(names: Iterable[str]) -> str:
    return " > ".join(names)
