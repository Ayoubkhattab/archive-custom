import { DecimalPipe } from '@angular/common'
import { Component, inject, OnDestroy, OnInit } from '@angular/core'
import { FormsModule } from '@angular/forms'
import { NgbActiveModal, NgbPaginationModule } from '@ng-bootstrap/ng-bootstrap'
import { NgxBootstrapIconsModule } from 'ngx-bootstrap-icons'
import { firstValueFrom } from 'rxjs'
import {
  FINISHED_IMPORT,
  FolderImport,
  FolderImportFile,
  FolderImportOptions,
  FolderImportPreview,
} from 'src/app/data/folder-import'
import { ConflictPolicy, FolderDestination } from 'src/app/data/folder-tree'
import { FolderPlacesService } from 'src/app/services/folder-places.service'
import {
  FolderImportService,
  ImportDestination,
} from 'src/app/services/rest/folder-import.service'
import { FolderService } from 'src/app/services/rest/folder.service'
import {
  ArchiveUpload,
  FolderFile,
  formatBytes,
  UploadDocumentsService,
} from 'src/app/services/upload-documents.service'
import {
  CONFLICT_LABELS,
  CONFLICT_POLICIES,
  FOLDER_MESSAGES,
  folderErrorMessage,
  IMPORT_STATUS_LABELS,
} from 'src/app/utils/folder-messages'
import {
  folderNameError,
  folderPathText,
  splitFolderPath,
} from 'src/app/utils/folder-names'
import { FolderPickerComponent } from '../folder-picker/folder-picker.component'

/** What the user chose to upload. */
export type ImportSource =
  | { kind: 'zip'; file: File }
  | { kind: 'folder'; name: string; files: FolderFile[] }

type Step = 'destination' | 'reading' | 'preview' | 'running' | 'finished'

const POLL_MS = 1000
const FILES_PER_PAGE = 50

/**
 * Uploading an archive or a folder: where to, what will happen, then do it.
 * Several are gone through one after the other, with the same destination.
 * Closing the dialog while files are processed stops nothing.
 */
@Component({
  selector: 'pngx-folder-import-dialog',
  templateUrl: './folder-import-dialog.component.html',
  styleUrls: ['./folder-import-dialog.component.scss'],
  imports: [
    DecimalPipe,
    FolderPickerComponent,
    FormsModule,
    NgbPaginationModule,
    NgxBootstrapIconsModule,
  ],
})
export class FolderImportDialogComponent implements OnInit, OnDestroy {
  readonly activeModal = inject(NgbActiveModal)
  private imports = inject(FolderImportService)
  private folderService = inject(FolderService)
  private places = inject(FolderPlacesService)
  private uploads = inject(UploadDocumentsService)

  sources: ImportSource[] = []
  /** Ordinary files chosen along with them. */
  files: File[] = []
  /** The folder that was open; only a proposal until the user confirms. */
  initial: number | null | undefined

  step: Step = 'destination'
  index = 0
  destination: FolderDestination | null = null
  upload: ArchiveUpload | null = null
  current: FolderImport | null = null
  preview: FolderImportPreview | null = null
  rows: FolderImportFile[] = []
  rowCount = 0
  page = 1
  issue = 'any'
  showAllFolders = false
  busy = false
  error = ''

  readonly pageSize = FILES_PER_PAGE
  readonly policies = CONFLICT_POLICIES
  readonly conflictLabels = CONFLICT_LABELS
  readonly statusLabels = IMPORT_STATUS_LABELS
  readonly formatBytes = formatBytes
  readonly pathText = folderPathText

  private timer?: ReturnType<typeof setTimeout>
  private closed = false

  get source(): ImportSource | undefined {
    return this.sources[this.index]
  }

  get sourceName(): string {
    if (!this.source) return ''
    return this.source.kind === 'zip' ? this.source.file.name : this.source.name
  }

  get destinationText(): string {
    const path =
      this.preview?.classification_path ?? this.destination?.path ?? []
    return path.length
      ? folderPathText(path)
      : $localize`:@@folder.topLevel:Top level`
  }

  ngOnInit(): void {
    if (!this.sources.length && !this.files.length) this.activeModal.dismiss()
  }

  ngOnDestroy(): void {
    this.closed = true
    clearTimeout(this.timer)
    // Nothing was confirmed: give back the space on the server.
    if (this.step === 'reading' || this.step === 'preview') this.discard()
  }

