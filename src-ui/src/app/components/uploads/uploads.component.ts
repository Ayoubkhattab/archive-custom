import { FolderUploadService } from 'src/app/services/folder-upload.service'
import { DatePipe, NgTemplateOutlet } from '@angular/common'
import { Component, inject, OnDestroy, OnInit } from '@angular/core'
import { FormsModule } from '@angular/forms'
import { RouterModule } from '@angular/router'
import { NgbPaginationModule } from '@ng-bootstrap/ng-bootstrap'
import { NgxBootstrapIconsModule } from 'ngx-bootstrap-icons'
import { debounceTime, merge, Subject, Subscription, timer } from 'rxjs'
import { takeUntil, throttleTime } from 'rxjs/operators'
import {
  QueueAction,
  QueuedFile,
  QueueFilter,
  QueueSelection,
  QueueSummary,
} from 'src/app/data/queued-file'
import { DialogService } from 'src/app/services/dialog.service'
import {
  PermissionAction,
  PermissionsService,
  PermissionType,
} from 'src/app/services/permissions.service'
import { DocumentService } from 'src/app/services/rest/document.service'
import { UploadQueueService } from 'src/app/services/rest/upload-queue.service'
import { ToastService } from 'src/app/services/toast.service'
import {
  formatBytes,
  UploadDocumentsService,
} from 'src/app/services/upload-documents.service'
import {
  FILE_STATUS_MESSAGES,
  FileStatus,
  FileStatusPhase,
  WebsocketStatusService,
} from 'src/app/services/websocket-status.service'
import { PageHeaderComponent } from '../common/page-header/page-header.component'

/** For what others upload, and where the status connection does not work. */
const REFRESH_MS = 5000

interface FilterTab {
  id: QueueFilter | null
  label: string
  icon: string
  color: string
}

const DONE_TEXT: Record<QueueAction, (count: number) => string> = {
  cancel: (n) => `أُلغي ${n} ملف.`,
  retry: (n) => `أُعيد ${n} ملف إلى المعالجة.`,
  move_to_front: (n) => `سيُعالج ${n} ملف قبل غيره.`,
  clear: (n) => `أُزيل ${n} ملف من القائمة.`,
}

/** See DAMAGED and PROTECTED in documents/parsers.py. */
const UNREAD_REASONS = {
  damaged: 'الملف تالف أو غير مكتمل',
  protected: 'الملف محمي بكلمة مرور',
}

/**
 * Managing uploads: what this browser is still sending, and below it what the
 * server has received, page by page, with live progress.
 */
@Component({
  selector: 'pngx-uploads',
  templateUrl: './uploads.component.html',
  styleUrls: ['./uploads.component.scss'],
  imports: [
    DatePipe,
    FormsModule,
    NgbPaginationModule,
    NgTemplateOutlet,
    NgxBootstrapIconsModule,
    PageHeaderComponent,
    RouterModule,
  ],
})
export class UploadsComponent implements OnInit, OnDestroy {
  private queueService = inject(UploadQueueService)
  private folderUploadService = inject(FolderUploadService)
  private statusService = inject(WebsocketStatusService)
  private documentService = inject(DocumentService)
  private dialogService = inject(DialogService)
  private toastService = inject(ToastService)
  private permissionsService = inject(PermissionsService)
  readonly uploads = inject(UploadDocumentsService)

  readonly formatBytes = formatBytes
  readonly tabs: FilterTab[] = [
    { id: null, label: 'الكل', icon: 'list-ul', color: 'secondary' },
    { id: 'processing', label: 'قيد المعالجة', icon: 'cpu', color: 'primary' },
    {
      id: 'waiting',
      label: 'في الانتظار',
      icon: 'hourglass-split',
      color: 'secondary',
    },
    { id: 'failed', label: 'فشلت', icon: 'x-circle', color: 'danger' },
    { id: 'done', label: 'اكتملت', icon: 'check-circle', color: 'success' },
    {
      id: 'unread',
      label: 'حُفظت بلا نص',
      icon: 'exclamation-triangle',
      color: 'warning',
    },
    { id: 'cancelled', label: 'أُلغيت', icon: 'slash-circle', color: 'dark' },
  ]

  files: QueuedFile[] = []
  count = 0
  summary?: QueueSummary
  page = 1
  pageSize = 50
  filter: QueueFilter | null = null
  search = ''
  batch?: { id: string; name: string }
  loading = true
  /** An action is being carried out on the server. */
  busy = false

