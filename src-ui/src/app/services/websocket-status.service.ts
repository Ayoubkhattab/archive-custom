import { HttpClient } from '@angular/common/http'
import { Injectable, inject } from '@angular/core'
import { Subject, firstValueFrom, merge } from 'rxjs'
import { throttleTime } from 'rxjs/operators'
import { environment } from 'src/environments/environment'
import { PaperlessTask, PaperlessTaskStatus } from '../data/paperless-task'
import { User } from '../data/user'
import { WebsocketDocumentsDeletedMessage } from '../data/websocket-documents-deleted-message'
import {
  BatchProgress,
  ProgressDetail,
  WebsocketProgressMessage,
} from '../data/websocket-progress-message'
import { SettingsService } from './settings.service'

export enum WebsocketStatusType {
  STATUS_UPDATE = 'status_update',
  DOCUMENTS_DELETED = 'documents_deleted',
}

// see ProgressStatusOptions in src/documents/plugins/helpers.py
export enum FileStatusPhase {
  STARTED = 0,
  UPLOADING = 1,
  WORKING = 2,
  SUCCESS = 3,
  FAILED = 4,
}

export const FILE_STATUS_MESSAGES = {
  document_already_exists: $localize`Document already exists.`,
  document_already_exists_in_trash: $localize`Document already exists. Note: existing document is in the trash.`,
  asn_already_exists: $localize`Document with ASN already exists.`,
  asn_already_exists_in_trash: $localize`Document with ASN already exists. Note: existing document is in the trash.`,
  file_not_found: $localize`File not found.`,
  pre_consume_script_not_found: $localize`:Pre-Consume is a term that appears like that in the documentation as well and does not need a specific translation:Pre-consume script does not exist.`,
  pre_consume_script_error: $localize`:Pre-Consume is a term that appears like that in the documentation as well and does not need a specific translation:Error while executing pre-consume script.`,
  post_consume_script_not_found: $localize`:Post-Consume is a term that appears like that in the documentation as well and does not need a specific translation:Post-consume script does not exist.`,
  post_consume_script_error: $localize`:Post-Consume is a term that appears like that in the documentation as well and does not need a specific translation:Error while executing post-consume script.`,
  new_file: $localize`Received new file.`,
  unsupported_type: $localize`File type not supported.`,
  parsing_document: $localize`Processing document...`,
  generating_thumbnail: $localize`Generating thumbnail...`,
  parse_date: $localize`Retrieving date from document...`,
  save_document: $localize`Saving document...`,
  finished: $localize`Finished.`,
  cancelled: $localize`:@@upload.cancelled:Cancelled.`,
  folder_deleted: $localize`:@@upload.folderDeleted:Not added: its folder was deleted.`,
  waiting_to_retry: $localize`:@@upload.waitingToRetry:The server was busy. The file is tried again by itself...`,
  processing_timeout: $localize`:@@upload.timeout:Processing took too long and was stopped. The time limit is PAPERLESS_WORKER_TIMEOUT.`,
  processing_killed: $localize`:@@upload.killed:The server stopped the processing, possibly because it ran out of memory. Upload the file again.`,
  unpacking_archive: $localize`:@@upload.zip.unpacking:Unpacking the archive...`,
  processing_batch: $localize`:@@upload.zip.processing:Processing the files of the archive...`,
  archive_empty: $localize`:@@upload.zip.empty:The archive contains no files to import.`,
  archive_damaged: $localize`:@@upload.zip.damaged:The archive is damaged. Create it again and upload it once more.`,
  archive_suspicious: $localize`:@@upload.zip.suspicious:The archive was refused: it unpacks to far more than a normal archive does.`,
  archive_too_many_files: $localize`:@@upload.zip.tooMany:The archive holds too many files. Split it into smaller archives.`,
  archive_too_large: $localize`:@@upload.zip.tooLarge:The unpacked files exceed the allowed size. Split the archive into smaller ones.`,
  archive_entry_unreadable: $localize`:@@upload.zip.unreadable:The file could not be read from the archive: it is damaged or packed in an unsupported way.`,
  archive_no_space: $localize`:@@upload.zip.noSpace:There is not enough free space on the server to unpack the archive.`,
}

/** Reconnecting the status connection: first wait and longest wait. */
const RECONNECT_MIN_MS = 1000
const RECONNECT_MAX_MS = 30_000
/** Files of an archive finish in quick succession: lists reload this often. */
const BATCH_NOTIFY_MS = 3000

