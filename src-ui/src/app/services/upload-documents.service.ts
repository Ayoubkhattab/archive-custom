import {
  HttpClient,
  HttpContext,
  HttpErrorResponse,
  HttpEventType,
  HttpHeaders,
} from '@angular/common/http'
import { Injectable, inject } from '@angular/core'
import { finalize, firstValueFrom, Subject, takeUntil } from 'rxjs'
import { environment } from 'src/environments/environment'
import { FolderImport } from '../data/folder-import'
import { REPORT_UPLOAD } from '../utils/upload-backend'
import { DocumentService } from './rest/document.service'
import {
  FileStatus,
  FileStatusPhase,
  WebsocketStatusService,
} from './websocket-status.service'

const MiB = 1024 * 1024

/** What the server reports for a resumable upload (documents/upload_sessions.py). */
interface UploadSession {
  id: string
  chunk_size: number
  total_chunks: number
  received: number[]
  task_id: string | null
}

/**
 * Limits concurrent requests across all uploads. Starts a task synchronously
 * when a slot is free, so a single small upload begins immediately.
 */
class RequestSlots {
  private waiting: Array<() => void> = []

  constructor(private free: number) {}

  run(task: (release: () => void) => void) {
    let released = false
    const release = () => {
      if (released) return
      released = true
      const next = this.waiting.shift()
      if (next) next()
      else this.free++
    }
    if (this.free > 0) {
      this.free--
      task(release)
    } else {
      this.waiting.push(() => task(release))
    }
  }

  acquire(): Promise<() => void> {
    return new Promise((resolve) => this.run(resolve))
  }
}

/** Measures the speed of an upload, smoothed so that the figure can be read. */
class SpeedMeter {
  private static readonly SAMPLE_MS = 1000
  private lastTime = performance.now()
  private speed?: number

  constructor(
    private status: FileStatus,
    private lastLoaded: number
  ) {}

  update(loaded: number, total: number) {
    const now = performance.now()
    const elapsed = now - this.lastTime
    if (elapsed < SpeedMeter.SAMPLE_MS) return
    const current = (Math.max(0, loaded - this.lastLoaded) / elapsed) * 1000
    this.speed =
      this.speed === undefined ? current : this.speed * 0.7 + current * 0.3
    this.lastTime = now
    this.lastLoaded = loaded
    this.status.uploadSpeed = this.speed
    this.status.uploadSecondsLeft =
      this.speed > 0 ? (total - loaded) / this.speed : undefined
  }
}

/** What operating systems and Office leave in folders, see zip_import.py. */
const IGNORED_FILES = /^(\.ds_store|thumbs\.db|desktop\.ini|\._.*|~\$.*)$/i
const IGNORED_FOLDERS = /(^|\/)(__macosx|\.git|\.svn|@eadir)(\/|$)/i

/** A file of a folder that is uploaded as a whole. */
export interface FolderFile {
  file: File
  /** Its folder, beginning with the uploaded one: "Project/plans". */
  path: string
}

/** Sums up the uploads of a folder's files in the folder's own entry. */
class FolderUpload {
  private loaded = new Map<UploadJob, number>()
  private speed: SpeedMeter

  constructor(
    readonly id: string,
    readonly status: FileStatus,
    readonly fileCount: number,
    private readonly totalBytes: number
  ) {
    this.speed = new SpeedMeter(status, 0)
  }

  report(job: UploadJob, loaded: number): number {
    this.loaded.set(job, Math.max(loaded, this.loaded.get(job) ?? 0))
    let sum = 0
    this.loaded.forEach((bytes) => (sum += bytes))
    sum = Math.min(sum, this.totalBytes)
    this.speed.update(sum, this.totalBytes)
    this.status.updateProgress(FileStatusPhase.UPLOADING, sum, this.totalBytes)
    return sum
  }

  /** The file is sent from its beginning again. */
  reset(job: UploadJob) {
    this.loaded.delete(job)
    this.status.currentPhaseProgress = [...this.loaded.values()].reduce(
      (sum, bytes) => sum + bytes,
      0
    )
  }

