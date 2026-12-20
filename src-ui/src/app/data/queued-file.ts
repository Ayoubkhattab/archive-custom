/** A file on the server's processing list (documents/upload_queue_views.py). */
export interface QueuedFile {
  id: number
  task_id: string
  filename: string
  state: QueueState
  file_size?: number
  /** Null when the server does not know. */
  needs_ocr?: boolean | null
  /** 'urgent' after it was moved to the front. */
  queue?: string
  /** The ZIP archive or folder it was uploaded with. */
  batch_id?: string
  batch_name?: string
  date_created?: string
  date_started?: string
  date_done?: string
  related_document?: string
  /** Why it failed, or why it was stored without text. */
  message?: string
  can_retry: boolean
  cancelling: boolean
}

export type QueueState =
  | 'waiting'
  | 'processing'
  | 'done'
  | 'failed'
  | 'cancelled'

/** "unread": stored, but its text could not be read. Also counted as done. */
export type QueueFilter = QueueState | 'unread'

export type QueueSummary = Record<QueueFilter, number> & {
  waiting_bytes: number | null
}

export interface QueuePage {
  count: number
  results: QueuedFile[]
  summary: QueueSummary
}

/** Which files an action is for. At least one is given. */
export interface QueueSelection {
  task_ids?: string[]
  batch_id?: string
  state?: QueueFilter
}

export type QueueAction = 'cancel' | 'retry' | 'move_to_front' | 'clear'