export class FileStatus {
  filename: string

  taskId: string

  phase: FileStatusPhase = FileStatusPhase.STARTED

  currentPhaseProgress: number

  currentPhaseMaxProgress: number

  message: string

  documentId: number

  ownerId: number

  /** Sent from this browser, rather than found by the server. */
  uploaded = false

  /** Sending it was paused by the user. */
  paused = false

  /** While uploading: bytes per second and the seconds left. */
  uploadSpeed?: number
  uploadSecondsLeft?: number

  detail?: ProgressDetail

  /** Set for a ZIP archive: the progress of its files. */
  batch?: BatchProgress

  /** Set for a file of a ZIP archive: the task id of the archive. */
  batchId?: string

  /** An uploaded folder: its files are sent one by one. */
  folderUpload = false
  /** Files of it that could not be sent. */
  notSent: Array<{ filename: string; message: string }> = []
  /** What the server last reported, without those. */
  serverBatch?: BatchProgress

  get finished(): boolean {
    return this.phase >= FileStatusPhase.SUCCESS
  }

  /** 0..1, how much of the file was sent. */
  getUploadFraction(): number {
    if (this.phase > FileStatusPhase.UPLOADING) return 1
    if (this.phase < FileStatusPhase.UPLOADING) return 0
    return this.currentPhaseFraction()
  }

  /** 0..1, how much of the work on the server is done. */
  getProcessingFraction(): number {
    if (this.phase === FileStatusPhase.WORKING) {
      return this.currentPhaseFraction()
    }
    if (this.folderUpload && !this.finished) {
      return this.batch.done / this.batch.total
    }
    return this.finished ? 1 : 0
  }

  private currentPhaseFraction(): number {
    if (!this.currentPhaseMaxProgress) return 0
    return Math.min(
      1,
      (this.currentPhaseProgress ?? 0) / this.currentPhaseMaxProgress
    )
  }

  getProgress(): number {
    switch (this.phase) {
      case FileStatusPhase.STARTED:
        return 0.0
      case FileStatusPhase.UPLOADING:
        return (this.currentPhaseProgress / this.currentPhaseMaxProgress) * 0.2
      case FileStatusPhase.WORKING:
        return (
          (this.currentPhaseProgress / this.currentPhaseMaxProgress) * 0.8 + 0.2
        )
      case FileStatusPhase.SUCCESS:
      case FileStatusPhase.FAILED:
        return 1.0
    }
  }

  updateProgress(
    status: FileStatusPhase,
    currentProgress?: number,
    maxProgress?: number
  ) {
    if (status >= this.phase) {
      if (
        currentProgress != null &&
        status === this.phase &&
        (maxProgress == null || maxProgress === this.currentPhaseMaxProgress)
      ) {
        // A retried chunk or a late message must not move the bar back.
        currentProgress = Math.max(
          currentProgress,
          this.currentPhaseProgress ?? 0
        )
      }
      this.phase = status
      if (currentProgress != null) {
        this.currentPhaseProgress = currentProgress
      }
      if (maxProgress != null) {
        this.currentPhaseMaxProgress = maxProgress
      }
    }
  }
}

@Injectable({
  providedIn: 'root',
})
export class WebsocketStatusService {
  private settingsService = inject(SettingsService)
  private http = inject(HttpClient)

  private statusWebSocket: WebSocket
  private reconnectTimer: ReturnType<typeof setTimeout>
  private reconnectDelay = RECONNECT_MIN_MS

  private consumerStatus: FileStatus[] = []

  private documentDetectedSubject = new Subject<FileStatus>()
  private documentConsumptionFinishedSubject = new Subject<FileStatus>()
  private batchFileFinishedSubject = new Subject<FileStatus>()
  private documentConsumptionFailedSubject = new Subject<FileStatus>()
  private documentDeletedSubject = new Subject<boolean>()
  private connectionStatusSubject = new Subject<boolean>()

  private get(taskId: string, filename?: string, batchId?: string) {
    let status =
      this.consumerStatus.find((e) => e.taskId == taskId) ||
      // The server can be faster than the answer to the upload. An earlier
      // upload of that name that failed is not it.
      (batchId
        ? undefined
        : this.consumerStatus.find(
            (e) => e.filename == filename && e.taskId == null && !e.finished
          ))
    let created = false
    if (!status) {
      status = new FileStatus()
      this.consumerStatus.push(status)
      created = true
    }
    status.taskId = taskId
    status.filename = filename
    return { status: status, created: created }
  }