  get total() {
    return this.totalBytes
  }
}

class UploadInterrupted extends Error {}
/** The user paused or cancelled it. */
class UploadStopped extends Error {}

type UploadState = 'running' | 'paused' | 'failed' | 'cancelled'

/** One file on its way to the server. */
class UploadJob {
  state: UploadState = 'running'
  /** Ends the requests of the current run. */
  stop$ = new Subject<void>()
  /** How often a small file was sent again after the connection was lost. */
  attempts = 0
  /** On the server, for a file sent in chunks. */
  sessionId?: string
  /** For a file of a folder: its line in the folder's list of failures. */
  failure?: { filename: string; message: string }
  /** Takes the file once it is on the server, instead of processing it. */
  received?: {
    resolve: (session: string) => void
    reject: (reason: Error) => void
  }

  constructor(
    readonly file: File,
    readonly status: FileStatus,
    readonly metadata: Record<string, string | number>,
    readonly folder?: FolderUpload
  ) {}

  /** The entry the user sees: the folder's, for a file of one. */
  get shown(): FileStatus {
    return this.folder?.status ?? this.status
  }

  stop(state: UploadState) {
    this.state = state
    this.stop$.next()
  }
}

/** An archive that is only sent, see `uploadArchive`. */
export interface ArchiveUpload {
  status: FileStatus
  /** The upload session holding it, or an Error with the reason. */
  session: Promise<string>
  cancel: () => void
}

/** The files of an import being sent, see `uploadImportedFolder`. */
export interface FolderSending {
  /** When nothing is left to send: every file has arrived or has failed. */
  sent: Promise<void>
  cancel: () => void
}

export interface UploadOptions {
  /** Id of the folder the file is filed in. */
  folder?: number
  /** Folders below that one, created if they do not exist. */
  folderPath?: string
}

@Injectable({
  providedIn: 'root',
})
export class UploadDocumentsService {
  private documentService = inject(DocumentService)
  private websocketStatusService = inject(WebsocketStatusService)
  private http = inject(HttpClient)

  /** Files larger than this are sent in resumable chunks. */
  chunkedThreshold = 20 * MiB

  /**
   * Requests in flight across all uploads. Browsers allow ~6 connections per
   * host over HTTP/1.1; keeping a couple free lets the rest of the app work
   * while a large upload runs.
   */
  private slots = new RequestSlots(4)

  /** Retries of one request before the upload is reported as interrupted. */
  maxRetries = 10
  retryBaseDelayMs = 1000
  private retryMaxDelayMs = 30_000

  /** Files not yet handed over, including failed ones that can be sent again. */
  private jobs = new Set<UploadJob>()
  private guarded = false
  private waiting: { status: FileStatus; resolve: () => void }[] = []

  private readonly beforeUnload = (event: BeforeUnloadEvent) => {
    // Leaving the page stops the upload (it can be resumed later).
    event.preventDefault()
    event.returnValue = ''
  }

  /**
   * @param options.folder files go into this folder; a ZIP archive is
   *   unpacked into a subfolder of it.
   */
  public uploadFile(file: File, options: UploadOptions = {}) {
    this.start(
      new UploadJob(
        file,
        this.websocketStatusService.newFileUpload(file.name),
        this.metadata(options)
      )
    )
  }

