import { DecimalPipe } from '@angular/common'
import { Component, inject, OnDestroy, OnInit } from '@angular/core'
import { FormsModule } from '@angular/forms'
import { NgbActiveModal, NgbPaginationModule } from '@ng-bootstrap/ng-bootstrap'
import { NgxBootstrapIconsModule } from 'ngx-bootstrap-icons'
import { firstValueFrom, Observable } from 'rxjs'
import { Correspondent } from 'src/app/data/correspondent'
import { DocumentClassification } from 'src/app/data/document-classification'
import { DocumentType } from 'src/app/data/document-type'
import {
  FINISHED_IMPORT,
  FolderImport,
  FolderImportFile,
  FolderImportOptions,
  FolderImportPreview,
  SharedMetadata,
} from 'src/app/data/folder-import'
import { ConflictPolicy, FolderDestination } from 'src/app/data/folder-tree'
import { ObjectWithId } from 'src/app/data/object-with-id'
import { Results } from 'src/app/data/results'
import {
  PermissionAction,
  PermissionsService,
  PermissionType,
} from 'src/app/services/permissions.service'
import { CorrespondentService } from 'src/app/services/rest/correspondent.service'
import { DocumentClassificationService } from 'src/app/services/rest/document-classification.service'
import { DocumentTypeService } from 'src/app/services/rest/document-type.service'
import {
  FolderImportRunnerService,
  ImportRun,
} from 'src/app/services/folder-import-runner.service'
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
  combineImports,
  combinePreviews,
  FILES_PER_PART,
  splitIntoParts,
  withoutProgramFiles,
} from 'src/app/utils/folder-import-parts'
import {
  folderNameError,
  folderPathText,
  splitFolderPath,
} from 'src/app/utils/folder-names'
import { SelectComponent } from '../../common/input/select/select.component'
import { TagsComponent } from '../../common/input/tags/tags.component'
import { FolderPickerComponent } from '../folder-picker/folder-picker.component'

/** What the user chose to upload. */
export type ImportSource =
  | { kind: 'zip'; file: File }
  | {
      kind: 'folder'
      name: string
      files: FolderFile[]
      /** Documents chosen one by one: they have no folder of their own. */
      loose?: boolean
    }

type Step = 'destination' | 'reading' | 'preview' | 'running' | 'finished'

const POLL_MS = 1000
const FILES_PER_PAGE = 50

/** A file of the list, with the part of the import it belongs to. */
type Row = FolderImportFile & { part: number }

