import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations
from django.db import models


class Migration(migrations.Migration):
    """What undoing it needs is done by 1082, which is undone first."""

    dependencies = [
        ("documents", "1080_paperlesstask_upload_queue"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="FolderImport",
            fields=[
                (
                    "id",
                    models.AutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[("zip", "ZIP archive"), ("folder", "Folder")],
                        max_length=16,
                        verbose_name="kind",
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("analyzing", "Analyzing"),
                            ("ready", "Waiting for confirmation"),
                            ("importing", "Unpacking"),
                            ("processing", "Processing files"),
                            ("cancelling", "Being cancelled"),
                            ("done", "Done"),
                            ("failed", "Failed"),
                            ("cancelled", "Cancelled"),
                            ("rolled_back", "Rolled back"),
                        ],
                        db_index=True,
                        default="analyzing",
                        max_length=16,
                        verbose_name="status",
                    ),
                ),
                (
                    "source_name",
                    models.CharField(max_length=255, verbose_name="source"),
                ),
                (
                    "source_size",
                    models.PositiveBigIntegerField(default=0, verbose_name="size"),
                ),
                ("file", models.CharField(blank=True, max_length=1024)),
                ("into_root", models.BooleanField(default=False)),
                ("new_segments", models.JSONField(default=list)),
                ("create_segments", models.BooleanField(default=False)),
                ("classification_path", models.JSONField(default=list)),
                ("keep_root", models.BooleanField(default=True)),
                ("include_junk", models.BooleanField(default=False)),
                ("include_empty_folders", models.BooleanField(default=True)),
                (
                    "on_conflict",
                    models.CharField(
                        choices=[
                            ("skip", "Skip"),
                            ("overwrite", "Overwrite"),
                            ("rename", "Rename"),
                            ("keep_both", "Keep both"),
                        ],
                        default="rename",
                        max_length=16,
                    ),
                ),
                ("keep_duplicates", models.BooleanField(default=False)),
                ("empty_folders", models.JSONField(default=list)),
                ("created_folders", models.JSONField(default=list)),
                ("files_total", models.PositiveIntegerField(default=0)),
                ("files_done", models.PositiveIntegerField(default=0)),
                ("bytes_total", models.PositiveBigIntegerField(default=0)),
                ("bytes_done", models.PositiveBigIntegerField(default=0)),
                ("current_file", models.TextField(blank=True)),
                ("error_code", models.CharField(blank=True, max_length=64)),
                ("error", models.TextField(blank=True)),
                (
                    "created",
                    models.DateTimeField(
                        db_index=True,
                        default=django.utils.timezone.now,
                        verbose_name="created",
                    ),
                ),
                (
                    "modified",
                    models.DateTimeField(
                        auto_now=True,
                        db_index=True,
                        verbose_name="modified",
                    ),
                ),
                (
                    "started",
                    models.DateTimeField(
                        default=None,
                        null=True,
                        verbose_name="started",
                    ),
                ),
                (
                    "finished",
                    models.DateTimeField(
                        default=None,
                        null=True,
                        verbose_name="finished",
                    ),
                ),
            ],
            options={
                "verbose_name": "folder import",
                "verbose_name_plural": "folder imports",
                "ordering": ("-created", "-pk"),
            },
        ),
        migrations.CreateModel(
            name="FolderImportItem",
            fields=[
                (
                    "id",
                    models.AutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("position", models.PositiveIntegerField()),
                ("source_path", models.TextField()),
                ("folders", models.JSONField(default=list)),
                ("name", models.CharField(blank=True, max_length=255)),
                ("size", models.PositiveBigIntegerField(default=0)),
                ("checksum", models.CharField(blank=True, max_length=32)),
                ("blocked", models.CharField(blank=True, max_length=32)),
                ("notes", models.JSONField(default=list)),
                (
                    "resolution",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("skip", "Skip"),
                            ("overwrite", "Overwrite"),
                            ("rename", "Rename"),
                            ("keep_both", "Keep both"),
                        ],
                        max_length=16,
                    ),
                ),
                ("mapped_to", models.JSONField(default=None, null=True)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("planned", "Planned"),
                            ("awaiting", "Waiting for the upload"),
                            ("queued", "Being processed"),
                            ("done", "Done"),
                            ("skipped", "Skipped"),
                            ("failed", "Failed"),
                            ("cancelled", "Cancelled"),
                            ("rolled_back", "Rolled back"),
                        ],
                        default="planned",
                        max_length=16,
                    ),
                ),
                ("final_name", models.CharField(blank=True, max_length=255)),
                ("error_code", models.CharField(blank=True, max_length=64)),
                ("error", models.TextField(blank=True)),
                ("folder_id", models.IntegerField(default=None, null=True)),
                ("document_id", models.IntegerField(default=None, null=True)),
                ("replaced_document_id", models.IntegerField(default=None, null=True)),
                ("task_id", models.CharField(blank=True, max_length=255)),
            ],
            options={
                "ordering": ("position",),
            },
        ),
        migrations.CreateModel(
            name="FolderOperation",
            fields=[
                (
                    "id",
                    models.AutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("create", "Created"),
                            ("rename", "Renamed"),
                            ("move", "Moved"),
                            ("copy", "Copied"),
                            ("delete", "Moved to the trash"),
                            ("restore", "Restored"),
                            ("purge", "Deleted for good"),
                            ("import", "Imported"),
                            ("undo", "Undone"),
                        ],
                        max_length=16,
                        verbose_name="kind",
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("running", "Running"),
                            ("done", "Done"),
                            ("failed", "Failed"),
                        ],
                        default="done",
                        max_length=16,
                        verbose_name="status",
                    ),
                ),
                (
                    "username",
                    models.CharField(
                        blank=True,
                        max_length=150,
                        verbose_name="username",
                    ),
                ),
                (
                    "created",
                    models.DateTimeField(
                        db_index=True,
                        default=django.utils.timezone.now,
                        verbose_name="created",
                    ),
                ),
                ("source", models.TextField(blank=True, verbose_name="from")),
                ("destination", models.TextField(blank=True, verbose_name="to")),
                ("changes", models.JSONField(default=list)),
                ("summary", models.JSONField(default=dict)),
                (
                    "undone_at",
                    models.DateTimeField(
                        default=None,
                        null=True,
                        verbose_name="undone at",
                    ),
                ),
            ],
            options={
                "verbose_name": "folder operation",
                "verbose_name_plural": "folder operations",
                "ordering": ("-created", "-pk"),
            },
        ),
        migrations.AddField(
            model_name="document",
            name="copy_number",
            field=models.PositiveIntegerField(
                default=0,
                editable=False,
                verbose_name="copy number",
            ),
        ),
        migrations.AddField(
            model_name="document",
            name="size",
            field=models.PositiveBigIntegerField(
                default=None,
                editable=False,
                help_text="Size of the original file in bytes.",
                null=True,
                verbose_name="size",
            ),
        ),
        migrations.AddField(
            model_name="folder",
            name="deleted_at",
            field=models.DateTimeField(
                db_index=True,
                default=None,
                editable=False,
                null=True,
                verbose_name="deleted at",
            ),
        ),
        migrations.AddField(
            model_name="folder",
            name="deleted_by",
            field=models.ForeignKey(
                default=None,
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
                verbose_name="deleted by",
            ),
        ),
        migrations.AddField(
            model_name="folder",
            name="depth",
            field=models.PositiveSmallIntegerField(
                default=1,
                editable=False,
                verbose_name="depth",
            ),
        ),
        migrations.AddField(
            model_name="folder",
            name="path",
            field=models.CharField(
                db_index=True,
                default="",
                editable=False,
                max_length=255,
                verbose_name="path",
            ),
        ),
        migrations.AddField(
            model_name="folder",
            name="sibling_key",
            field=models.CharField(
                default=None,
                editable=False,
                max_length=64,
                null=True,
                unique=True,
            ),
        ),
        migrations.AddField(
            model_name="folder",
            name="trash_id",
            field=models.UUIDField(
                db_index=True,
                default=None,
                editable=False,
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="document",
            name="checksum",
            field=models.CharField(
                editable=False,
                help_text="The checksum of the original document.",
                max_length=32,
                verbose_name="checksum",
            ),
        ),
        migrations.AddConstraint(
            model_name="document",
            constraint=models.UniqueConstraint(
                fields=("checksum", "copy_number"),
                name="documents_document_unique_content",
            ),
        ),
        migrations.AddField(
            model_name="folderimport",
            name="destination",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="documents.folder",
                verbose_name="destination",
            ),
        ),
        migrations.AddField(
            model_name="folderimport",
            name="owner",
            field=models.ForeignKey(
                blank=True,
                default=None,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                to=settings.AUTH_USER_MODEL,
                verbose_name="owner",
            ),
        ),
        migrations.AddField(
            model_name="folderimportitem",
            name="folder_import",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="items",
                to="documents.folderimport",
            ),
        ),
        migrations.AddField(
            model_name="folderoperation",
            name="user",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
                verbose_name="user",
            ),
        ),
        migrations.AddIndex(
            model_name="folderimportitem",
            index=models.Index(
                fields=["folder_import", "status"],
                name="documents_folderimport_status",
            ),
        ),
        migrations.AddConstraint(
            model_name="folderimportitem",
            constraint=models.UniqueConstraint(
                fields=("folder_import", "position"),
                name="documents_folderimportitem_position",
            ),
        ),
    ]