  newFileUpload(filename: string): FileStatus {
    let status = new FileStatus()
    status.filename = filename
    status.uploaded = true
    this.consumerStatus.push(status)
    return status
  }

  /** Makes the entry of an uploaded folder follow the folder's files. */
  startBatch(status: FileStatus, id: string, batch: BatchProgress) {
    status.taskId = id
    status.batch = { ...batch, failures: [] }
    status.folderUpload = true
  }

  /** Counts a file of a folder that did not reach the server. */
  addBatchFailure(
    status: FileStatus,
    failure: { filename: string; message: string }
  ) {
    status.notSent.push(failure)
    this.updateBatch(status, status.serverBatch ?? status.batch)
    if (!status.finished && status.batch.done >= status.batch.total) {
      this.succeed(status)
    }
  }

  /** A file of a folder that failed is sent once more. */
  removeBatchFailure(
    status: FileStatus,
    failure: { filename: string; message: string }
  ) {
    status.notSent = status.notSent.filter((f) => f !== failure)
    const { skipped, total } = status.batch
    const server = status.serverBatch ?? { total, done: 0, failed: 0, skipped }
    this.updateBatch(status, server)
    if (status.finished) status.phase = FileStatusPhase.UPLOADING
  }

  /** Links an upload to its task, once the server answered with the id. */
  attachTask(status: FileStatus, taskId: string) {
    if (status.taskId && status.taskId !== taskId) {
      // Messages about another document of that name, still being processed
      // when this one was uploaded, were taken for this one's.
      status.phase = FileStatusPhase.UPLOADING
      status.currentPhaseProgress = status.currentPhaseMaxProgress = 1
      status.detail = status.batch = status.documentId = undefined
    }
    const other = this.consumerStatus.find(
      (s) => s !== status && s.taskId === taskId
    )
    if (other) {
      // Messages about the task came first and went to another entry: one of
      // the same name, or a new one.
      status.phase = other.phase
      status.currentPhaseProgress = other.currentPhaseProgress
      status.currentPhaseMaxProgress = other.currentPhaseMaxProgress
      status.message = other.message
      status.detail = other.detail
      status.batch = other.batch
      status.documentId = other.documentId
      if (other.uploaded) {
        other.taskId = null
        other.phase = FileStatusPhase.UPLOADING
        other.detail = other.batch = other.documentId = undefined
      } else {
        this.consumerStatus = this.consumerStatus.filter((s) => s !== other)
      }
    }
    status.taskId = taskId
  }

  getConsumerStatus(phase?: FileStatusPhase) {
    if (phase != null) {
      return this.consumerStatus.filter((s) => s.phase == phase)
    } else {
      return this.consumerStatus
    }
  }

  getConsumerStatusNotCompleted() {
    return this.consumerStatus.filter((s) => s.phase < FileStatusPhase.SUCCESS)
  }

  getConsumerStatusCompleted() {
    return this.consumerStatus.filter(
      (s) =>
        s.phase == FileStatusPhase.FAILED || s.phase == FileStatusPhase.SUCCESS
    )
  }

  connect() {
    this.disconnect()

    const socket = new WebSocket(
      `${environment.webSocketProtocol}//${environment.webSocketHost}${environment.webSocketBaseUrl}status/`
    )
    this.statusWebSocket = socket
    this.statusWebSocket.onopen = () => {
      this.reconnectDelay = RECONNECT_MIN_MS
      this.connectionStatusSubject.next(true)
    }
    this.statusWebSocket.onclose = () => {
      this.connectionStatusSubject.next(false)
      // Closed by a proxy (idle connection), a restart of the server or a
      // sleeping laptop. Without it every progress bar would freeze.
      if (this.statusWebSocket === socket) this.scheduleReconnect()
    }
    this.statusWebSocket.onerror = () => {
      this.connectionStatusSubject.next(false)
    }
    this.statusWebSocket.onmessage = (ev: MessageEvent) => {
      const {
        type,
        data: messageData,
      }: {
        type: WebsocketStatusType
        data: WebsocketProgressMessage | WebsocketDocumentsDeletedMessage
      } = JSON.parse(ev.data)

      switch (type) {
        case WebsocketStatusType.DOCUMENTS_DELETED:
          this.documentDeletedSubject.next(true)
          break

        case WebsocketStatusType.STATUS_UPDATE:
          this.handleProgressUpdate(messageData as WebsocketProgressMessage)
          break
      }
    }
  }

