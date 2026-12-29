import datetime

from django.core.management.base import BaseCommand
from django.utils import timezone

from documents.models import Document


class Command(BaseCommand):
    help = (
        "Dates documents with the day they were uploaded. By default only those "
        "dated in the future. Lists them; changes nothing without --apply."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument(
            "--all",
            action="store_true",
            help="Every document, not only the impossible dates.",
        )

    def handle(self, *args, **options):
        documents = Document.objects.all()
        if not options["all"]:
            tomorrow = timezone.localdate() + datetime.timedelta(days=1)
            documents = documents.filter(created__gt=tomorrow)
        changed = 0
        for pk, title, created, added in documents.values_list(
            "pk",
            "title",
            "created",
            "added",
        ).iterator():
            day = timezone.localtime(added).date()
            if created == day:
                continue
            changed += 1
            if changed <= 20:
                self.stdout.write(f"#{pk} {created} -> {day}  {title}")
            if options["apply"]:
                Document.objects.filter(pk=pk).update(
                    created=day,
                    modified=timezone.now(),
                )
        done = "changed" if options["apply"] else "would change (add --apply)"
        self.stdout.write(f"{changed} documents {done}.")