  /**
   * Uploads a folder with its subfolders, like a ZIP archive of it: the same
   * folders in the archive and one entry in the upload list.
   * @param options.folder the folder goes into this one.
   */
  public uploadFolder(
    name: string,
    files: FolderFile[],
    options: UploadOptions = {}
  ) {
    const wanted = files.filter(
      ({ file, path }) =>
        !IGNORED_FILES.test(file.name) && !IGNORED_FOLDERS.test(path)
    )
    const sendable = wanted.filter(({ file }) => file.size > 0)
    const status = this.websocketStatusService.newFileUpload(name)
    if (!sendable.length) {
      this.websocketStatusService.fail(
        status,
        $localize`:@@upload.folder.empty:The folder contains no files to upload.`
      )
      return
    }

    const folder = new FolderUpload(
      crypto.randomUUID?.() ?? uuidFallback(),
      status,
      sendable.length,
      sendable.reduce((sum, { file }) => sum + file.size, 0)
    )
    this.websocketStatusService.startBatch(status, folder.id, {
      total: sendable.length,
      done: 0,
      failed: 0,
      skipped: wanted.length - sendable.length,
    })
    for (const { file, path } of sendable) {
      // Not in the list: the folder's entry stands for all of its files.
      const fileStatus = new FileStatus()
      fileStatus.filename = file.name
      const metadata = {
        ...this.metadata({ ...options, folderPath: path }),
        batch_id: folder.id,
        batch_name: name,
        batch_total: folder.fileCount,
      }
      this.start(new UploadJob(file, fileStatus, metadata, folder))
    }
  }

  /**
   * Sends an archive without having it processed: what happens to it is decided
   * afterwards, see FolderImportDialogComponent. Like every large file it is
   * sent in chunks, so after an interruption it continues where it was.
   */
  public uploadArchive(file: File): ArchiveUpload {
    // Not in the upload list: the dialog shows it.
    const status = new FileStatus()
    status.filename = file.name
    status.uploaded = true
    const job = new UploadJob(file, status, {})
    const session = new Promise<string>((resolve, reject) => {
      job.received = { resolve, reject }
    })
    this.start(job)
    return {
      status,
      session,
      cancel: () => {
        this.cancel(status)
        job.received.reject(
          new Error($localize`:@@upload.cancelled:Cancelled.`)
        )
      },
    }
  }

  /**
   * Sends the files of a folder whose import was confirmed. Where each one goes
   * is known to the server by its `import_item`.
   */
  public uploadImportedFolder(
    folderImport: FolderImport,
    files: FolderFile[]
  ): FolderSending {
    const uploads = folderImport.uploads ?? []
    if (!uploads.length) return { sent: Promise.resolve(), cancel: () => {} }
    const status = this.websocketStatusService.newFileUpload(
      folderImport.source_name
    )
    const folder = new FolderUpload(
      `import-${folderImport.id}`,
      status,
      uploads.length,
      uploads.reduce((sum, { position }) => sum + files[position].file.size, 0)
    )
    this.websocketStatusService.startBatch(status, folder.id, {
      total: uploads.length,
      done: 0,
      failed: 0,
      skipped: 0,
    })
    for (const { position, import_item } of uploads) {
      const { file } = files[position]
      const fileStatus = new FileStatus()
      fileStatus.filename = file.name
      this.start(new UploadJob(file, fileStatus, { import_item }, folder))
    }
    return {
      sent: new Promise((resolve) => {
        this.waiting.push({ status, resolve })
        this.settle()
      }),
      cancel: () => this.cancel(status),
    }
  }

  /** Tells who waits for a folder that all of its files are dealt with. */
  private settle() {
    if (!this.waiting.length) return
    this.waiting = this.waiting.filter(({ status, resolve }) => {
      for (const job of this.jobs) {
        if (
          job.shown === status &&
          (job.state === 'running' || job.state === 'paused')
        )
          return true
      }
      resolve()
      return false
    })
  }

  private jobsOf(status: FileStatus, ...states: UploadState[]): UploadJob[] {
    return [...this.jobs].filter(
      (job) => job.shown === status && states.includes(job.state)
    )
  }

  canPause(status: FileStatus): boolean {
    return this.jobsOf(status, 'running').length > 0
  }

  /**
   * Stops sending. Of a file sent in chunks the server keeps what it has; a
   * small one starts over when it is resumed.
   */
  pause(status: FileStatus) {
    this.jobsOf(status, 'running').forEach((job) => job.stop('paused'))
    status.paused = true
    status.uploadSpeed = status.uploadSecondsLeft = undefined
    status.message = $localize`:@@upload.paused:Paused`
  }

  resume(status: FileStatus) {
    status.paused = false
    this.jobsOf(status, 'paused').forEach((job) => this.start(job))
  }