  private scheduleReconnect() {
    clearTimeout(this.reconnectTimer)
    this.reconnectTimer = setTimeout(() => {
      this.reconnectDelay = Math.min(this.reconnectDelay * 2, RECONNECT_MAX_MS)
      this.connect()
      // What happened meanwhile. Also keeps the list moving, slowly, where a
      // proxy does not let the status connection through at all.
      this.refreshUnfinished()
    }, this.reconnectDelay)
  }

  /** Asks the server about the files whose messages may have been missed. */
  async refreshUnfinished() {
    const unfinished = this.consumerStatus.filter(
      (s) => s.taskId && !s.finished
    )
    for (const status of unfinished) {
      try {
        await this.refreshStatus(status)
      } catch {
        // Still offline, or the task is gone: the next attempt asks again.
        return
      }
    }
  }

  private async refreshStatus(status: FileStatus) {
    if (!status.batch) {
      const [task] = await firstValueFrom(
        this.http.get<PaperlessTask[]>(`${environment.apiBaseUrl}tasks/`, {
          params: { task_id: status.taskId },
        })
      )
      if (status.finished || !task) return
      if (task.status === PaperlessTaskStatus.Failed) {
        this.fail(status, lastLine(task.result))
        return
      }
      if (task.status !== PaperlessTaskStatus.Complete) return
      if (task.related_document) {
        status.documentId = Number(task.related_document)
        this.succeed(status)
        return
      }
    }
    // An archive's own task ends when it is unpacked, before its files do.
    let batch: BatchProgress
    try {
      batch = await firstValueFrom(
        this.http.get<BatchProgress>(`${environment.apiBaseUrl}tasks/batch/`, {
          params: { task_id: status.taskId },
        })
      )
    } catch (error) {
      if (error?.status !== 404) throw error
    }
    if (status.finished) return
    if (batch) {
      this.updateBatch(status, batch)
      status.message = FILE_STATUS_MESSAGES.processing_batch
    }
    if (!batch) {
      // A folder none of whose files has arrived yet is not finished.
      if (!status.folderUpload) this.succeed(status)
    } else if (status.batch.done >= status.batch.total) this.succeed(status)
  }

  private updateBatch(status: FileStatus, batch: BatchProgress) {
    // Messages of different workers can arrive out of order.
    if (status.serverBatch && batch.done < status.serverBatch.done) return
    status.serverBatch = batch
    if (!status.folderUpload) {
      status.batch = batch
      return
    }
    // The server knows neither the files that were never sent nor the empty
    // ones left out.
    status.batch = {
      total: batch.total,
      done: batch.done + status.notSent.length,
      failed: batch.failed + status.notSent.length,
      skipped: status.batch.skipped,
      failures: [...status.notSent, ...(batch.failures ?? [])].slice(0, 5),
    }
  }

  /**
   * A folder is uploaded and processed at the same time, so its entry keeps
   * its upload bar; the processed part is read from the batch.
   */
  private updateFolderUpload(status: FileStatus) {
    if (status.batch.done >= status.batch.total) this.succeed(status)
  }

  private succeed(status: FileStatus) {
    status.phase = FileStatusPhase.SUCCESS
    if (status.batchId && !status.batch) {
      // Counted by its archive; thousands of them need no entry each.
      this.consumerStatus = this.consumerStatus.filter((s) => s !== status)
      this.batchFileFinishedSubject.next(status)
    } else {
      status.message = FILE_STATUS_MESSAGES.finished
      this.documentConsumptionFinishedSubject.next(status)
    }
  }

  private canViewMessage(messageData: WebsocketProgressMessage): boolean {
    // see paperless.consumers.StatusConsumer._can_view
    const user: User = this.settingsService.currentUser
    return (
      !messageData.owner_id ||
      user.is_superuser ||
      (messageData.owner_id && messageData.owner_id === user.id) ||
      (messageData.users_can_view &&
        messageData.users_can_view.includes(user.id)) ||
      (messageData.groups_can_view &&
        messageData.groups_can_view.some((groupId) =>
          user.groups?.includes(groupId)
        ))
    )
  }