  selected = new Set<string>()
  /** Everything in the open tab, not only what this page shows. */
  allSelected = false

  private searchChanged = new Subject<void>()
  private unsubscribe = new Subject<void>()
  private request?: Subscription

  get canUpload(): boolean {
    return this.permissionsService.currentUserCan(
      PermissionAction.Add,
      PermissionType.Document
    )
  }

  ngOnInit(): void {
    this.load()
    merge(
      this.statusService.onDocumentDetected(),
      this.statusService.onDocumentConsumptionFinished(),
      this.statusService.onDocumentConsumptionFailed()
    )
      .pipe(
        throttleTime(1500, undefined, { leading: true, trailing: true }),
        takeUntil(this.unsubscribe)
      )
      .subscribe(() => this.load())
    timer(REFRESH_MS, REFRESH_MS)
      .pipe(takeUntil(this.unsubscribe))
      .subscribe(() => {
        if (!document.hidden && !this.request) this.load()
      })
    this.searchChanged
      .pipe(debounceTime(300), takeUntil(this.unsubscribe))
      .subscribe(() => this.showFirstPage())
  }

  ngOnDestroy(): void {
    this.unsubscribe.next()
    this.unsubscribe.complete()
    this.request?.unsubscribe()
  }

  // ── This browser ─────────────────────────────────────────────────────────

  /** What is being sent, waits to be sent, or could not be sent. */
  get sending(): FileStatus[] {
    return this.statusService
      .getConsumerStatus()
      .filter(
        (s) =>
          s.uploaded && (this.uploads.canCancel(s) || this.uploads.canRetry(s))
      )
  }

  get sendingSpeed(): string {
    const speed = this.sending.reduce((sum, s) => sum + (s.uploadSpeed ?? 0), 0)
    return speed ? `${formatBytes(speed)}/s` : ''
  }

  get anyRunning(): boolean {
    return this.sending.some((s) => this.uploads.canPause(s))
  }

  get anyPaused(): boolean {
    return this.sending.some((s) => s.paused)
  }

  uploadPercent(status: FileStatus): number {
    return status.phase === FileStatusPhase.FAILED
      ? 0
      : Math.floor(status.getUploadFraction() * 100)
  }

  uploadColor(status: FileStatus): string {
    if (status.paused) return 'secondary'
    return this.uploads.canRetry(status) ? 'danger' : 'primary'
  }

  timeLeft(status: FileStatus): string {
    const seconds = status.uploadSecondsLeft
    if (seconds === undefined || !Number.isFinite(seconds)) return ''
    return formatDuration(seconds)
  }

  pauseAll(): void {
    this.sending
      .filter((s) => this.uploads.canPause(s))
      .forEach((s) => this.uploads.pause(s))
  }

  resumeAll(): void {
    this.sending.filter((s) => s.paused).forEach((s) => this.uploads.resume(s))
  }

  async cancelUpload(status: FileStatus): Promise<void> {
    const confirmed = await this.dialogService.confirm({
      title: `إلغاء رفع «${status.filename}»`,
      message: status.folderUpload
        ? 'يتوقف رفع الملفات الباقية، وتُلغى ملفات المجلد التي وصلت ولم تُعالج بعد. ما أُضيف إلى الأرشيف يبقى فيه.'
        : 'يتوقف الرفع ويُحذف ما وصل منه إلى الخادم.',
      tone: 'danger',
      icon: 'x-circle',
      confirmLabel: 'إلغاء الرفع',
      cancelLabel: 'رجوع',
    })
    if (!confirmed) return
    const batchId = status.folderUpload ? status.taskId : undefined
    this.uploads.cancel(status)
    if (batchId) this.run('cancel', { batch_id: batchId }, false)
  }

  dismissUpload(status: FileStatus): void {
    this.uploads.forget(status)
    this.statusService.dismiss(status)
  }

  onFilesChosen(event: Event): void {
    const files = takeFiles(event)
    if (FolderUploadService.needsDialog(files)) {
      void this.folderUploadService.open(files, [])
    } else {
      files.forEach((file) => this.uploads.uploadFile(file))
    }
  }

  onFolderChosen(event: Event): void {
    this.uploads.uploadChosenFolder(takeFiles(event))
  }

