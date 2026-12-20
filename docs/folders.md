# Folders

Documents can be filed in folders, as in a file manager. A folder is an entry in
the database: the files themselves are stored where the
[file name settings](advanced_usage.md#file-name-handling) put them, and moving a
folder moves no file.

## Using folders

-   **Uploading an archive or a folder.** A ZIP archive or a whole folder is
    always uploaded through a dialog. Choose the _classification path_ first, for
    example `Documents > Contracts > 2024`: in the tree, by searching, from the
    pinned and recent folders, or by typing it. Folders of a typed path that do not
    exist are marked as new and are created only after you press _Create them_.
-   **Groups of documents.** Choose or drop several documents at once and they go
    through the same dialog as one group: one destination, one preview, one entry in the
    upload list.
-   **One classification for all.** In the first step you can choose the document type,
    correspondent, classification and tags that every file gets, also for archives and
    folders. What you leave empty is found for each file as usual.
-   **Preview.** Before anything is stored you see the folders that will be there
    and everything that needs a look: names that are taken, files the archive
    already has, empty, damaged or password protected files, adjusted names. You
    can decide for all files at once or for single ones, and put a file into
    another folder.
-   **Main folder.** By default the main folder of the archive is kept as a
    subfolder of the destination. Archives without one get a folder with the
    archive's name. The other option puts the contents directly into the destination.
-   **Large folders** are split into parts of 5000 files by themselves. You confirm
    once, the parts are uploaded one after the other. The page has to stay open until
    everything is sent; the dialog may be closed. If it is interrupted, upload the same
    folder again: what has arrived is recognized and left out.
-   **Files of programs.** What programming tools and the system leave behind
    (`node_modules`, `.git`, `.next`, `__pycache__`, `Thumbs.db`...) is not uploaded. The
    preview says how many files that are, and you can include them.
-   **Moving.** Use _Move to..._ in the menu of a line, the bar that appears when
    something is selected, or drag onto a folder of the list, the tree or the path.
    If names are taken at the destination you are asked once for all of them. The
    message afterwards offers to undo it.
-   **Deleting** a folder moves it to the trash with everything in it. From there it
    can be restored as a whole until it is deleted for good after
    [`PAPERLESS_EMPTY_TRASH_DELAY`](configuration.md#PAPERLESS_EMPTY_TRASH_DELAY) days.
-   **Keyboard.** In the tree: arrow keys, Home, End and Enter. In the list: Ctrl+A
    selects everything, F2 renames, Delete moves to the trash, Escape clears the
    selection.

## Rules

-   Names are trimmed, normalized (Unicode NFC) and at most 255 characters long.
    `/ \ : * ? " < > |`, control characters, names reserved by Windows and a dot at
    the end are refused.
-   An owner has no two folders whose names differ only by case in the same place.
    Folders that shared a name before this rule existed keep working; renaming one
    settles it.
-   Folders nest up to 20 levels.
-   A folder belongs to whoever created it. Others see it if they may see a
    document in it. Renaming, moving and deleting it needs its owner, an
    administrator, or for folders without an owner the permission to change
    documents. Numbers only count documents you may see.
-   The same file is still refused when it is uploaded twice. A second copy exists
    only if you copy a document, or choose to keep duplicates when importing.

## API

Refusals have the form `{"code": "...", "detail": "..."}`. The codes do not
change; the texts may. Invalid fields are answered in the usual way of the API.

### Folders

| Request                                       | Purpose                                                                                                                                  |
| --------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| `GET /api/folders/`                           | Every visible folder at once, each with its `parent`.                                                                                    |
| `GET /api/folders/children/?parent=<id>`      | One level, with totals and size, subfolders included. Without `parent` the top level. `page`, `page_size` (200, at most 1000).           |
| `GET /api/folders/<id>/`                      | One folder with its numbers and its `path`.                                                                                              |
| `GET /api/folders/search/?query=&under=`      | Folders by name, each with its path. Arabic spelling variants match each other.                                                          |
| `GET /api/folders/paths/?ids=4,17`            | The way to each of these folders.                                                                                                        |
| `POST /api/folders/resolve_path/`             | `{"path": "Documents > Contracts"}`: which of these folders exist. Creates nothing.                                                      |
| `POST /api/folders/`                          | `{"name", "parent"}` creates a folder.                                                                                                   |
| `PATCH /api/folders/<id>/`                    | `{"name"}` renames, `{"parent"}` moves.                                                                                                  |
| `DELETE /api/folders/<id>/`                   | Moves it to the trash with everything in it.                                                                                             |
| `POST /api/folders/move/`                     | `{"folders": [], "documents": [], "destination": <id or null>, "on_conflict"}`                                                           |
| `POST /api/folders/copy/`                     | The same without `on_conflict`. Answers 202 with an operation that runs in the background.                                               |
| `GET`, `POST /api/folders/trash/`             | Lists the trash. `{"action": "restore" or "empty", "folders": []}`                                                                       |
| `GET /api/folders/operations/`                | The log: who did what, from where, to where, when. Your own entries, or all of them with the permission to view the audit log.          |
| `GET /api/folders/operations/<id>/`           | One entry, for following a copy.                                                                                                         |
| `POST /api/folders/operations/<id>/undo/`     | Takes a move, a new name or a deletion back. What was changed in the meantime is left alone and listed in `failed`.                      |

`on_conflict` is one of

-   `skip`: what has a taken name stays where it is;
-   `rename`: it gets a number, such as `Report (2)`;
-   `keep_both`: documents keep the same name, folders get a number;
-   `overwrite`: the document at the destination goes to the trash, folders are merged.

Without it a taken name is answered with 409 `name_conflict` and the list of
`conflicts`, and nothing is moved.

Documents can be listed by `folder__id`, `folder__id__tree` (with subfolders) and
`file_type` (`pdf`, `image`, `office`, `email`, `text`, `other`; several separated by
commas), and ordered by `size` and `mime_type`.

### Importing archives and folders

1.  Send the archive with `/api/documents/upload_sessions/`, without calling
    `complete/`.
2.  `POST /api/folder_imports/` with `{"upload_session", "destination", "segments",
    "create_segments"}`. `destination` must be given; `null` is the top level.
    `segments` are names below it. For a folder give `name` and `entries`
    (`[{"path", "size"}]`) in place of the upload session.
3.  Ask `GET /api/folder_imports/<id>/` until `status` is `ready`.
4.  `GET .../preview/` and `GET .../files/?issue=any` show what would happen.
    `PATCH` changes the destination and the options `keep_root`, `include_junk`,
    `include_empty_folders`, `on_conflict`, `keep_duplicates` and `metadata`: what every file
    gets, `{"document_type", "correspondent", "classification", "storage_path", "tags": []}`. `POST .../resolve/`
    with `{"items": [], "resolution", "mapped_to"}` decides about single files.
5.  `POST .../commit/`. For a folder the answer lists `uploads`; send each of these
    files to `post_document/` with its `import_item`. Sending one again after a lost
    connection does no harm: the answer is the task it already has.

`POST .../cancel/` stops it, `POST .../rollback/` takes back what it has added, and
`GET .../report/` is a table (CSV) of what became of every file.

An archive is unpacked completely before anything is stored, and the folders are
created in one transaction. If it fails until then, nothing has changed. After that
every file is processed by itself: one that fails is reported, and the others stay.

ZIP archives sent to `post_document/`, by mail or through the consumption folder are
unpacked as before, without a preview.

### Codes

| Code                                                                                                                  | Status | Meaning                                                                |
| --------------------------------------------------------------------------------------------------------------------- | ------ | ---------------------------------------------------------------------- |
| `folder_not_found`, `document_not_found`, `destination_not_found`, `upload_not_found`                                 | 404    | It does not exist, or you may not see it.                              |
| `destination_required`                                                                                                | 400    | `destination` was not given.                                           |
| `destination_segments_missing`                                                                                        | 409    | Folders would have to be created; set `create_segments`.               |
| `permission_denied`                                                                                                   | 403    |                                                                        |
| `documents_not_deletable`                                                                                             | 403    | `undeletable_documents` tells how many. Nothing was deleted.           |
| `into_itself`, `already_there`, `too_deep`, `nothing_selected`                                                        | 400    |                                                                        |
| `name_conflict`                                                                                                       | 409    | When moving, with `conflicts`.                                         |
| `name_empty`, `name_reserved_characters`, `name_reserved`, `name_too_long`                                            | 400    |                                                                        |
| `not_undoable`, `changed_since`                                                                                       | 409    |                                                                        |
| `import_wrong_state`                                                                                                  | 409    | For example confirming it twice.                                       |
| `import_nothing_to_do`, `import_too_many_files`, `import_too_large`                                                   | 400    |                                                                        |
| `upload_incomplete`                                                                                                   | 409    | Chunks are missing.                                                    |
| `copy_failed`, `purge_failed`                                                                                         | 500    |                                                                        |

An import that failed has an `error_code`: `archive_damaged`, `archive_empty`,
`archive_suspicious`, `archive_no_space`, `not_an_archive`, `import_too_many_files`,
`import_too_large`, `interrupted`, `expired` or `import_failed`.

Files are left out as `unsafe_path`, `symlink`, `encrypted`, `empty_file`,
`file_too_large`, `unreadable`, `junk`, `duplicate`, `duplicate_in_archive` (the same
file twice in what is imported), `name_conflict` or `skipped_by_user`.

## Errors that pass

If the server or a service was the cause, such as a lost connection to the database, a
full disk or Tika restarting, a file is not given up. It goes back into the queue and is
tried again after 15 seconds, one minute and four minutes. Files that a restart of the
server has interrupted are found within about ten minutes and processed again. Only then is it listed as
failed, and can still be started again by hand. See
[`PAPERLESS_CONSUMER_AUTO_RETRIES`](configuration.md#PAPERLESS_CONSUMER_AUTO_RETRIES).

## Upgrading

The migrations `1081` to `1083` run with the others when the server starts. Make a
backup first, as before every upgrade.

-   `1081` adds columns and tables. Adding the index on the checksum of the
    documents blocks writing to them for a moment.
-   `1082` gives every folder its path, in batches of 500. If it is interrupted it
    goes on where it was. 9000 folders took about 4 seconds.
-   The checksum of every document is known already. Sizes are read from the files in
    the background, in portions, starting when somebody opens the folder page, and
    once a day. Until then the size is shown with "…".

Going back (`python manage.py migrate documents 1080`) keeps folders and documents.
Folders in the trash are removed; their documents stay in the trash. It is refused
while there are copies of a document, which the earlier version cannot store.
