import shutil
from unittest import mock

import pytest

from documents import routing
from documents.data_models import ConsumableDocument
from documents.data_models import DocumentMetadataOverrides
from documents.data_models import DocumentSource
from documents.folder_views import SharedMetadataSerializer
from paperless_tesseract.parsers import RasterisedDocumentParser


@pytest.fixture
def scan(tmp_path):
    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF-1.4\n")
    return path


class TestSkipOcr:
    def test_waits_in_the_fast_queue(self, scan):
        doc = ConsumableDocument(source=DocumentSource.ApiUpload, original_file=scan)
        chosen = DocumentMetadataOverrides(skip_ocr=True)
        assert routing.queue_for(doc, chosen) == routing.FAST
        assert routing.route(routing.CONSUME_TASK, (doc, chosen), {}, {}) == {
            "queue": routing.FAST,
        }

    def test_kept_by_updates(self):
        first = DocumentMetadataOverrides(skip_ocr=True)
        assert first.update(DocumentMetadataOverrides()).skip_ocr

    def test_stored_with_the_import(self):
        serializer = SharedMetadataSerializer(data={"skip_ocr": True})
        assert serializer.is_valid()
        assert serializer.validated_data == {"skip_ocr": True}

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        ("text", "stored"),
        [("A letter about the annual supplies of the office.", True), (None, False)],
    )
    def test_no_recognition(self, scan, text, stored):
        parser = RasterisedDocumentParser(None)
        parser.skip_ocr = True
        try:
            with (
                mock.patch.object(parser, "extract_text", return_value=text),
                mock.patch("ocrmypdf.ocr") as ocr,
            ):
                parser.parse(scan, "application/pdf")
                assert parser.text == (text if stored else "")
                parser.parse(scan.with_suffix(".png"), "image/png")
                assert parser.text == ""
            ocr.assert_not_called()
            assert parser.archive_path is None
        finally:
            shutil.rmtree(parser.tempdir, ignore_errors=True)
