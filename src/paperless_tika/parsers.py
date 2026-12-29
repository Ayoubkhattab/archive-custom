import shutil
import time
from pathlib import Path

import httpx
from django.conf import settings
from django.utils import timezone
from filelock import FileLock
from gotenberg_client import GotenbergClient
from gotenberg_client.options import PdfAFormat
from tika_client import TikaClient

from documents.generic_parser import GenericDocumentParser
from documents.parsers import get_default_thumbnail
from documents.parsers import DocumentParser
from documents.parsers import ParseError
from documents.parsers import make_thumbnail_from_pdf
from documents.utils import copy_file_with_basic_stats
from paperless.config import OutputTypeConfig
from paperless.models import OutputTypeChoices


class TikaDocumentParser(DocumentParser):
    """
    This parser sends documents to a local tika server
    """

    logging_name = "paperless.parsing.tika"

    conversion_given_up = False

    def get_thumbnail(self, document_path, mime_type, file_name=None):
        if self.conversion_given_up:
            thumbnail = Path(self.tempdir) / "document.webp"
            copy_file_with_basic_stats(get_default_thumbnail(), thumbnail)
            return thumbnail

        if not self.archive_path:
            self.archive_path = self.convert_to_pdf(document_path, file_name)

        return make_thumbnail_from_pdf(
            self.archive_path,
            self.tempdir,
            self.logging_group,
        )

    def extract_metadata(self, document_path, mime_type):
        try:
            with TikaClient(
                tika_url=settings.TIKA_ENDPOINT,
                timeout=settings.CELERY_TASK_TIME_LIMIT,
            ) as client:
                parsed = client.metadata.from_file(document_path, mime_type)
                return [
                    {
                        "namespace": "",
                        "prefix": "",
                        "key": key,
                        "value": parsed.data[key],
                    }
                    for key in parsed.data
                ]
        except Exception as e:
            self.log.warning(
                f"Error while fetching document metadata for {document_path}: {e}",
            )
            return []

    def parse(self, document_path: Path, mime_type: str, file_name=None):
        self.log.info(f"Sending {document_path} to Tika server")

        try:
            with TikaClient(
                tika_url=settings.TIKA_ENDPOINT,
                timeout=settings.CELERY_TASK_TIME_LIMIT,
            ) as client:
                try:
                    parsed = client.tika.as_text.from_file(document_path, mime_type)
                except httpx.HTTPStatusError as err:
                    # Workaround https://issues.apache.org/jira/browse/TIKA-4110
                    # Tika fails with some files as multi-part form data
                    if err.response.status_code == httpx.codes.INTERNAL_SERVER_ERROR:
                        parsed = client.tika.as_text.from_buffer(
                            document_path.read_bytes(),
                            mime_type,
                        )
                    else:  # pragma: no cover
                        raise
        except Exception as err:
            raise ParseError(
                f"Could not parse {document_path} with tika server at "
                f"{settings.TIKA_ENDPOINT}: {err}",
            ) from err

        self.text = parsed.content
        if self.text is not None:
            self.text = self.text.strip()

        self.date = parsed.created
        if self.date is not None and timezone.is_naive(self.date):
            self.date = timezone.make_aware(self.date)

        try:
            self.archive_path = self.convert_one_at_a_time(document_path, file_name)
        except ParseError as e:
            if not self.hung(e) or not self.text:
                raise
            # LibreOffice never finishes with some files. Trying again only
            # blocks every other Office file for as long once more.
            self.log.warning(
                f"Storing {file_name or document_path.name} with its text but "
                "without a PDF: converting it took too long.",
            )
            self.conversion_given_up = True

    def convert_one_at_a_time(self, document_path: Path, file_name):
        """
        LibreOffice converts one file at a time. Waiting for the turn here, not
        inside Gotenberg, keeps the wait out of its time limit: a request that
        runs out of time is then the fault of its own file.
        """
        with FileLock(settings.OFFICE_CONVERSION_LOCK):
            started = time.monotonic()
            try:
                return self.convert_to_pdf(document_path, file_name)
            except ParseError as e:
                e.seconds = time.monotonic() - started
                raise

    def hung(self, error: ParseError) -> bool:
        cause = error.__cause__
        return (
            isinstance(cause, httpx.HTTPStatusError)
            and cause.response.status_code == httpx.codes.SERVICE_UNAVAILABLE
            and getattr(error, "seconds", 0) >= settings.OFFICE_CONVERSION_HUNG_AFTER
        )

    def convert_to_pdf(self, document_path: Path, file_name):
        pdf_path = Path(self.tempdir) / "convert.pdf"

        self.log.info(f"Converting {document_path} to PDF as {pdf_path}")

        with (
            GotenbergClient(
                host=settings.TIKA_GOTENBERG_ENDPOINT,
                timeout=settings.CELERY_TASK_TIME_LIMIT,
            ) as client,
            client.libre_office.to_pdf() as route,
        ):
            # Set the output format of the resulting PDF
            if settings.OCR_OUTPUT_TYPE in {
                OutputTypeChoices.PDF_A,
                OutputTypeChoices.PDF_A2,
            }:
                route.pdf_format(PdfAFormat.A2b)
            elif settings.OCR_OUTPUT_TYPE == OutputTypeChoices.PDF_A1:
                self.log.warning(
                    "Gotenberg does not support PDF/A-1a, choosing PDF/A-2b instead",
                )
                route.pdf_format(PdfAFormat.A2b)
            elif settings.OCR_OUTPUT_TYPE == OutputTypeChoices.PDF_A3:
                route.pdf_format(PdfAFormat.A3b)

            route.convert(document_path)

            try:
                response = route.run()

                pdf_path.write_bytes(response.content)

                return pdf_path

            except Exception as err:
                raise ParseError(
                    f"Error while converting document to PDF: {err}",
                ) from err

    def get_settings(self) -> OutputTypeConfig:
        """
        This parser only uses the PDF output type configuration currently
        """
        return OutputTypeConfig()


# Formats Gotenberg's LibreOffice can turn into a PDF to show.
_CONVERTIBLE = frozenset(
    ".rtf .html .htm .docm .dot .dotx .dotm .wpd .wps .pub .xlsm .xlsb .xlt .xltx "
    ".xltm .pps .pptm .pot .potx .potm .odf .ott .ots .otp .vsd .vsdx .pages "
    ".numbers .key".split(),
)


class TikaTextParser(TikaDocumentParser):
    """
    For formats beyond the office documents above (e-books, web pages, Outlook
    messages, drawings): the text is what matters, a PDF to show is made only
    where that is possible.
    """

    def convert_to_pdf(self, document_path: Path, file_name):
        if Path(file_name or document_path).suffix.lower() not in _CONVERTIBLE:
            return None
        try:
            return super().convert_to_pdf(document_path, file_name)
        except ParseError as e:
            self.log.info(f"No PDF of {file_name} to show: {e}")
            return None

    def get_thumbnail(self, document_path, mime_type, file_name=None):
        if self.archive_path:
            return super().get_thumbnail(document_path, mime_type, file_name)
        generic = GenericDocumentParser(self.logging_group)
        shutil.rmtree(generic.tempdir, ignore_errors=True)
        generic.tempdir = self.tempdir
        return generic.get_thumbnail(document_path, mime_type, file_name)
