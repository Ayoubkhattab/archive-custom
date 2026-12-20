"""
Which parser reads a file.

The parser apps declare the types they handle. This adds what can be read
beyond those, so that as many files as possible end up in the search and the AI
index with their text: program sources, logs, JSON and the like as plain text,
and e-books, web pages, Outlook messages or drawings through Tika. Whatever is
left is kept without text (GenericDocumentParser): no file is refused for its
type.
"""

from __future__ import annotations

from pathlib import Path

import magic
from django.conf import settings

from documents.parsers import DocumentParser
from documents.parsers import get_parser_class_for_mime_type

_TEXT_TYPES = frozenset(
    {
        "application/json",
        "application/xml",
        "application/javascript",
        "application/x-javascript",
        "application/x-ndjson",
        "application/x-sh",
        "application/x-shellscript",
        "application/x-yaml",
        "application/yaml",
        "application/toml",
        "application/sql",
        "application/x-sql",
        "application/x-httpd-php",
        "application/x-perl",
        "application/x-tex",
        "application/x-subrip",
        "application/x-wine-extension-ini",
    },
)

# By extension, as the detected type is often just "Microsoft OLE2" or "ZIP".
TIKA_EXTENSIONS = frozenset(
    ".rtf .html .htm .xhtml .mht .mhtml .epub .fb2 .msg .chm .xps .dwg "
    ".docm .dot .dotx .dotm .wpd .wps .pub .one .pages "
    ".xlsm .xlsb .xlt .xltx .xltm .numbers "
    ".pps .pptm .pot .potx .potm .key "
    ".odf .ott .ots .otp .vsd .vsdx .mpp".split(),
)


def _is_text(mime_type: str, path: Path) -> bool:
    if mime_type.startswith("text/") or mime_type in _TEXT_TYPES:
        return True
    if mime_type.startswith(("image/", "audio/", "video/", "font/")):
        return False
    if mime_type.endswith(("+json", "+xml")):
        return True
    if mime_type == "application/octet-stream":
        return False
    try:
        encoding = magic.Magic(mime_encoding=True).from_file(str(path))
    except Exception:
        return False
    return encoding in {"us-ascii", "utf-8", "utf-16le", "utf-16be"}


def choose_parser(
    mime_type: str,
    path: Path,
    filename: str | None,
) -> type[DocumentParser] | None:
    """None only if files nothing can read are to be refused."""
    if parser := get_parser_class_for_mime_type(mime_type):
        return parser

    suffix = Path(filename or path).suffix.lower()
    if settings.TIKA_ENABLED and suffix in TIKA_EXTENSIONS:
        from paperless_tika.parsers import TikaTextParser

        return TikaTextParser
    if _is_text(mime_type, path):
        from paperless_text.parsers import TextDocumentParser

        return TextDocumentParser
    if settings.CONSUMER_STORE_UNSUPPORTED:
        from documents.generic_parser import GenericDocumentParser

        return GenericDocumentParser
    return None