  // ── The server ───────────────────────────────────────────────────────────

  load(): void {
    this.request?.unsubscribe()
    this.request = undefined
    const request = this.queueService
      .list(this.page, this.pageSize, {
        state: this.filter ?? undefined,
        search: this.search.trim(),
        batch_id: this.batch?.id,
      })
      .subscribe({
        next: ({ results, count, summary }) => {
          this.files = results
          this.count = count
          this.summary = summary
          this.loading = false
        },
        error: (error) => {
          this.request = undefined
          this.loading = false
          if (error?.status === 404 && this.page > 1) {
            // The last page has emptied.
            this.page = 1
            this.load()
          } else if (!this.files.length) {
            this.toastService.showError('تعذّر تحميل قائمة الملفات', error)
          }
        },
        complete: () => (this.request = undefined),
      })
    if (!request.closed) this.request = request
  }

  showFirstPage(): void {
    this.page = 1
    this.clearSelection()
    this.load()
  }

  setFilter(filter: QueueFilter | null): void {
    this.filter = filter
    this.showFirstPage()
  }

  onSearch(): void {
    this.searchChanged.next()
  }

  /** Only the files of the folder or archive this one came with; or all. */
  showBatch(file?: QueuedFile): void {
    this.batch = file
      ? { id: file.batch_id, name: file.batch_name ?? '' }
      : undefined
    this.showFirstPage()
  }

  onPageChange(page: number): void {
    this.page = page
    if (!this.allSelected) this.clearSelection()
    this.load()
  }

  tabCount(tab: FilterTab): number {
    if (!this.summary) return 0
    if (tab.id) return this.summary[tab.id]
    const { waiting, processing, done, failed, cancelled } = this.summary
    return waiting + processing + done + failed + cancelled
  }

  /** What the status connection last said about the file. */
  private live(file: QueuedFile): FileStatus | undefined {
    return this.statusService
      .getConsumerStatus()
      .find((s) => s.taskId === file.task_id)
  }

  /** Null while it is not known. */
  percent(file: QueuedFile): number | null {
    const live = this.live(file)
    if (
      file.state !== 'processing' ||
      live?.phase !== FileStatusPhase.WORKING
    ) {
      return null
    }
    return Math.floor(live.getProcessingFraction() * 100)
  }

  stateTab(file: QueuedFile): FilterTab {
    const id = file.state === 'done' && file.message ? 'unread' : file.state
    return this.tabs.find((tab) => tab.id === id)
  }

  describe(file: QueuedFile): string {
    if (file.cancelling) return 'جارٍ الإلغاء بعد الخطوة الحالية…'
    switch (file.state) {
      case 'waiting':
        return file.queue === 'urgent' ? 'في مقدمة الانتظار' : 'ينتظر دوره'
      case 'processing': {
        const { detail, message } = this.live(file) ?? {}
        if (detail?.stage === 'ocr') {
          return `التعرّف على النص: صفحة ${detail.current} من ${detail.total}`
        }
        if (detail?.stage === 'pdfa') {
          return `إنشاء نسخة الأرشفة: صفحة ${detail.current} من ${detail.total}`
        }
        if (detail?.stage === 'unpack') {
          return `فكّ الأرشيف: ملف ${detail.current} من ${detail.total}`
        }
        return message ?? 'قيد المعالجة…'
      }
      case 'done':
        return file.message
          ? `حُفظ بلا نص: ${UNREAD_REASONS[file.message] ?? file.message}`
          : 'اكتملت المعالجة'
      case 'cancelled':
        return 'أُلغي'
      case 'failed':
        if (file.related_document) return 'الملف نفسه موجود في الأرشيف'
        return (
          FILE_STATUS_MESSAGES[file.message] ?? file.message ?? 'فشلت المعالجة'
        )
    }
  }

  duration(file: QueuedFile): string {
    if (!file.date_started) return ''
    const end = file.date_done ? new Date(file.date_done) : new Date()
    const seconds = (+end - +new Date(file.date_started)) / 1000
    return seconds >= 0 ? formatDuration(seconds) : ''
  }

  // ── Selection and actions ────────────────────────────────────────────────

  toggle(file: QueuedFile): void {
    this.allSelected = false
    if (!this.selected.delete(file.task_id)) this.selected.add(file.task_id)
  }

