from django.db import migrations
from django.db import transaction

from documents.folder_names import sibling_key

BATCH = 500


def fill_places(apps, schema_editor):
    """
    Gives every folder its path, depth and sibling key. In batches, each saved
    by itself, and only for folders that have none: after an interruption the
    migration continues where it was.
    """
    Folder = apps.get_model("documents", "Folder")
    db = schema_editor.connection.alias
    rows = {
        pk: (parent_id, owner_id, name, path, key)
        for pk, parent_id, owner_id, name, path, key in Folder.objects.using(db)
        .order_by("pk")
        .values_list("pk", "parent_id", "owner_id", "name", "path", "sibling_key")
    }
    children: dict = {}
    for pk, row in rows.items():
        children.setdefault(row[0], []).append(pk)

    places: dict[int, tuple[str, int]] = {}

    def walk(top):
        pending = [(pk, "/", 1) for pk in top]
        while pending:
            pk, above, depth = pending.pop()
            if pk in places:
                continue
            path = f"{above}{pk}/"
            places[pk] = (path, depth)
            pending.extend((child, path, depth + 1) for child in children.get(pk, ()))

    walk(children.get(None, ()))
    # Folders in a circle are below no top-level folder and were never shown.
    # Cut the circle at one of them rather than lose its documents.
    for pk in rows:
        if pk not in places:
            Folder.objects.using(db).filter(pk=pk).update(parent=None)
            rows[pk] = (None, *rows[pk][1:])
            walk([pk])

    taken = {row[4] for row in rows.values() if row[4]}
    changed = []
    for pk, (parent_id, owner_id, name, path, key) in rows.items():
        if (path, key) != ("", None) and path == places[pk][0]:
            continue
        wanted = sibling_key(parent_id, owner_id, name)
        if key is None and wanted not in taken:
            key = wanted
            taken.add(key)
        # else: the second of two folders with the same name keeps no key and
        # goes on working; renaming either of them settles it.
        changed.append(
            Folder(
                pk=pk,
                path=places[pk][0],
                depth=places[pk][1],
                sibling_key=key,
            ),
        )
    for start in range(0, len(changed), BATCH):
        with transaction.atomic(using=db):
            Folder.objects.using(db).bulk_update(
                changed[start : start + BATCH],
                ["path", "depth", "sibling_key"],
            )


def clear_the_way_back(apps, schema_editor):
    """
    Folders in the trash would come back as ordinary ones, so they are removed;
    their documents stay in the trash. Copies of a document cannot exist in the
    earlier version: refuse rather than choose which one to delete.

    Here and not in 1081, because PostgreSQL does not change a table in the
    transaction that has just deleted rows from it.
    """
    db = schema_editor.connection.alias
    Document = apps.get_model("documents", "Document")
    Folder = apps.get_model("documents", "Folder")
    FolderImport = apps.get_model("documents", "FolderImport")
    if copies := Document.objects.using(db).filter(copy_number__gt=0).count():
        raise RuntimeError(
            f"{copies} document(s) are copies of another one, which the earlier "
            "version does not allow. Delete them for good (trash included) and "
            "try again.",
        )
    trashed = Folder.objects.using(db).filter(deleted_at__isnull=False)
    ids = trashed.values("pk")
    with transaction.atomic(using=db):
        Document.objects.using(db).filter(folder_id__in=ids).update(folder=None)
        FolderImport.objects.using(db).filter(destination_id__in=ids).update(
            destination=None,
        )
        Folder.objects.using(db).filter(parent_id__in=ids).update(parent=None)
        # Nothing refers to them any more. delete() would look for that again,
        # with models of another state of the app.
        trashed._raw_delete(db)


class Migration(migrations.Migration):
    # Every batch is committed by itself.
    atomic = False

    dependencies = [
        ("documents", "1081_folder_tree_and_copies"),
    ]

    operations = [
        migrations.RunPython(fill_places, clear_the_way_back),
    ]
