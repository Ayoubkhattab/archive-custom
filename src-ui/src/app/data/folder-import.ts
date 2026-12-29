import { ConflictPolicy, FolderStep } from './folder-tree'

export type FolderImportStatus =
  | 'analyzing'
  | 'ready'
  | 'importing'
  | 'processing'
  | 'cancelling'
  | 'done'
  | 'failed'
  | 'cancelled'
  | 'rolled_back'

/** What every file of an import gets. */
export interface SharedMetadata {
  document_type?: number | null
  correspondent?: number | null
  classification?: number | null
  storage_path?: number | null
  tags?: number[]
  skip_ocr?: boolean
  created_on_upload?: boolean
  created?: string | null
}

export interface FolderImportOptions {
  keep_root: boolean
  include_junk: boolean
  include_empty_folders: boolean
  on_conflict: ConflictPolicy
  keep_duplicates: boolean
  metadata?: SharedMetadata
}

export interface FolderImport extends FolderImportOptions {
  id: number
  kind: 'zip' | 'folder'
  status: FolderImportStatus
  source_name: string
  source_size: number
  destination: number | null
  destination_path: FolderStep[]
  new_segments: string[]
  create_segments: boolean
  classification_path: string[]
  created_folders: number[]
  files_total: number
  files_done: number
  bytes_total: number
  bytes_done: number
  current_file: string
  error_code: string
  error: string
  created: string
  finished: string | null
  /** Number of files by what became of them. */
  items?: Record<string, number>
  /** After confirming the import of a folder: what to send. */
  uploads?: { position: number; import_item: number }[]
}

export interface FolderImportPreview extends FolderImport {
  summary: {
    new_folders: number
    existing_folders: number
    files: number
    skipped: number
    bytes: number
    issues: Record<string, number>
  }
  folders: FolderImportPreviewFolder[]
}

export interface FolderImportPreviewFolder {
  path: string[]
  id: number | null
  new: boolean
  created: boolean
  files: number
  size: number
  name_differs_by_case: boolean
}

export interface FolderImportFile {
  id: number
  source: string
  folder: string[] | null
  name: string
  original_name: string
  size: number
  imported: boolean
  skip_reason: string
  issues: string[]
  resolution: ConflictPolicy | ''
  mapped_to: string[] | null
  /** It cannot be imported whatever is chosen. */
  blocked: boolean
  duplicate_of: number | null
  replaces: number | null
}

export const FINISHED_IMPORT: FolderImportStatus[] = [
  'done',
  'failed',
  'cancelled',
  'rolled_back',
]