  canRetry(status: FileStatus): boolean {
    return this.jobsOf(status, 'failed').length > 0
  }

  /** Sends again what did not reach the server. */
  retry(status: FileStatus) {
    for (const job of this.jobsOf(status, 'failed')) {
      if (job.folder) {
        this.websocketStatusService.removeBatchFailure(status, job.failure)
      } else {
        status.phase = FileStatusPhase.STARTED
      }
      this.start(job)
    }
  }

  canCancel(status: FileStatus): boolean {
    return this.jobsOf(status, 'running', 'paused').length > 0
  }

  /**
   * Gives up sending. Files of a folder that are on the server already are
   * cancelled there, see UploadQueueService.
   */
  cancel(status: FileStatus) {
    status.paused = false
    for (const job of this.jobsOf(status, 'running', 'paused')) {
      job.stop('cancelled')
      this.jobs.delete(job)
      if (job.sessionId) {
        this.http.delete(this.sessionsUrl(job.sessionId)).subscribe({
          error: () => {}, // it expires by itself
        })
      }
      if (job.folder) {
        this.websocketStatusService.addBatchFailure(status, {
          filename: job.file.name,
          message: 'cancelled',
        })
      } else {
        this.websocketStatusService.dismiss(status)
      }
    }
    this.guardPage()
  }

  /** Forgets failed files whose entry the user has dismissed. */
  forget(status: FileStatus) {
    this.jobsOf(status, 'failed').forEach((job) => this.jobs.delete(job))
  }

  /**
   * Uploads what a file input with "webkitdirectory" returned.
   * @returns the number of files, 0 if no folder was chosen.
   */
  public uploadChosenFolder(files: File[], options: UploadOptions = {}) {
    foldersOf(files).forEach((folderFiles, name) =>
      this.uploadFolder(name, folderFiles, options)
    )
    return files.length
  }

  private metadata(options: UploadOptions): Record<string, string | number> {
    return {
      ...(options.folder ? { folder: options.folder } : {}),
      ...(options.folderPath ? { folder_path: options.folderPath } : {}),
    }
  }

  private start(job: UploadJob) {
    job.state = 'running'
    job.stop$ = new Subject<void>()
    job.failure = undefined
    job.attempts = 0
    this.jobs.add(job)
    this.guardPage()
    if (job.received || job.file.size > this.chunkedThreshold) {
      this.uploadChunked(job)
    } else {
      this.uploadWhole(job)
    }
  }

  private uploadWhole(job: UploadJob) {
    const { file, status, metadata, stop$ } = job
    if (job.folder) job.folder.reset(job)
    else status.currentPhaseProgress = 0

    let formData = new FormData()
    formData.append('document', file, file.name)
    formData.append('from_webui', 'true')
    Object.entries(metadata).forEach(([key, value]) =>
      formData.append(key, String(value))
    )

    status.message = $localize`:@@upload.waiting:Waiting to be uploaded...`

    this.slots.run((release) => {
      if (job.stop$ !== stop$ || job.state !== 'running') {
        // Paused or cancelled while it waited for its turn.
        release()
        return
      }
      status.message = $localize`Connecting...`
      const speed = new SpeedMeter(status, 0)
      this.documentService
        .uploadDocument(formData)
        .pipe(takeUntil(stop$), finalize(release))
        .subscribe({
          next: (event) => {
            if (event.type == HttpEventType.UploadProgress) {
              // The request is a little larger than the file it carries.
              const loaded = (event.loaded / (event.total || 1)) * file.size
              this.reportUpload(job, speed, loaded)
            } else if (event.type == HttpEventType.Response) {
              this.reportUpload(job, speed, file.size)
              this.finish(job, event.body['task_id'] ?? event.body.toString())
            }
          },
          error: (error) => void this.sendAgainOrFail(job, stop$, error),
        })
    })
  }

