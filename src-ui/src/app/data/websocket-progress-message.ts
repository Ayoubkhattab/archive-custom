/** The step a file is in, e.g. page 12 of 300 of the text recognition. */
export interface ProgressDetail {
  stage: 'scan' | 'ocr' | 'pdfa' | 'finish' | 'unpack'
  current: number
  total: number
}

/** Files of an unpacked ZIP archive (documents/batches.py). */
export interface BatchProgress {
  total: number
  /** Finished, whether stored or failed. */
  done: number
  failed: number
  /** Left out when the archive was read: encrypted, empty... */
  skipped: number
  /** The first files that failed, and why. */
  failures?: Array<{ filename: string; message: string }>
}

export interface WebsocketProgressMessage {
  filename?: string
  task_id?: string
  current_progress?: number
  max_progress?: number
  status?: string
  message?: string
  document_id: number
  owner_id?: number
  users_can_view?: number[]
  groups_can_view?: number[]
  detail?: ProgressDetail
  /** On messages about an archive: how many of its files are finished. */
  batch?: BatchProgress
  /** On messages about a file of an archive: the archive's task id. */
  batch_id?: string
}
