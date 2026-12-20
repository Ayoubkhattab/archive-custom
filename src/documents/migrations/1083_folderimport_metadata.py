from django.db import migrations
from django.db import models


class Migration(migrations.Migration):
    """The classification all files of an import get."""

    dependencies = [
        ("documents", "1082_folder_backfill"),
    ]

    operations = [
        migrations.AddField(
            model_name="folderimport",
            name="metadata",
            field=models.JSONField(default=dict),
        ),
    ]