  handleProgressUpdate(messageData: WebsocketProgressMessage) {
    // fallback if backend didn't restrict message
    if (!this.canViewMessage(messageData)) {
      return
    }

    let statusMessageGet = this.get(
      messageData.task_id,
      messageData.filename,
      messageData.batch_id
    )
    let status = statusMessageGet.status
    let created = statusMessageGet.created

    if (status.finished) {
      // The reason of a failure is sent twice, first as text for the user and
      // then as the raw error: keep the first.
      if (messageData.status !== 'STARTED') return
      // Processed once more, see the upload management page.
      status.phase = FileStatusPhase.STARTED
      status.currentPhaseProgress = 0
      created = true
    }

    if (messageData.batch_id) status.batchId = messageData.batch_id
    if (messageData.batch) this.updateBatch(status, messageData.batch)
    status.detail = messageData.detail ?? undefined

    if (status.folderUpload) {
      this.updateFolderUpload(status)
      return
    }

    status.updateProgress(
      FileStatusPhase.WORKING,
      messageData.current_progress,
      messageData.max_progress
    )
    if (messageData.message && messageData.message in FILE_STATUS_MESSAGES) {
      status.message = FILE_STATUS_MESSAGES[messageData.message]
    } else if (messageData.message) {
      status.message = messageData.message
    }
    if (messageData.document_id != null) {
      status.documentId = messageData.document_id
    }

    // "Started" after an upload is a step forward, not back to zero.
    if (
      messageData.status in FileStatusPhase &&
      (created || messageData.status !== 'STARTED')
    ) {
      status.phase = FileStatusPhase[messageData.status]
    }

    switch (status.phase) {
      case FileStatusPhase.STARTED:
        if (created) this.documentDetectedSubject.next(status)
        break

      case FileStatusPhase.SUCCESS:
        this.succeed(status)
        break

      case FileStatusPhase.FAILED:
        this.fail(status, status.message)
        break

      default:
        break
    }
  }

  fail(status: FileStatus, message: string) {
    status.message = message
    status.phase = FileStatusPhase.FAILED
    if (status.batchId && !status.batch) {
      // Listed by its archive, see BatchProgress.failures.
      this.consumerStatus = this.consumerStatus.filter((s) => s !== status)
    }
    this.documentConsumptionFailedSubject.next(status)
  }

  disconnect() {
    clearTimeout(this.reconnectTimer)
    if (this.statusWebSocket) {
      const socket = this.statusWebSocket
      this.statusWebSocket = null
      socket.close()
    }
  }

  dismiss(status: FileStatus) {
    if (status.batch) {
      // Along with the archive, what is listed under it.
      this.consumerStatus = this.consumerStatus.filter(
        (s) => s === status || s.batchId !== status.taskId || s.batch
      )
    }
    let index
    index = this.consumerStatus.indexOf(status)
    if (index === -1 && status.taskId != null) {
      index = this.consumerStatus.findIndex((s) => s.taskId == status.taskId)
    }

    if (index > -1) {
      this.consumerStatus.splice(index, 1)
    }
  }

  dismissCompleted() {
    this.consumerStatus = this.consumerStatus.filter(
      (status) =>
        ![FileStatusPhase.SUCCESS, FileStatusPhase.FAILED].includes(
          status.phase
        )
    )
  }

  /**
   * A document was stored, or all files of an archive were processed. Files of
   * an archive are reported at most every few seconds, as listeners reload
   * their lists each time.
   */
  onDocumentConsumptionFinished() {
    return merge(
      this.documentConsumptionFinishedSubject,
      this.batchFileFinishedSubject.pipe(
        throttleTime(BATCH_NOTIFY_MS, undefined, {
          leading: true,
          trailing: true,
        })
      )
    )
  }

  onDocumentConsumptionFailed() {
    return this.documentConsumptionFailedSubject
  }

  onDocumentDetected() {
    return this.documentDetectedSubject
  }

  onDocumentDeleted() {
    return this.documentDeletedSubject
  }

  onConnectionStatus() {
    return this.connectionStatusSubject.asObservable()
  }

  isConnected(): boolean {
    return this.statusWebSocket?.readyState === WebSocket.OPEN
  }
}

/** The reason of a failed task without its stack trace. */
function lastLine(result?: string): string {
  const lines = (result ?? '').trim().split('\n')
  return (
    lines[lines.length - 1].trim().slice(0, 300) ||
    $localize`:@@upload.failed:Processing failed.`
  )
}