  get pageSelected(): boolean {
    return (
      this.files.length > 0 &&
      this.files.every((f) => this.selected.has(f.task_id))
    )
  }

  togglePage(): void {
    const select = !this.pageSelected
    this.clearSelection()
    if (select) this.files.forEach((f) => this.selected.add(f.task_id))
  }

  /** Only what the server can be told in one: a state or a folder. */
  get canSelectAll(): boolean {
    return (
      this.pageSelected &&
      this.count > this.files.length &&
      !this.search.trim() &&
      (!!this.filter || !!this.batch)
    )
  }

  clearSelection(): void {
    this.selected.clear()
    this.allSelected = false
  }

  get selectionCount(): number {
    return this.allSelected ? this.count : this.selected.size
  }

  private get selection(): QueueSelection {
    if (!this.allSelected) return { task_ids: [...this.selected] }
    return {
      ...(this.filter ? { state: this.filter } : {}),
      ...(this.batch ? { batch_id: this.batch.id } : {}),
    }
  }

  async runOnSelection(action: QueueAction): Promise<void> {
    // As it is now: the list changes while the question is open.
    const selection = this.selection
    if (await this.confirm(action, `${this.selectionCount} ملف`)) {
      this.run(action, selection)
    }
  }

  async runOn(action: QueueAction, file: QueuedFile): Promise<void> {
    const harmless = action === 'clear' && !file.can_retry
    if (harmless || (await this.confirm(action, `«${file.filename}»`))) {
      this.run(action, { task_ids: [file.task_id] })
    }
  }

  async runOnState(action: QueueAction, state: QueueFilter): Promise<void> {
    if (await this.confirm(action, `${this.summary[state]} ملف`)) {
      this.run(action, { state })
    }
  }

  private confirm(action: QueueAction, what: string): Promise<boolean> {
    if (action === 'cancel') {
      return this.dialogService.confirm({
        title: `إلغاء معالجة ${what}`,
        message:
          'لن تُضاف الملفات غير المكتملة إلى الأرشيف، وتُحذف نسختها المرفوعة من الخادم. ما اكتمل لا يتأثر.',
        tone: 'danger',
        icon: 'x-circle',
        confirmLabel: 'إلغاء المعالجة',
        cancelLabel: 'رجوع',
      })
    }
    if (action === 'clear') {
      return this.dialogService.confirm({
        title: `إزالة ${what} من القائمة`,
        message:
          'مستندات الأرشيف لا تتأثر. أما الملفات التي فشلت فتُحذف نسختها المرفوعة، ولا يمكن بعدها إعادة المحاولة دون رفعها من جديد.',
        tone: 'warning',
        icon: 'trash',
        confirmLabel: 'إزالة',
        cancelLabel: 'رجوع',
      })
    }
    return Promise.resolve(true)
  }

  private run(
    action: QueueAction,
    selection: QueueSelection,
    announce = true
  ): void {
    this.busy = true
    this.queueService.run(action, selection).subscribe({
      next: (count) => {
        this.busy = false
        this.clearSelection()
        if (announce) {
          this.toastService.showInfo(
            count ? DONE_TEXT[action](count) : 'لا يوجد ما ينطبق عليه الإجراء.'
          )
        }
        this.load()
      },
      error: (error) => {
        this.busy = false
        this.toastService.showError('تعذّر تنفيذ الإجراء', error)
      },
    })
  }

  /** Reads a stored document's file once more. */
  readAgain(file: QueuedFile): void {
    this.documentService
      .bulkEdit([Number(file.related_document)], 'reprocess', {})
      .subscribe({
        next: () =>
          this.toastService.showInfo('ستُعاد قراءة المستند في الخلفية.'),
        error: (error) =>
          this.toastService.showError('تعذّرت إعادة القراءة', error),
      })
  }
}

function takeFiles(event: Event): File[] {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  // So that the same file can be chosen again, which resumes its upload.
  input.value = ''
  return files
}

export function formatDuration(seconds: number): string {
  const s = Math.round(seconds)
  const pad = (n: number) => String(n).padStart(2, '0')
  const hours = Math.floor(s / 3600)
  const minutes = Math.floor((s % 3600) / 60)
  return hours
    ? `${hours}:${pad(minutes)}:${pad(s % 60)}`
    : `${minutes}:${pad(s % 60)}`
}
