import shutil
from unittest import mock

import httpx
import pikepdf
import pytest

from documents.page_size import capped_dpi
from documents.page_size import largest_page_inches
from documents.parsers import ParseError
from documents.parsers import make_thumbnail_from_pdf
from paperless_tika.parsers import TikaDocumentParser


def pdf_with_pages(path, *sizes):
    with pikepdf.new() as pdf:
        for width, height in sizes:
            pdf.add_blank_page(page_size=(width * 72, height * 72))
        pdf.save(path)
    return path


class TestPageSize:
    def test_largest_page(self, tmp_path):
        pdf = pdf_with_pages(tmp_path / "a.pdf", (8.27, 11.69), (46, 69))
        assert largest_page_inches(pdf) == pytest.approx((46, 69))
        assert largest_page_inches(pdf, first_only=True) == pytest.approx((8.27, 11.69))

    def test_unreadable(self, tmp_path):
        (tmp_path / "a.pdf").write_text("no pdf")
        assert largest_page_inches(tmp_path / "a.pdf") is None

    @pytest.mark.parametrize(
        ("size", "dpi"),
        [((8.27, 11.69), 300), ((11.69, 16.54), 300), ((46, 69), 79), (None, 300)],
    )
    def test_capped_dpi(self, size, dpi):
        assert capped_dpi(size, 300, 20_000_000) == dpi

    def test_thumbnail_of_a_huge_page_is_rendered_small(self, tmp_path):
        pdf = pdf_with_pages(tmp_path / "a.pdf", (46, 69))
        with mock.patch("documents.parsers.run_convert") as convert:
            make_thumbnail_from_pdf(pdf, tmp_path)
        assert convert.call_args.kwargs["density"] == 22


def gotenberg_error(status):
    request = httpx.Request("POST", "http://gotenberg")
    cause = httpx.HTTPStatusError(
        "no",
        request=request,
        response=httpx.Response(status, request=request),
    )
    error = ParseError("conversion failed")
    error.__cause__ = cause
    return error


@pytest.mark.django_db
class TestHungOfficeConversion:
    @pytest.mark.parametrize(
        ("status", "seconds", "hung"),
        [(503, 300, True), (503, 2, False), (500, 300, False)],
    )
    def test_hung(self, status, seconds, hung, settings):
        settings.OFFICE_CONVERSION_HUNG_AFTER = 270
        parser = TikaDocumentParser(None)
        error = gotenberg_error(status)
        error.seconds = seconds
        try:
            assert parser.hung(error) is hung
        finally:
            shutil.rmtree(parser.tempdir, ignore_errors=True)

    @pytest.mark.parametrize("hung", [True, False])
    def test_stored_with_text_only_when_hung(self, hung, settings, tmp_path):
        settings.OFFICE_CONVERSION_LOCK = tmp_path / "lock"
        settings.OFFICE_CONVERSION_HUNG_AFTER = 0 if hung else 270
        parsed = mock.Mock(content="the text", created=None)
        parser = TikaDocumentParser(None)
        with (
            mock.patch("paperless_tika.parsers.TikaClient") as tika,
            mock.patch.object(
                parser,
                "convert_to_pdf",
                side_effect=gotenberg_error(503),
            ),
        ):
            client = tika.return_value.__enter__.return_value
            client.tika.as_text.from_file.return_value = parsed
            try:
                if not hung:
                    with pytest.raises(ParseError):
                        parser.parse(tmp_path / "a.doc", "application/msword")
                    return
                parser.parse(tmp_path / "a.doc", "application/msword")
                assert parser.text == "the text"
                assert parser.archive_path is None
                thumbnail = parser.get_thumbnail(
                    tmp_path / "a.doc",
                    "application/msword",
                )
                assert thumbnail.is_file()
            finally:
                shutil.rmtree(parser.tempdir, ignore_errors=True)
