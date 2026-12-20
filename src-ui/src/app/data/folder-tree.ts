/** One step of the way to a folder, from the top level down. */
export interface FolderStep {
  id: number
  name: string
}

/** A folder as listed level by level (`/api/folders/children/`). */
export interface FolderRow {
  id: number
  name: string
  parent: number | null
  owner: number | null
  created: string
  depth: number
  /** Documents directly in it. */
  document_count: number
  /** With all of its subfolders. */
  total_documents: number
  total_folders: number
  child_count: number
  size: number
  /** False while the size of older documents is still being looked up. */
  size_complete: boolean
  user_can_change: boolean
  /** Only when a single folder is asked for. */
  path?: FolderStep[]
}

export interface FolderPage {
  count: number
  has_more: boolean
  parent: number | null
  results: FolderRow[]
}

export interface FolderHit {
  id: number
  name: string
  parent: number | null
  depth: number
  path: FolderStep[]
}

export interface PathSegment {
  name: string
  /** Null if there is no such folder yet. */
  id: number | null
}

export type ConflictPolicy = 'skip' | 'overwrite' | 'rename' | 'keep_both'

export interface FolderSelection {
  folders: number[]
  documents: number[]
}

export interface MoveProblem {
  type: 'folder' | 'document'
  id: number
  name?: string
  code?: string
}

export interface MoveResult {
  operation: number | null
  moved: number
  renamed: number
  merged: number
  overwritten: number
  skipped_count: number
  failed_count: number
  skipped: MoveProblem[]
  failed: MoveProblem[]
}

export interface FolderOperation {
  id: number
  kind: string
  status: 'running' | 'done' | 'failed'
  username: string
  created: string
  source: string
  destination: string
  summary: Record<string, any>
  undone_at: string | null
  can_undo: boolean
}

export interface TrashedFolder {
  id: number
  name: string
  path: FolderStep[]
  deleted_at: string
  deleted_by: string | null
  folders: number
  documents: number
}

/** Where something goes, as chosen in the folder picker. */
export interface FolderDestination {
  /** An existing folder; null for the top level. */
  id: number | null
  /** Names below it that are still to be created. */
  segments: string[]
  /** All names from the top level down. */
  path: string[]
}
