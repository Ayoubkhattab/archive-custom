import datetime
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone

from documents.consumer import plausible_date
from documents.folder_views import SharedMetadataSerializer
from documents.models import Document


@pytest.mark.parametrize(
    ("day", "kept"),
    [
        (datetime.date(2015, 6, 5), True),
        (datetime.date(2120, 11, 5), False),
        (datetime.date(1601, 1, 1), False),
        (None, False),
    ],
)
def test_plausible_date(day, kept):
    assert (plausible_date(day) is not None) is kept


def test_chosen_date_is_stored_as_text():
    serializer = SharedMetadataSerializer(data={"created": "2024-03-01"})
    assert serializer.is_valid()
    assert serializer.validated_data == {"created": "2024-03-01"}


@pytest.mark.django_db
def test_fix_dates_lists_before_it_changes():
    future = Document.objects.create(
        title="a",
        checksum="a",
        created=datetime.date(2120, 1, 1),
    )
    old = Document.objects.create(
        title="b",
        checksum="b",
        created=datetime.date(2015, 6, 5),
    )
    call_command("document_fix_dates", stdout=StringIO())
    future.refresh_from_db()
    assert future.created.year == 2120
    call_command("document_fix_dates", "--apply", stdout=StringIO())
    future.refresh_from_db()
    old.refresh_from_db()
    assert future.created == timezone.localtime(future.added).date()
    assert old.created.year == 2015
