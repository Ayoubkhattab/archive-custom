from django.db import migrations
from django.db import models


class Migration(migrations.Migration):
    """What managing the uploads needs to know about a queued file."""

    dependencies = [
        ("documents", "1079_savedview_folder_rule"),
    ]

    operations = [
        migrations.AddField(
            model_name="paperlesstask",
            name="arguments",
            field=models.JSONField(null=True, verbose_name="Task Arguments"),
        ),
        migrations.AddField(
            model_name="paperlesstask",
            name="batch_id",
            field=models.CharField(
                db_index=True,
                max_length=64,
                null=True,
                verbose_name="Batch",
            ),
        ),
        migrations.AddField(
            model_name="paperlesstask",
            name="claimed",
            field=models.BooleanField(default=False, verbose_name="Claimed"),
        ),
        migrations.AddField(
            model_name="paperlesstask",
            name="file_size",
            field=models.BigIntegerField(null=True, verbose_name="File Size"),
        ),
        migrations.AddField(
            model_name="paperlesstask",
            name="queue",
            field=models.CharField(max_length=32, null=True, verbose_name="Queue"),
        ),
        migrations.AddIndex(
            model_name="paperlesstask",
            index=models.Index(
                fields=["task_name", "acknowledged", "status"],
                name="documents_task_upload_list",
            ),
        ),
    ]
