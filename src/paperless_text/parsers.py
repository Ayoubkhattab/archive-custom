import codecs
import re
from pathlib import Path

from django.conf import settings
from PIL import Image
from PIL import ImageDraw
from PIL import ImageFont

from documents.parsers import DocumentParser


# A log or database dump larger than this would choke the search index.
MAX_TEXT_BYTES = 20 * 1024 * 1024

_ARABIC = "\u0621-\u064a"
_ARABIC_PAIRS = re.compile(f"(?=[{_ARABIC}]{{2}})")
_MIXED_PAIRS = re.compile(f"(?=[A-Za-z][{_ARABIC}]|[{_ARABIC}][A-Za-z])")


def decode_text(raw: bytes) -> str:
    return _decode(raw).replace("\r\n", "\n").replace("\r", "\n")


def _decode(raw: bytes) -> str:
    """
    Text files do not say which encoding they are in. Older Arabic ones are in a
    Windows or DOS code page; read as UTF-8 they would be gibberish and could
    neither be searched nor used by the AI.
    """
    for bom, encoding in (
        (codecs.BOM_UTF8, "utf-8-sig"),
        (codecs.BOM_UTF32_LE, "utf-32"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
    ):
        if raw.startswith(bom):
            return raw.decode(encoding, errors="replace")

    text = raw.decode("utf-8", errors="replace")
    broken = text.count("\ufffd")
    if not broken:
        return text
    if broken * 20 < sum(1 for c in text if c > "\x7f"):
        # UTF-8 with a few damaged characters, or cut off in the middle of one.
        return text

    def arabic_score(candidate: str) -> int:
        # An accented letter of French or German read as Arabic stands alone
        # among Latin ones; Arabic letters stand together.
        return len(_ARABIC_PAIRS.findall(candidate)) - len(
            _MIXED_PAIRS.findall(candidate),
        )

    candidates = [raw.decode(page, errors="replace") for page in ("cp1256", "cp720")]
    best = max(candidates, key=arabic_score)
    return best if arabic_score(best) > 0 else raw.decode("cp1252", errors="replace")


class TextDocumentParser(DocumentParser):
    """
    This parser directly parses a text document (.txt, .md, or .csv)
    """

    logging_name = "paperless.parsing.text"

    def get_thumbnail(self, document_path: Path, mime_type, file_name=None) -> Path:
        # Avoid reading entire file into memory
        max_chars = 100_000
        file_size_limit = 50 * 1024 * 1024

        if document_path.stat().st_size > file_size_limit:
            text = "[File too large to preview]"
        else:
            with Path(document_path).open("rb") as f:
                text = decode_text(f.read(max_chars * 2))[:max_chars]

        img = Image.new("RGB", (500, 700), color="white")
        draw = ImageDraw.Draw(img)
        font = ImageFont.truetype(
            font=settings.THUMBNAIL_FONT_NAME,
            size=20,
            layout_engine=ImageFont.Layout.BASIC,
        )
        draw.multiline_text((5, 5), text, font=font, fill="black", spacing=4)

        out_path = self.tempdir / "thumb.webp"
        img.save(out_path, format="WEBP")

        return out_path

    def parse(self, document_path, mime_type, file_name=None):
        with Path(document_path).open("rb") as f:
            raw = f.read(MAX_TEXT_BYTES + 1)
        if len(raw) > MAX_TEXT_BYTES:
            self.log.warning(
                f"Only the first {MAX_TEXT_BYTES // 1024**2} MB of the text are read",
            )
            raw = raw[:MAX_TEXT_BYTES]
        # PostgreSQL cannot store NUL characters.
        self.text = decode_text(raw).replace("\0", " ")

    def get_settings(self):
        """
        This parser does not implement additional settings yet
        """
        return None
