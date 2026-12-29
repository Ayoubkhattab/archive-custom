from django.conf import settings
from django.core.management.base import BaseCommand
from filelock import FileLock

from documents.models import Document
from documents.pdf_layout import group_page_index
from documents.utils import file_md5


class Command(BaseCommand):
    help = (
        "Rearranges the archive versions of existing documents so that they "
        "open quickly. Originals are not touched."
    )

    def handle(self, *args, **options):
        changed = 0
        ids = list(
            Document.objects.exclude(archive_filename=None).values_list(
                "pk",
                flat=True,
            ),
        )
        for pk in ids:
            with FileLock(settings.MEDIA_LOCK):
                document = Document.objects.filter(pk=pk).first()
                if (
                    document is None
                    or not document.has_archive_version
                    or not document.archive_path.is_file()
                    or not group_page_index(document.archive_path)
                ):
                    continue
                Document.objects.filter(pk=pk).update(
                    archive_checksum=file_md5(document.archive_path),
                )
                changed += 1
        self.stdout.write(f"{changed} of {len(ids)} archive files rearranged.")