  /**
   * A file of an import is known to the server by its `import_item`: sending it
   * twice does no harm, so after a lost connection that happens by itself.
   */
  private async sendAgainOrFail(
    job: UploadJob,
    stop$: Subject<void>,
    error: HttpErrorResponse
  ) {
    if (
      !job.metadata['import_item'] ||
      !this.isRetryable(error) ||
      job.attempts >= this.maxRetries
    ) {
      this.failFromHttpError(job, error)
      return
    }
    if (typeof navigator !== 'undefined' && navigator.onLine === false) {
      job.shown.message = $localize`:@@upload.chunked.offline:No connection. The upload continues when it is back...`
      await waitForOnline()
    } else {
      job.shown.message = $localize`:@@upload.chunked.retrying:Connection lost, retrying...`
      await sleep(
        Math.min(
          this.retryMaxDelayMs,
          this.retryBaseDelayMs * 2 ** job.attempts++
        )
      )
    }
    // Not if it was paused, cancelled or started again meanwhile.
    if (job.stop$ === stop$ && job.state === 'running') this.uploadWhole(job)
  }

  private reportUpload(job: UploadJob, speed: SpeedMeter, loaded: number) {
    const status = job.shown
    let total = job.file.size
    if (job.folder) {
      loaded = job.folder.report(job, loaded)
      total = job.folder.total
    } else {
      speed.update(loaded, total)
      status.updateProgress(FileStatusPhase.UPLOADING, loaded, total)
    }
    status.message = $localize`:@@upload.chunked.progress:Uploading... ${formatBytes(loaded)} of ${formatBytes(total)}`
  }

  private failFromHttpError(job: UploadJob, error: HttpErrorResponse) {
    this.fail(
      job,
      error.error?.document ??
        $localize`HTTP error: ${error.status} ${error.statusText}`
    )
  }

  private fail(job: UploadJob, message: string) {
    job.state = 'failed'
    this.guardPage()
    if (job.folder) {
      job.failure = { filename: job.file.name, message: String(message) }
      this.websocketStatusService.addBatchFailure(job.shown, job.failure)
    } else if (job.received) {
      this.jobs.delete(job)
      this.guardPage()
      job.received.reject(new Error(String(message)))
    } else {
      this.websocketStatusService.fail(job.status, message)
    }
  }

  private sessionsUrl(...parts: Array<string | number>) {
    return [`${environment.apiBaseUrl}documents/upload_sessions`, ...parts]
      .join('/')
      .concat('/')
  }