  private discard(): void {
    this.upload?.cancel()
    if (this.current && !FINISHED_IMPORT.includes(this.current.status)) {
      this.imports.cancel(this.current.id).subscribe({ error: () => {} })
    }
  }

  // ── 1. Where to ────────────────────────────────────────────────────────────

  async confirmDestination(): Promise<void> {
    if (!this.destination) return
    this.error = ''
    if (this.files.length) {
      // Ordinary files need no preview, only a folder that exists.
      const folder = await this.existingFolder()
      if (folder === undefined) return
      this.files.forEach((file) =>
        this.uploads.uploadFile(file, { folder: folder ?? undefined })
      )
      this.files = []
      if (!this.sources.length) {
        this.activeModal.close()
        return
      }
    }
    await this.read()
  }

  /** Creates what the user agreed to create; undefined if that failed. */
  private async existingFolder(): Promise<number | null | undefined> {
    this.busy = true
    try {
      let { id } = this.destination
      for (const name of this.destination.segments) {
        id = (await firstValueFrom(this.folderService.create(name, id))).id
      }
      this.destination = { ...this.destination, id, segments: [] }
      if (id !== null) this.places.visited(id)
      return id
    } catch (error) {
      this.error = folderErrorMessage(error)
      return undefined
    } finally {
      this.busy = false
    }
  }

  private get importDestination(): ImportDestination {
    const { id, segments } = this.destination
    return {
      destination: id,
      segments,
      // The picker only hands over new folders the user has agreed to.
      create_segments: segments.length > 0,
    }
  }

  // ── 2. Sending and reading the archive ─────────────────────────────────────

  private async read(): Promise<void> {
    const source = this.source
    this.step = 'reading'
    this.error = ''
    this.current = this.preview = null
    this.page = 1
    this.issue = 'any'
    try {
      if (source.kind === 'zip') {
        this.upload = this.uploads.uploadArchive(source.file)
        const session = await this.upload.session
        this.upload = null
        this.current = await firstValueFrom(
          this.imports.createFromUpload(session, this.importDestination)
        )
        while (this.current.status === 'analyzing') {
          await this.wait()
          if (this.closed) return
          this.current = await firstValueFrom(this.imports.get(this.current.id))
        }
      } else {
        this.current = await firstValueFrom(
          this.imports.createFromFolder(
            source.name,
            source.files.map(({ file, path }) => ({
              path: `${path}/${file.name}`,
              size: file.size,
            })),
            this.importDestination
          )
        )
      }
      if (this.closed) {
        this.discard()
        return
      }
      if (this.current.status !== 'ready') {
        this.step = 'finished'
        return
      }
      await this.loadPreview()
      this.step = 'preview'
    } catch (error) {
      if (this.closed) return
      this.error =
        error instanceof Error ? error.message : folderErrorMessage(error)
      this.upload = null
      this.step = 'destination'
    }
  }

  private wait(): Promise<void> {
    return new Promise((resolve) => {
      this.timer = setTimeout(resolve, POLL_MS)
    })
  }

  // ── 3. What will happen ────────────────────────────────────────────────────

  private async loadPreview(): Promise<void> {
    this.preview = await firstValueFrom(this.imports.preview(this.current.id))
    if (this.issue !== 'any' && !this.preview.summary.issues[this.issue]) {
      this.issue = 'any'
    }
    await this.loadRows()
  }

  async loadRows(): Promise<void> {
    const { count, results } = await firstValueFrom(
      this.imports.files(this.current.id, this.issue, this.page, this.pageSize)
    )
    this.rows = results
    this.rowCount = count
    if (!results.length && this.page > 1) {
      this.page = 1
      await this.loadRows()
    }
  }

  get issues(): { code: string; label: string; count: number }[] {
    return Object.entries(this.preview?.summary.issues ?? {}).map(
      ([code, count]) => ({ code, count, label: this.message(code) })
    )
  }

  /** Issues of folders are not listed by file. */
  isFileIssue(code: string): boolean {
    return code !== 'empty_folder' && code !== 'name_differs_by_case'
  }

  /** The folders that will be there, drawn as a tree. */
  get folders() {
    const all = (this.preview?.folders ?? []).filter(
      (folder) => folder.created || folder.files
    )
    return this.showAllFolders ? all : all.slice(0, 100)
  }

  get hiddenFolders(): number {
    const all = (this.preview?.folders ?? []).filter(
      (folder) => folder.created || folder.files
    )
    return all.length - this.folders.length
  }

