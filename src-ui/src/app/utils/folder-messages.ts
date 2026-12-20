import { FolderImportStatus } from '../data/folder-import'
import { ConflictPolicy } from '../data/folder-tree'

/** What the codes of src/documents/folder_errors.py mean, for the user. */
export const FOLDER_MESSAGES: Record<string, string> = {
  folder_not_found: $localize`:@@folder.error.notFound:The folder does not exist any more.`,
  document_not_found: $localize`:@@folder.error.documentNotFound:The document does not exist any more.`,
  destination_not_found: $localize`:@@folder.error.destinationNotFound:The destination folder does not exist any more. Choose another one.`,
  destination_required: $localize`:@@folder.error.destinationRequired:Choose where the files go first.`,
  destination_segments_missing: $localize`:@@folder.error.segmentsMissing:Some folders of the path do not exist. Confirm that they be created.`,
  permission_denied: $localize`:@@folder.error.permission:You do not have permission to do this.`,
  into_itself: $localize`:@@folder.error.intoItself:A folder cannot be moved into itself.`,
  already_there: $localize`:@@folder.error.alreadyThere:It is already there.`,
  too_deep: $localize`:@@folder.error.tooDeep:Folders cannot be nested that deeply.`,
  name_conflict: $localize`:@@folder.error.nameConflict:Something of this name already exists there.`,
  nothing_selected: $localize`:@@folder.error.nothingSelected:Nothing was selected.`,
  not_undoable: $localize`:@@folder.error.notUndoable:This can no longer be undone.`,
  changed_since: $localize`:@@folder.error.changedSince:It was changed in the meantime.`,
  copy_failed: $localize`:@@folder.error.copyFailed:The copy could not be made.`,
  purge_failed: $localize`:@@folder.error.purgeFailed:Not everything could be deleted.`,
  import_wrong_state: $localize`:@@folder.error.wrongState:This is not possible at this stage.`,
  import_nothing_to_do: $localize`:@@folder.error.nothingToDo:There is no file to import.`,
  import_too_many_files: $localize`:@@folder.error.tooManyFiles:There are too many files for one import. Split them up.`,
  import_too_large: $localize`:@@folder.error.tooLarge:The files are too large in total for one import. Split them up.`,
  import_failed: $localize`:@@folder.error.importFailed:The import failed. Nothing was stored.`,
  upload_not_found: $localize`:@@folder.error.uploadNotFound:The upload does not exist any more. Start it again.`,
  upload_incomplete: $localize`:@@folder.error.uploadIncomplete:The file has not been uploaded completely.`,
  upload_interrupted: $localize`:@@folder.error.uploadInterrupted:The upload was interrupted before this file was sent.`,
  not_an_archive: $localize`:@@folder.error.notAnArchive:This is a document, not an archive. Upload it like any other file.`,
  archive_damaged: $localize`:@@folder.error.archiveDamaged:The archive is damaged and cannot be opened.`,
  archive_empty: $localize`:@@folder.error.archiveEmpty:The archive is empty.`,
  archive_suspicious: $localize`:@@folder.error.archiveSuspicious:The archive was refused: it unpacks to far more than it weighs.`,
  archive_no_space: $localize`:@@folder.error.archiveNoSpace:There is not enough free space on the server to unpack it.`,
  interrupted_file: $localize`:@@folder.error.interrupted:It was interrupted on the server.`,
  interrupted: $localize`:@@folder.error.interrupted:It was interrupted on the server.`,
  expired: $localize`:@@folder.error.expired:It was not confirmed in time.`,
  name_empty: $localize`:@@folder.error.nameEmpty:Enter a name.`,
  name_reserved_characters: $localize`:@@folder.error.nameCharacters:A name cannot contain any of / \\ : * ? " < > |`,
  name_reserved: $localize`:@@folder.error.nameReserved:This name is not allowed.`,
  name_too_long: $localize`:@@folder.error.nameTooLong:The name is too long.`,
  // What is said about the files of an import
  unsafe_path: $localize`:@@folder.issue.unsafePath:Unsafe path`,
  symlink: $localize`:@@folder.issue.symlink:Link to another file`,
  encrypted: $localize`:@@folder.issue.encrypted:Protected by a password`,
  empty_file: $localize`:@@folder.issue.emptyFile:Empty file`,
  file_too_large: $localize`:@@folder.issue.fileTooLarge:File too large`,
  unreadable: $localize`:@@folder.issue.unreadable:Damaged`,
  junk: $localize`:@@folder.issue.junk:File of a program or the system`,
  duplicate: $localize`:@@folder.issue.duplicate:Already in the archive`,
  duplicate_content: $localize`:@@folder.issue.duplicateContent:Same content as a document in the archive`,
  duplicate_in_archive: $localize`:@@folder.issue.duplicateInside:Same content as another file here`,
  skipped_by_user: $localize`:@@folder.issue.skippedByUser:Left out by you`,
  invalid_name: $localize`:@@folder.issue.invalidName:Name adjusted`,
  nested_archive: $localize`:@@folder.issue.nestedArchive:Archive, will be unpacked too`,
  unsupported_type: $localize`:@@folder.issue.unsupportedType:Stored without text`,
  empty_folder: $localize`:@@folder.issue.emptyFolder:Empty folders`,
  name_differs_by_case: $localize`:@@folder.issue.caseMerged:Folders whose names differ by case only, merged`,
}

export const CONFLICT_LABELS: Record<ConflictPolicy, string> = {
  rename: $localize`:@@folder.conflict.rename:Rename with a number`,
  keep_both: $localize`:@@folder.conflict.keepBoth:Keep both`,
  overwrite: $localize`:@@folder.conflict.overwrite:Overwrite`,
  skip: $localize`:@@folder.conflict.skip:Skip`,
}

export const CONFLICT_POLICIES = Object.keys(
  CONFLICT_LABELS
) as ConflictPolicy[]

export const IMPORT_STATUS_LABELS: Record<FolderImportStatus, string> = {
  analyzing: $localize`:@@folder.import.analyzing:Looking into the archive...`,
  ready: $localize`:@@folder.import.ready:Waiting for your confirmation`,
  importing: $localize`:@@folder.import.importing:Unpacking...`,
  processing: $localize`:@@folder.import.processing:Processing the files...`,
  cancelling: $localize`:@@folder.import.cancelling:Being cancelled...`,
  done: $localize`:@@folder.import.done:Finished`,
  failed: $localize`:@@folder.import.failed:Failed`,
  cancelled: $localize`:@@folder.import.cancelled:Cancelled`,
  rolled_back: $localize`:@@folder.import.rolledBack:Taken back`,
}

/** The reason of a refused request, in the user's language. */
export function folderErrorMessage(error: any): string {
  const body = error?.error
  if (body?.code && FOLDER_MESSAGES[body.code])
    return FOLDER_MESSAGES[body.code]
  const text = (value: unknown) =>
    Array.isArray(value) ? value[0] : typeof value === 'string' ? value : null
  return (
    text(body?.name) ??
    text(body?.parent) ??
    text(body?.detail) ??
    text(body?.non_field_errors) ??
    $localize`:@@folder.error.other:This could not be done.`
  )
}