/**
 * Uploading an archive or a folder: where to, what will happen, then do it.
 * Several are gone through one after the other, with the same destination.
 * Closing the dialog while files are processed stops nothing.
 *
 * A large folder is split into parts that are planned and confirmed together;
 * FolderImportRunnerService then sends one after the other.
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
    SelectComponent,
    TagsComponent,
  ],
})
export class FolderImportDialogComponent implements OnInit, OnDestroy {
  readonly activeModal = inject(NgbActiveModal)
  private imports = inject(FolderImportService)
  private folderService = inject(FolderService)
  private places = inject(FolderPlacesService)
  private uploads = inject(UploadDocumentsService)
  private runner = inject(FolderImportRunnerService)
  private permissions = inject(PermissionsService)
  private documentTypeService = inject(DocumentTypeService)
  private correspondentService = inject(CorrespondentService)
  private classificationService = inject(DocumentClassificationService)

  sources: ImportSource[] = []
  /** The folder that was open; only a proposal until the user confirms. */
  initial: number | null | undefined

  step: Step = 'destination'
  index = 0
  destination: FolderDestination | null = null
  upload: ArchiveUpload | null = null
  /** What is imported, as one, whether or not it is in parts. */
  current: FolderImport | null = null
  parts: FolderImport[] = []
  run: ImportRun | null = null
  /** Files of programs and the system that are not even sent. */
  leftOut: { name: string; count: number }[] = []
  leftOutCount = 0
  includePrograms = false
  metadata: SharedMetadata = {
    document_type: null,
    correspondent: null,
    classification: null,
    tags: [],
  }
  documentTypes: DocumentType[] = []
  correspondents: Correspondent[] = []
  classifications: DocumentClassification[] = []
  dateSource: 'file' | 'upload' | 'chosen' = 'file'
  readonly today = new Date().toLocaleDateString('sv')

  setDateSource(source: 'file' | 'upload' | 'chosen'): void {
    this.dateSource = source
    this.metadata.created_on_upload = source === 'upload'
    this.metadata.created = null
  }
  /** The part being prepared, while that takes a moment. */
  preparing = 0
  preview: FolderImportPreview | null = null
  rows: Row[] = []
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
  private partFiles: FolderFile[][] = []
  private previews: FolderImportPreview[] = []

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
    if (!this.sources.length) this.activeModal.dismiss()
    this.loadChoices()
  }

  ngOnDestroy(): void {
    this.closed = true
    clearTimeout(this.timer)
    // Nothing was confirmed: give back the space on the server.
    if (this.step === 'reading' || this.step === 'preview') this.discard()
  }

  private discard(): void {
    this.upload?.cancel()
    for (const part of this.parts) {
      if (!FINISHED_IMPORT.includes(part.status)) {
        this.imports.cancel(part.id).subscribe({ error: () => {} })
      }
    }
    this.parts = []
  }

  // ── 1. Where to ────────────────────────────────────────────────────────────

  async confirmDestination(): Promise<void> {
    if (!this.destination) return
    this.error = ''
    await this.read()
  }

  // ── The classification all files get ───────────────────────────────────────

  private loadChoices(): void {
    const load = <T extends ObjectWithId>(
      type: PermissionType,
      service: { listAll: () => Observable<Results<T>> },
      done: (items: T[]) => void
    ) => {
      if (!this.permissions.currentUserCan(PermissionAction.View, type)) return
      // Without one of the lists the others can still be used.
      service
        .listAll()
        .subscribe({ next: ({ results }) => done(results), error: () => {} })
    }
    load(
      PermissionType.DocumentType,
      this.documentTypeService,
      (items) => (this.documentTypes = items)
    )
    load(
      PermissionType.Correspondent,
      this.correspondentService,
      (items) => (this.correspondents = items)
    )
    load(
      PermissionType.Document,
      this.classificationService,
      (items) => (this.classifications = items)
    )
  }

  get canTag(): boolean {
    return this.permissions.currentUserCan(
      PermissionAction.View,
      PermissionType.Tag
    )
  }

  /** The choice in words, for the preview. */
  get metadataText(): string {
    const { document_type, correspondent, classification, tags } = this.metadata
    const name = (items: { id?: number; name?: string }[], id: number) =>
      items.find((item) => item.id === id)?.name
    return [
      name(this.documentTypes, document_type),
      name(this.correspondents, correspondent),
      name(this.classifications, classification),
      tags?.length
        ? $localize`:@@folder.import.tagCount:Tags: ${tags.length}`
        : null,
    ]
      .filter(Boolean)
      .join(' · ')
  }

  get loose(): boolean {
    return this.source?.kind === 'folder' && !!this.source.loose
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
    this.current = this.preview = this.run = null
    this.parts = []
    this.partFiles = []
    this.page = 1
    this.issue = 'any'
    try {
      if (source.kind === 'zip') {
        this.upload = this.uploads.uploadArchive(source.file)
        const session = await this.upload.session
        this.upload = null
        this.current = await firstValueFrom(
          this.imports.createFromUpload(session, this.importDestination, {
            metadata: this.metadata,
          })
        )
        while (this.current.status === 'analyzing') {
          await this.wait()
          if (this.closed) return
          this.current = await firstValueFrom(this.imports.get(this.current.id))
        }
      } else {
        await this.createParts(source)
      }
      if (source.kind === 'zip') this.parts = [this.current]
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
      // Parts prepared before this one are of no use without it.
      this.discard()
      if (this.closed) return
      this.error =
        error instanceof Error ? error.message : folderErrorMessage(error)
      this.upload = null
      this.step = 'destination'
    }
  }

  /** Registers the files of a folder, in parts if there are many. */
  private async createParts(
    source: Extract<ImportSource, { kind: 'folder' }>
  ): Promise<void> {
    const { own, left, leftCount } = withoutProgramFiles(source.files)
    this.leftOut = left
    this.leftOutCount = leftCount
    const files = this.includePrograms ? source.files : own
    if (!files.length) {
      throw new Error(
        $localize`:@@folder.import.onlyPrograms:This folder holds only files of programs and the system.`
      )
    }
    let size = FILES_PER_PART
    for (;;) {
      try {
        this.partFiles = splitIntoParts(files, size)
        for (const [i, part] of this.partFiles.entries()) {
          this.preparing = i + 1
          this.parts.push(
            await firstValueFrom(
              this.imports.createFromFolder(
                source.name,
                part.map(({ file, path }) => ({
                  path: path ? `${path}/${file.name}` : file.name,
                  size: file.size,
                })),
                this.importDestination,
                {
                  include_junk: this.includePrograms,
                  metadata: this.metadata,
                  // Not into a folder named after the group.
                  ...(source.loose ? { keep_root: false } : {}),
                }
              )
            )
          )
          if (this.closed) return
        }
        break
      } catch (error) {
        // A server set to less: smaller parts.
        const max = Number(error?.error?.max)
        if (
          error?.error?.code !== 'import_too_many_files' ||
          !(max > 0 && max < size)
        )
          throw error
        this.discard()
        size = max
      }
    }
    this.current = combineImports(this.parts)
  }

  /** Files of programs are not sent at all, so this starts over. */
  async setIncludePrograms(value: boolean): Promise<void> {
    this.includePrograms = value
    this.discard()
    await this.read()
  }

  private wait(): Promise<void> {
    return new Promise((resolve) => {
      this.timer = setTimeout(resolve, POLL_MS)
    })
  }

  // ── 3. What will happen ────────────────────────────────────────────────────

  private async loadPreview(): Promise<void> {
    const previews: FolderImportPreview[] = []
    for (const [i, part] of this.parts.entries()) {
      this.preparing = i + 1
      previews.push(await firstValueFrom(this.imports.preview(part.id)))
      if (this.closed) return
    }
    this.previews = previews
    this.preview = combinePreviews(previews)
    if (this.issue !== 'any' && !this.preview.summary.issues[this.issue]) {
      this.issue = 'any'
    }
    await this.loadRows()
  }

  async loadRows(): Promise<void> {
    // Every part fills whole pages of the list: that is simple, and nobody
    // minds a shorter page between two of them.
    const pages: number[] = []
    for (const [i, part] of this.parts.entries()) {
      if (this.parts.length === 1) break
      pages[i] = this.affected(i)
        ? Math.ceil(
            (
              await firstValueFrom(
                this.imports.files(part.id, this.issue, 1, 1)
              )
            ).count / this.pageSize
          )
        : 0
    }
    let part = 0
    let page = this.page
    while (part < this.parts.length - 1 && page > pages[part]) {
      page -= pages[part]
      part++
    }
    const { count, results } = await firstValueFrom(
      this.imports.files(this.parts[part].id, this.issue, page, this.pageSize)
    )
    this.rows = results.map((row) => ({ ...row, part }))
    this.rowCount = pages.length
      ? pages.reduce((sum, each) => sum + each, 0) * this.pageSize
      : count
    if (!results.length && this.page > 1) {
      this.page = 1
      await this.loadRows()
    }
  }

  /** Whether a part has files for the list, as far as its preview tells. */
  private affected(part: number): boolean {
    const { issues, skipped } = this.previews[part].summary
    return this.issue === 'any'
      ? skipped > 0 || Object.keys(issues).length > 0
      : !!issues[this.issue]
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
    return this.change(async () => {
      for (const part of this.parts) {
        await firstValueFrom(this.imports.update(part.id, { [key]: value }))
      }
    })
  }

  async showIssue(code: string): Promise<void> {
    this.issue = code
    this.page = 1
    await this.change(() => Promise.resolve())
  }

  resolve(
    row: Row,
    resolution: ConflictPolicy | ''
  ): Promise<void> {
    return this.change(() =>
      firstValueFrom(
        this.imports.resolve(this.parts[row.part].id, [row.id], { resolution })
      )
    )
  }

  mappedText(row: FolderImportFile): string {
    return (row.mapped_to ?? []).join(' > ')
  }

  /** Puts a file into another folder below the destination. */
  async map(row: Row, path: string): Promise<void> {
    const names = splitFolderPath(path)
    const wrong = names.map(folderNameError).find(Boolean)
    if (wrong) {
      this.error = FOLDER_MESSAGES[wrong]
      return
    }
    if (names.join('/') === (row.mapped_to ?? []).join('/')) return
    await this.change(() =>
      firstValueFrom(
        this.imports.resolve(this.parts[row.part].id, [row.id], {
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
    this.busy = true
    this.error = ''
    try {
      this.run = await this.runner.start(this.parts, this.partFiles)
      this.parts = this.run.parts
    } catch (error) {
      this.error = folderErrorMessage(error)
      this.busy = false
      return
    }
    this.busy = false
    this.step = 'running'
    this.combine()
    if (this.current.destination !== null) {
      this.places.visited(this.current.destination)
    }
    await this.follow()
  }

  private combine(): void {
    this.current = combineImports(
      this.parts,
      this.previews.map(({ summary }) => summary)
    )
  }

  private async follow(): Promise<void> {
    for (;;) {
      await this.refreshParts()
      if (this.run.error && !this.error) {
        this.error = folderErrorMessage(this.run.error)
      }
      const open = this.parts.some(
        (part) =>
          !FINISHED_IMPORT.includes(part.status) &&
          // After an error the remaining parts are not begun any more.
          !(this.run.over && part.status === 'ready')
      )
      if (!open) break
      await this.wait()
      if (this.closed) return
    }
    this.step = 'finished'
    this.folderService.noteChange()
  }

  /** Asks about the parts that are at work. */
  private async refreshParts(): Promise<void> {
    for (const [i, part] of this.parts.entries()) {
      if (part.status === 'ready' || (part.items && this.isOver(part))) continue
      try {
        const now = await firstValueFrom(this.imports.get(part.id))
        // It may have been confirmed or cancelled while this was on its way.
        if (this.parts[i].id === now.id) this.parts[i] = now
      } catch {
        // The connection may come back; the import goes on without us.
      }
      if (this.closed) return
    }
    this.combine()
  }

  private isOver(part: FolderImport): boolean {
    return FINISHED_IMPORT.includes(part.status)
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
      await this.runner.stop(this.run)
      this.combine()
    } catch (error) {
      this.error = folderErrorMessage(error)
    }
  }

  async rollback(): Promise<void> {
    this.busy = true
    this.error = ''
    try {
      // The last one first: folders made by an earlier part are removed only
      // when what later ones have put into them is gone.
      for (let i = this.parts.length - 1; i >= 0; i--) {
        const part = this.parts[i]
        if (!part.items?.['done']) continue
        await firstValueFrom(this.imports.rollback(part.id))
        this.parts[i] = await firstValueFrom(this.imports.get(part.id))
      }
      this.combine()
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

  /** Of every part that has been carried out. */
  get reports(): string[] {
    return this.parts
      .filter((part) => part.status !== 'ready')
      .map((part) => this.imports.reportUrl(part.id))
  }

  get hasNext(): boolean {
    return this.index + 1 < this.sources.length
  }

  async next(): Promise<void> {
    this.index++
    this.includePrograms = false
    this.leftOut = []
    this.leftOutCount = 0
    await this.read()
  }
}