  /** What else there is to say about a file, besides why it is left out. */
  otherIssues(row: FolderImportFile): string[] {
    return row.issues.filter((code) => code !== row.skip_reason)
  }

  message(code: string): string {
    return FOLDER_MESSAGES[code] ?? code
  }

  /** Runs a change of the plan and shows the new one. */
  private async change(request: () => Promise<unknown>): Promise<void> {
    this.busy = true
    this.error = ''
    try {
      await request()
      await this.loadPreview()
    } catch (error) {
      this.error = folderErrorMessage(error)
    } finally {
      this.busy = false
    }
  }

  setOption<K extends keyof FolderImportOptions>(
    key: K,
    value: FolderImportOptions[K]
  ): Promise<void> {
    return this.change(() =>
      firstValueFrom(this.imports.update(this.current.id, { [key]: value }))
    )
  }

  async showIssue(code: string): Promise<void> {
    this.issue = code
    this.page = 1
    await this.change(() => Promise.resolve())
  }

  resolve(
    row: FolderImportFile,
    resolution: ConflictPolicy | ''
  ): Promise<void> {
    return this.change(() =>
      firstValueFrom(
        this.imports.resolve(this.current.id, [row.id], { resolution })
      )
    )
  }

  mappedText(row: FolderImportFile): string {
    return (row.mapped_to ?? []).join(' > ')
  }

  /** Puts a file into another folder below the destination. */
  async map(row: FolderImportFile, path: string): Promise<void> {
    const names = splitFolderPath(path)
    const wrong = names.map(folderNameError).find(Boolean)
    if (wrong) {
      this.error = FOLDER_MESSAGES[wrong]
      return
    }
    if (names.join('/') === (row.mapped_to ?? []).join('/')) return
    await this.change(() =>
      firstValueFrom(
        this.imports.resolve(this.current.id, [row.id], {
          mapped_to: names.length ? names : null,
        })
      )
    )
  }

  async back(): Promise<void> {
    this.discard()
    this.current = this.preview = null
    this.step = 'destination'
  }

  // ── 4. Doing it ────────────────────────────────────────────────────────────

  async commit(): Promise<void> {
    const source = this.source
    this.busy = true
    this.error = ''
    try {
      this.current = await firstValueFrom(this.imports.commit(this.current.id))
    } catch (error) {
      this.error = folderErrorMessage(error)
      this.busy = false
      return
    }
    this.busy = false
    this.step = 'running'
    if (this.current.destination !== null) {
      this.places.visited(this.current.destination)
    }
    if (source.kind === 'folder') {
      this.uploads.uploadImportedFolder(this.current, source.files)
    }
    this.folderService.noteChange()
    await this.follow()
  }

  private async follow(): Promise<void> {
    while (!FINISHED_IMPORT.includes(this.current.status)) {
      await this.wait()
      if (this.closed) return
      try {
        this.current = await firstValueFrom(this.imports.get(this.current.id))
      } catch {
        // The connection may come back; the import goes on without us.
      }
    }
    this.step = 'finished'
    this.folderService.noteChange()
  }

  /** 0..100 of the stage it is in. */
  get percent(): number {
    if (this.upload)
      return Math.round(this.upload.status.getUploadFraction() * 100)
    const { bytes_done, bytes_total, files_done, files_total } =
      this.current ?? ({} as FolderImport)
    if (bytes_total)
      return Math.min(100, Math.round((bytes_done / bytes_total) * 100))
    return files_total ? Math.round((files_done / files_total) * 100) : 0
  }

  async cancelImport(): Promise<void> {
    try {
      this.current = await firstValueFrom(this.imports.cancel(this.current.id))
    } catch (error) {
      this.error = folderErrorMessage(error)
    }
  }

  async rollback(): Promise<void> {
    this.busy = true
    this.error = ''
    try {
      await firstValueFrom(this.imports.rollback(this.current.id))
      this.current = await firstValueFrom(this.imports.get(this.current.id))
      this.folderService.noteChange()
    } catch (error) {
      this.error = folderErrorMessage(error)
    } finally {
      this.busy = false
    }
  }

  // ── 5. What became of it ───────────────────────────────────────────────────

  count(status: string): number {
    return this.current?.items?.[status] ?? 0
  }

  get reportUrl(): string {
    return this.imports.reportUrl(this.current.id)
  }

  get hasNext(): boolean {
    return this.index + 1 < this.sources.length
  }

  async next(): Promise<void> {
    this.index++
    await this.read()
  }
}