  /**
   * Sends the file in chunks, several at a time. A failed chunk is retried
   * (waiting for the network to come back when offline); if the upload
   * still stops, choosing the same file again resumes it, because the server
   * keeps the chunks and tells which ones it has.
   */
  private async uploadChunked(job: UploadJob) {
    const { file, status, metadata, stop$ } = job
    status.message = $localize`Connecting...`

    let sent = 0
    try {
      let session = await this.withRetry(job, () => this.createSession(file))
      job.sessionId = session.id

      if (session.task_id) {
        // Completed before, only the response was lost.
        this.finish(job, session.task_id)
        return
      }

      const chunkLength = (index: number) =>
        Math.min(session.chunk_size, file.size - index * session.chunk_size)
      const received = new Set(session.received)
      sent = [...received].reduce((sum, i) => sum + chunkLength(i), 0)
      const inFlight = new Map<number, number>()
      // From what is already on the server, or a resumed upload would seem to
      // send gigabytes in its first second.
      const speed = new SpeedMeter(status, sent)
      const report = () => {
        let loaded = sent
        inFlight.forEach((bytes) => (loaded += bytes))
        this.reportUpload(job, speed, loaded)
      }

      this.reportUpload(job, speed, sent)
      if (received.size) {
        status.message = $localize`:@@upload.chunked.resuming:Resuming upload from ${Math.floor((sent / file.size) * 100)}%`
      }

      const pending: number[] = []
      for (let i = 0; i < session.total_chunks; i++) {
        if (!received.has(i)) pending.push(i)
      }

      const sendChunk = async (index: number) => {
        await this.withRetry(job, () =>
          this.putChunk(file, session, index, stop$, (bytes) => {
            inFlight.set(index, bytes)
            report()
          })
        )
        inFlight.delete(index)
        sent += chunkLength(index)
        report()
      }

      // The server checks the file type on chunk 0: send it alone first so
      // an unsupported file is refused before the rest is sent. A proxy that
      // refuses the chunk size (413) shows up here too: start over with
      // smaller chunks.
      if (pending[0] === 0) {
        pending.shift()
        while (true) {
          try {
            await sendChunk(0)
            break
          } catch (error) {
            if (
              error?.status !== 413 ||
              session.chunk_size / 2 < MiB ||
              received.size
            ) {
              throw error
            }
            await firstValueFrom(this.http.delete(this.sessionsUrl(session.id)))
            session = await this.withRetry(job, () =>
              this.createSession(file, session.chunk_size / 2)
            )
            job.sessionId = session.id
            pending.length = 0
            for (let i = 1; i < session.total_chunks; i++) pending.push(i)
          }
        }
      }

      const worker = async () => {
        while (pending.length) {
          const index = pending.shift()
          const release = await this.slots.acquire()
          try {
            if (job.stop$ !== stop$ || job.state !== 'running') {
              throw new UploadStopped()
            }
            await sendChunk(index)
          } finally {
            release()
          }
        }
      }
      await Promise.all(Array.from({ length: 4 }, () => worker()))

      if (job.received) {
        this.reportUpload(job, speed, file.size)
        this.jobs.delete(job)
        this.guardPage()
        job.received.resolve(session.id)
        return
      }

      status.message = $localize`:@@upload.chunked.finishing:Finishing upload...`
      const taskId = await this.withRetry(job, () =>
        firstValueFrom(
          this.http.post<string>(this.sessionsUrl(session.id, 'complete'), {
            from_webui: true,
            ...metadata,
          })
        )
      )
      this.reportUpload(job, speed, file.size)
      this.finish(job, taskId)
    } catch (error) {
      if (error instanceof UploadStopped) {
        // Paused or cancelled: the entry already says so.
      } else if (error instanceof UploadInterrupted) {
        this.fail(
          job,
          $localize`:@@upload.chunked.interrupted:Upload interrupted at ${Math.floor((sent / file.size) * 100)}%. Select the same file again to resume.`
        )
      } else if (error?.status === 413 && !error.error?.document) {
        this.fail(
          job,
          $localize`:@@upload.chunked.proxyLimit:The web server in front of the archive refused the upload (413). Allow larger requests there (nginx: client_max_body_size) or lower PAPERLESS_UPLOAD_CHUNK_SIZE_MB.`
        )
      } else if (error instanceof HttpErrorResponse) {
        this.failFromHttpError(job, error)
      } else {
        this.fail(job, String(error))
      }
    }
  }

  private finish(job: UploadJob, taskId: string) {
    const { status } = job
    this.jobs.delete(job)
    this.guardPage()
    if (job.state === 'cancelled') {
      // Too late to stop sending it, so it is cancelled on the server.
      this.http
        .post(`${environment.apiBaseUrl}upload_queue/cancel/`, {
          task_ids: [taskId],
        })
        .subscribe({ error: () => {} })
      return
    }
    // The messages of its task name the folder they belong to.
    if (job.folder) return
    status.paused = false
    status.uploadSpeed = status.uploadSecondsLeft = undefined
    status.updateProgress(FileStatusPhase.UPLOADING, 1, 1)
    this.websocketStatusService.attachTask(status, taskId)
    // The server may have started on it before answering.
    if (status.phase <= FileStatusPhase.UPLOADING) {
      status.message = $localize`Upload complete, waiting...`
    }
  }

  private createSession(file: File, chunkSize?: number) {
    return firstValueFrom(
      this.http.post<UploadSession>(this.sessionsUrl(), {
        filename: file.name,
        size: file.size,
        fingerprint: `${file.name}:${file.size}:${file.lastModified}`,
        ...(chunkSize ? { chunk_size: chunkSize } : {}),
      })
    )
  }

  private putChunk(
    file: File,
    session: UploadSession,
    index: number,
    stop$: Subject<void>,
    onProgress: (bytes: number) => void
  ): Promise<void> {
    const start = index * session.chunk_size
    const blob = file.slice(start, start + session.chunk_size)
    return new Promise((resolve, reject) => {
      this.http
        .put(this.sessionsUrl(session.id, 'chunks', index), blob, {
          headers: new HttpHeaders({
            'Content-Type': 'application/octet-stream',
          }),
          reportProgress: true,
          observe: 'events',
          context: new HttpContext().set(REPORT_UPLOAD, true),
        })
        .pipe(takeUntil(stop$))
        .subscribe({
          next: (event) => {
            if (event.type == HttpEventType.UploadProgress) {
              onProgress(event.loaded)
            } else if (event.type == HttpEventType.Response) {
              resolve()
            }
          },
          error: (error) => {
            onProgress(0)
            reject(error)
          },
          // After a response this changes nothing.
          complete: () => reject(new UploadStopped()),
        })
    })
  }

  private isRetryable(error: HttpErrorResponse) {
    // 0: network error, connection reset, server restarting.
    return [0, 408, 409, 423, 429, 500, 502, 503, 504].includes(error?.status)
  }

  /**
   * Runs a request, retrying transient failures with increasing waits.
   * While the browser is offline it waits for the connection instead of
   * using up retries.
   */
  private async withRetry<T>(
    job: UploadJob,
    request: () => Promise<T>
  ): Promise<T> {
    const { shown, stop$ } = job
    const stopped = () => job.stop$ !== stop$ || job.state !== 'running'
    for (let attempt = 0; ; attempt++) {
      if (stopped()) throw new UploadStopped()
      try {
        return await request()
      } catch (error) {
        if (stopped()) throw new UploadStopped()
        // 409 from "complete" is a race with another tab: retrying settles it.
        if (!this.isRetryable(error)) throw error
        if (attempt >= this.maxRetries) throw new UploadInterrupted()
        if (typeof navigator !== 'undefined' && navigator.onLine === false) {
          shown.message = $localize`:@@upload.chunked.offline:No connection. The upload continues when it is back...`
          await waitForOnline()
          attempt = -1
          continue
        }
        shown.message = $localize`:@@upload.chunked.retrying:Connection lost, retrying...`
        await sleep(
          Math.min(this.retryMaxDelayMs, this.retryBaseDelayMs * 2 ** attempt)
        )
      }
    }
  }

  /** Warns before the page is left while files are still to be sent. */
  private guardPage() {
    this.settle()
    const unfinished = [...this.jobs].some(
      (job) => job.state === 'running' || job.state === 'paused'
    )
    if (unfinished === this.guarded) return
    this.guarded = unfinished
    if (unfinished) window.addEventListener('beforeunload', this.beforeUnload)
    else window.removeEventListener('beforeunload', this.beforeUnload)
  }
}

/** The files of a "webkitdirectory" input by the folder they were chosen with. */
export function foldersOf(files: File[]): Map<string, FolderFile[]> {
  const roots = new Map<string, FolderFile[]>()
  for (const file of files) {
    const folders = file.webkitRelativePath.split('/').slice(0, -1)
    if (!folders.length) continue
    const root = roots.get(folders[0]) ?? []
    root.push({ file, path: folders.join('/') })
    roots.set(folders[0], root)
  }
  return roots
}

/** crypto.randomUUID exists only on https pages and localhost. */
function uuidFallback(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 0x0f) | 0x40
  bytes[8] = (bytes[8] & 0x3f) | 0x80
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
  return hex.replace(/^(.{8})(.{4})(.{4})(.{4})(.{12})$/, '$1-$2-$3-$4-$5')
}

function sleep(ms: number) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function waitForOnline(): Promise<void> {
  return new Promise((resolve) =>
    window.addEventListener('online', () => resolve(), { once: true })
  )
}

export function formatBytes(bytes: number): string {
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`
  if (bytes >= 10 * MiB) return `${Math.round(bytes / MiB)} MB`
  if (bytes >= MiB) return `${(bytes / MiB).toFixed(1)} MB`
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`
  return `${Math.round(bytes)} B`
}
