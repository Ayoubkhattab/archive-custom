import {
  Component,
  ElementRef,
  HostListener,
  inject,
  OnDestroy,
  OnInit,
  ViewChild,
} from '@angular/core'
import { FormsModule } from '@angular/forms'
import { ActivatedRoute, Router, RouterModule } from '@angular/router'
import {
  NgbDropdownModule,
  NgbPaginationModule,
} from '@ng-bootstrap/ng-bootstrap'
import { NgxBootstrapIconsModule } from 'ngx-bootstrap-icons'
import { firstValueFrom, Subject, Subscription } from 'rxjs'
import {
  debounceTime,
  distinctUntilChanged,
  switchMap,
  takeUntil,
  throttleTime,
} from 'rxjs/operators'
import { Document } from 'src/app/data/document'
import {
  FolderHit,
  FolderRow,
  FolderSelection,
  FolderStep,
} from 'src/app/data/folder-tree'
import { Results } from 'src/app/data/results'
import { CustomDatePipe } from 'src/app/pipes/custom-date.pipe'
import { DialogService } from 'src/app/services/dialog.service'
import { FolderActionsService } from 'src/app/services/folder-actions.service'
import { FolderDragService } from 'src/app/services/folder-drag.service'
import { FolderPlacesService } from 'src/app/services/folder-places.service'
import { FolderUploadService } from 'src/app/services/folder-upload.service'
import {
  PermissionAction,
  PermissionsService,
  PermissionType,
} from 'src/app/services/permissions.service'
import { DocumentService } from 'src/app/services/rest/document.service'
import { FolderService } from 'src/app/services/rest/folder.service'
import { ToastService } from 'src/app/services/toast.service'
import {
  foldersOf,
  formatBytes,
} from 'src/app/services/upload-documents.service'
import { WebsocketStatusService } from 'src/app/services/websocket-status.service'
import {
  FOLDER_MESSAGES,
  folderErrorMessage,
} from 'src/app/utils/folder-messages'
import {
  folderNameError,
  folderPathText,
  normalizeFolderName,
} from 'src/app/utils/folder-names'
import { EmptyStateComponent } from '../common/empty-state/empty-state.component'
import { PageHeaderComponent } from '../common/page-header/page-header.component'
import { UploadStatusComponent } from '../common/upload-status/upload-status.component'
import { FolderTreeComponent } from './folder-tree/folder-tree.component'

export const FOLDER_PAGE_SIZE = 50

export type SortField = 'title' | 'created' | 'size' | 'mime_type'

/** A line of the list: "f12" is folder 12, "d7" is document 7. */
export type ItemKey = string

/**
 * Browsing documents by folder, as in a file manager: the tree on the side, the
 * open folder's subfolders and documents in the middle. Every folder has its own
 * address (/folders/12).
 */
@Component({
  selector: 'pngx-folders',
  templateUrl: './folders.component.html',
  styleUrls: ['./folders.component.scss'],
  imports: [
    CustomDatePipe,
    EmptyStateComponent,
    FolderTreeComponent,
    FormsModule,
    NgbDropdownModule,
    NgbPaginationModule,
    NgxBootstrapIconsModule,
    PageHeaderComponent,
    RouterModule,
    UploadStatusComponent,
  ],
})
export class FoldersComponent implements OnInit, OnDestroy {
  private folderService = inject(FolderService)
  private documentService = inject(DocumentService)
  private websocketStatusService = inject(WebsocketStatusService)
  private dialogService = inject(DialogService)
  private toastService = inject(ToastService)
  private permissionsService = inject(PermissionsService)
  private uploads = inject(FolderUploadService)
  private actions = inject(FolderActionsService)
  private route = inject(ActivatedRoute)
  private router = inject(Router)
  readonly places = inject(FolderPlacesService)
  readonly drag = inject(FolderDragService)

  readonly pageSize = FOLDER_PAGE_SIZE
  readonly formatBytes = formatBytes
  readonly sortFields: { field: SortField; label: string }[] = [
    { field: 'title', label: $localize`:@@folder.sort.name:Name` },
    { field: 'created', label: $localize`:@@folder.sort.date:Date` },
    { field: 'size', label: $localize`:@@folder.sort.size:Size` },
    { field: 'mime_type', label: $localize`:@@folder.sort.type:Type` },
  ]
  readonly fileTypes: { value: string; label: string }[] = [
    { value: '', label: $localize`:@@folder.type.all:All types` },
    { value: 'pdf', label: 'PDF' },
    { value: 'image', label: $localize`:@@folder.type.images:Pictures` },
    { value: 'office', label: $localize`:@@folder.type.office:Office files` },
    { value: 'email', label: $localize`:@@folder.type.email:E-mails` },
    { value: 'text', label: $localize`:@@folder.type.text:Text files` },
    { value: 'other', label: $localize`:@@folder.type.other:Others` },
  ]

  currentId: number | null = null
  /** The open folder with its path; undefined at the top level. */
  current?: FolderRow
  missing = false

  folders: FolderRow[] = []
  foldersHaveMore = false
  private foldersPage = 1
  loadingFolders = true

  documents: Document[] = []
  documentCount = 0
  page = 1
  loadingDocuments = false

  sort: SortField = 'title'
  descending = false
  fileType = ''
  includeSubfolders = false

  query = ''
  /** Search only the open folder and what is below it. */
  searchHere = true
  foundFolders: FolderHit[] = []
  /** Where the listed documents are, if not all in the open folder. */
  documentPaths: Record<number, FolderStep[]> = {}

  pinned: { id: number; path: FolderStep[] }[] = []

  readonly selected = new Set<ItemKey>()
  private anchor?: ItemKey
  renaming?: ItemKey
  newName = ''
  deleting = false
  dragging = false

  @ViewChild(FolderTreeComponent) tree?: FolderTreeComponent
  @ViewChild('fileInput') private fileInput?: ElementRef<HTMLInputElement>

  private unsubscribe = new Subject<void>()
  private queries = new Subject<string>()
  private folderSubscription?: Subscription
  private documentSubscription?: Subscription

  get canUpload(): boolean {
    return this.permissionsService.currentUserCan(
      PermissionAction.Add,
      PermissionType.Document
    )
  }

  get canChangeDocuments(): boolean {
    return this.permissionsService.currentUserCan(
      PermissionAction.Change,
      PermissionType.Document
    )
  }

  get searching(): boolean {
    return !!this.query
  }

  /** Whether documents from different folders are listed. */
  get mixed(): boolean {
    return this.searching || this.includeSubfolders
  }

  get path(): FolderStep[] {
    return this.current?.path ?? []
  }

  get title(): string {
    return this.current?.name ?? $localize`:@@nav.folders:Folders`
  }

  // ── Opening ────────────────────────────────────────────────────────────────

  ngOnInit(): void {
    this.route.paramMap
      .pipe(takeUntil(this.unsubscribe))
      .subscribe((params) => {
        const id = params.get('id')
        this.currentId = id ? parseInt(id, 10) : null
        this.page = 1
        this.query = ''
        this.foundFolders = []
        this.clearSelection()
        this.reload()
      })

    this.queries
      .pipe(
        debounceTime(300),
        distinctUntilChanged(),
        takeUntil(this.unsubscribe)
      )
      .subscribe(() => this.search())

    // After any change made here or in a dialog.
    this.folderService.changed$
      .pipe(debounceTime(50), takeUntil(this.unsubscribe))
      .subscribe(() => this.reload(true))
    this.actions.done$
      .pipe(debounceTime(50), takeUntil(this.unsubscribe))
      .subscribe(() => this.reload(true))

    // Files appear as they are processed, without reloading the page.
    this.websocketStatusService
      .onDocumentConsumptionFinished()
      .pipe(
        throttleTime(3000, undefined, { leading: true, trailing: true }),
        takeUntil(this.unsubscribe)
      )
      .subscribe(() => {
        this.reload(true)
        void this.tree?.reload()
      })

    this.loadPinned()
  }

  ngOnDestroy(): void {
    this.unsubscribe.next()
    this.unsubscribe.complete()
    this.folderSubscription?.unsubscribe()
    this.documentSubscription?.unsubscribe()
    this.drag.end()
  }

  open(id: number | null): void {
    this.router.navigate(id === null ? ['/folders'] : ['/folders', id])
  }

  /** @param quiet keep showing what is there until the new is. */
  reload(quiet = false): void {
    this.loadCurrent()
    this.loadFolders(quiet)
    this.loadDocuments(quiet)
  }

  private loadCurrent(): void {
    this.missing = false
    const id = this.currentId
    if (id === null) {
      this.current = undefined
      return
    }
    if (this.current?.id !== id) this.current = undefined
    this.folderService.get(id).subscribe({
      next: (folder) => {
        if (this.currentId !== id) return
        this.current = folder
        this.places.visited(id)
        void this.tree?.reveal(folder.path)
      },
      error: (error) => {
        if (this.currentId !== id) return
        this.current = undefined
        this.missing = error?.status === 404
        if (!this.missing) {
          this.toastService.showError(folderErrorMessage(error), error)
        }
      },
    })
  }

  private loadFolders(quiet = false): void {
    this.folderSubscription?.unsubscribe()
    if (!quiet) {
      this.folders = []
      this.loadingFolders = true
    }
    this.folderSubscription = this.folderService
      .children(this.currentId)
      .subscribe({
        next: (page) => {
          this.folders = page.results
          this.foldersHaveMore = page.has_more
          this.foldersPage = 1
          this.loadingFolders = false
          this.sortFolders()
        },
        error: (error) => {
          this.loadingFolders = false
          // A folder that is gone is reported once, by loadCurrent.
          if (error?.status !== 404) {
            this.toastService.showError(folderErrorMessage(error), error)
          }
        },
      })
  }

  async loadMoreFolders(): Promise<void> {
    try {
      const page = await firstValueFrom(
        this.folderService.children(this.currentId, this.foldersPage + 1)
      )
      this.foldersPage++
      this.folders = [...this.folders, ...page.results]
      this.foldersHaveMore = page.has_more
      this.sortFolders()
    } catch (error) {
      this.toastService.showError(folderErrorMessage(error), error)
    }
  }

  private sortFolders(): void {
    // Sorted here only once all are known; until then the server's order.
    if (this.foldersHaveMore) return
    const collator = new Intl.Collator(['ar', 'en'], { numeric: true })
    const compare: Record<SortField, (a: FolderRow, b: FolderRow) => number> = {
      title: (a, b) => collator.compare(a.name, b.name),
      created: (a, b) => a.created.localeCompare(b.created),
      size: (a, b) => a.size - b.size,
      mime_type: (a, b) => collator.compare(a.name, b.name),
    }
    this.folders = [...this.folders].sort(
      (a, b) => compare[this.sort](a, b) * (this.descending ? -1 : 1)
    )
  }

  loadDocuments(quiet = false): void {
    this.documentSubscription?.unsubscribe()
    if (this.currentId === null && !this.searching) {
      this.documents = []
      this.documentCount = 0
      this.loadingDocuments = false
      return
    }
    this.loadingDocuments = !quiet
    const here = this.currentId !== null && (!this.searching || this.searchHere)
    this.documentSubscription = this.documentService
      .listFiltered(this.page, this.pageSize, this.sort, this.descending, [], {
        ...(here
          ? {
              [this.mixed ? 'folder__id__tree' : 'folder__id']: this.currentId,
            }
          : {}),
        ...(this.searching ? { title__icontains: this.query } : {}),
        ...(this.fileType ? { file_type: this.fileType } : {}),
        truncate_content: true,
      })
      .pipe(
        switchMap(async (result) => {
          await this.loadDocumentPaths(result)
          return result
        })
      )
      .subscribe({
        next: (result) => {
          this.documents = result.results
          this.documentCount = result.count
          this.loadingDocuments = false
        },
        error: (error) => {
          this.loadingDocuments = false
          if (this.page > 1 && error?.status === 404) {
            // The last page is gone, its documents were moved or deleted.
            this.page = 1
            this.loadDocuments(quiet)
            return
          }
          this.toastService.showError(
            $localize`:@@folder.documents.failed:The documents could not be loaded.`,
            error
          )
        },
      })
  }

  private async loadDocumentPaths(result: Results<Document>): Promise<void> {
    if (!this.mixed) return
    const ids = [
      ...new Set(
        result.results.map((d) => d.folder).filter((id) => id != null)
      ),
    ]
    if (!ids.length) return
    try {
      this.documentPaths = await firstValueFrom(this.folderService.paths(ids))
    } catch {
      // Only a help for finding one's way.
    }
  }

  private loadPinned(): void {
    this.places.resolve(this.places.pinned, (pinned) => (this.pinned = pinned))
  }

  togglePinned(id: number): void {
    this.places.togglePinned(id)
    this.loadPinned()
  }

  // ── Looking ────────────────────────────────────────────────────────────────

  setSort(field: SortField): void {
    if (this.sort === field) this.descending = !this.descending
    else {
      this.sort = field
      // The newest and the largest first, names from the beginning.
      this.descending = field === 'created' || field === 'size'
    }
    this.page = 1
    this.sortFolders()
    this.loadDocuments(true)
  }

  setFileType(value: string): void {
    this.fileType = value
    this.page = 1
    this.clearSelection()
    this.loadDocuments()
  }

  setIncludeSubfolders(value: boolean): void {
    this.includeSubfolders = value
    this.page = 1
    this.clearSelection()
    this.loadDocuments()
  }

  onPageChange(page: number): void {
    this.page = page
    this.clearSelection()
    this.loadDocuments()
  }

  onQuery(query: string): void {
    this.query = query.trim()
    this.queries.next(this.query)
  }

  setSearchHere(value: boolean): void {
    this.searchHere = value
    this.search()
  }

  private search(): void {
    this.page = 1
    this.clearSelection()
    this.loadDocuments()
    this.foundFolders = []
    if (!this.searching) return
    const query = this.query
    this.folderService
      .search(query, this.searchHere ? this.currentId : null)
      .subscribe({
        next: ({ results }) => {
          if (this.query === query) this.foundFolders = results
        },
        error: () => {},
      })
  }

  /** Where a listed document is, when they are from different folders. */
  documentPath(document: Document): string {
    if (!this.mixed) return ''
    const path = this.documentPaths[document.folder]
    return path
      ? folderPathText(path.map((step) => step.name))
      : $localize`:@@folder.none:Not in a folder`
  }

  hitPath(hit: FolderHit): string {
    return folderPathText(hit.path.map((step) => step.name))
  }

  thumbUrl(document: Document): string {
    return this.documentService.getThumbUrl(document.id)
  }

  downloadUrl(document: Document): string {
    return this.documentService.getDownloadUrl(document.id, true)
  }

  fileExtension(document: Document): string {
    const name = document.original_file_name ?? ''
    const dot = name.lastIndexOf('.')
    return dot > 0 ? name.slice(dot + 1).toUpperCase() : ''
  }

  /** The document list, filtered to this folder and its subfolders. */
  showInDocumentList(): void {
    if (this.currentId === null) return
    this.router.navigate(['/documents'], {
      queryParams: { folder__id__tree: this.currentId },
    })
  }

  // ── Selecting ──────────────────────────────────────────────────────────────

  /** Everything listed, in the order it is shown. */
  get keys(): ItemKey[] {
    return [
      ...(this.searching
        ? this.foundFolders.map((folder) => `f${folder.id}`)
        : this.folders.map((folder) => `f${folder.id}`)),
      ...this.documents.map((document) => `d${document.id}`),
    ]
  }

  get selection(): FolderSelection {
    const ids = (kind: string) =>
      [...this.selected]
        .filter((key) => key[0] === kind)
        .map((key) => +key.slice(1))
    return { folders: ids('f'), documents: ids('d') }
  }

  get allSelected(): boolean {
    const keys = this.keys
    return keys.length > 0 && keys.every((key) => this.selected.has(key))
  }

  clearSelection(): void {
    this.selected.clear()
    this.anchor = undefined
  }

  toggleAll(): void {
    if (this.allSelected) this.clearSelection()
    else this.keys.forEach((key) => this.selected.add(key))
  }

  /** A checkbox: adds or removes one, with shift all up to the last one. */
  toggle(key: ItemKey, event?: MouseEvent): void {
    if (event?.shiftKey && this.anchor) this.selectRange(key)
    else {
      if (this.selected.has(key)) this.selected.delete(key)
      else this.selected.add(key)
      this.anchor = key
    }
  }

  /** A click on the line itself, as in a file manager. */
  onRowClick(event: MouseEvent, key: ItemKey): void {
    const target = event.target as HTMLElement
    if (target.closest('a, button, input, label')) return
    if (event.shiftKey || event.ctrlKey || event.metaKey) {
      this.toggle(key, event)
      return
    }
    const only = this.selected.size === 1 && this.selected.has(key)
    this.clearSelection()
    if (!only) {
      this.selected.add(key)
      this.anchor = key
    }
  }

  private selectRange(key: ItemKey): void {
    const keys = this.keys
    const [from, to] = [keys.indexOf(this.anchor), keys.indexOf(key)].sort(
      (a, b) => a - b
    )
    if (from < 0) return
    keys.slice(from, to + 1).forEach((each) => this.selected.add(each))
  }

  @HostListener('document:keydown', ['$event'])
  onKeydown(event: KeyboardEvent): void {
    const target = event.target as HTMLElement
    // Not while typing, nor behind an open dialog. A checkbox is no place to
    // type in: it has the focus after something was selected with it.
    if (
      target?.closest?.(
        'input:not([type="checkbox"]), textarea, select, [role="tree"], .modal'
      ) ||
      document.querySelector('.modal.show')
    )
      return
    if ((event.ctrlKey || event.metaKey) && event.code === 'KeyA') {
      this.keys.forEach((key) => this.selected.add(key))
    } else if (event.key === 'Escape' && this.selected.size) {
      this.clearSelection()
    } else if (event.key === 'F2' && this.selected.size === 1) {
      this.startRename([...this.selected][0])
    } else if (event.key === 'Delete' && this.selected.size) {
      void this.deleteSelected()
    } else {
      return
    }
    event.preventDefault()
  }

  // ── Dragging ───────────────────────────────────────────────────────────────

  onDragStart(event: DragEvent, key: ItemKey): void {
    if (!this.selected.has(key)) {
      this.clearSelection()
      this.selected.add(key)
    }
    this.dragging = true
    this.drag.start(
      event,
      this.selection,
      this.mixed ? undefined : this.currentId
    )
  }

  onDragEnd(): void {
    this.dragging = false
    this.drag.end()
  }

  private idsDownTo(id: number | null): number[] {
    if (id === null) return []
    const path = this.path.map((step) => step.id)
    const at = path.indexOf(id)
    return at >= 0 ? path.slice(0, at + 1) : [...path, id]
  }

  onDragOver(event: DragEvent, id: number | null): void {
    this.drag.over(event, id, this.idsDownTo(id))
  }

  onDrop(event: DragEvent, id: number | null): void {
    if (this.drag.accept(event, id, this.idsDownTo(id))) void this.dropOn(id)
  }

  async dropOn(id: number | null): Promise<void> {
    const selection = this.drag.selection
    this.onDragEnd()
    if (selection && (await this.actions.move(selection, id))) {
      this.clearSelection()
    }
  }

  // ── Changing ───────────────────────────────────────────────────────────────

  private nameOf(key: ItemKey): string {
    const id = +key.slice(1)
    if (key[0] === 'd') {
      return this.documents.find((each) => each.id === id)?.title ?? ''
    }
    return (
      this.folders.find((each) => each.id === id)?.name ??
      this.foundFolders.find((each) => each.id === id)?.name ??
      (this.current?.id === id ? this.current.name : '')
    )
  }

  private info(keys: ItemKey[]) {
    // The open folder itself is in the folder above it.
    const itself = keys.length === 1 && keys[0] === `f${this.currentId}`
    const names = this.path.map((step) => step.name)
    return {
      names: keys.map((key) => this.nameOf(key)),
      ...(this.mixed && !itself
        ? {}
        : itself
          ? { source: names.slice(0, -1), sourceId: this.current.parent }
          : { source: names, sourceId: this.currentId }),
    }
  }

  private selectionOf(keys: ItemKey[]): FolderSelection {
    return {
      folders: keys.filter((k) => k[0] === 'f').map((k) => +k.slice(1)),
      documents: keys.filter((k) => k[0] === 'd').map((k) => +k.slice(1)),
    }
  }

  async move(...keys: ItemKey[]): Promise<void> {
    if (!keys.length) keys = [...this.selected]
    if (await this.actions.moveTo(this.selectionOf(keys), this.info(keys))) {
      this.clearSelection()
    }
  }

  async copy(...keys: ItemKey[]): Promise<void> {
    if (!keys.length) keys = [...this.selected]
    await this.actions.copyTo(this.selectionOf(keys), this.info(keys))
  }

  async createFolder(): Promise<void> {
    const name = await this.dialogService.prompt({
      title: $localize`:@@folder.create.title:New folder`,
      message: this.current
        ? $localize`:@@folder.create.inside:In “${this.current.name}”`
        : $localize`:@@folder.create.top:At the top level`,
      inputLabel: $localize`:@@folder.newName:Name of the new folder`,
      required: true,
      maxLength: 255,
      icon: 'folder-plus',
      confirmLabel: $localize`:@@folder.create:Create`,
      cancelLabel: $localize`:@@folder.cancel:Cancel`,
    })
    if (name === null) return
    const wrong = folderNameError(name)
    if (wrong) {
      this.toastService.showError(FOLDER_MESSAGES[wrong])
      return
    }
    this.folderService
      .create(normalizeFolderName(name), this.currentId)
      .subscribe({
        error: (error) =>
          this.toastService.showError(folderErrorMessage(error), error),
      })
  }

  /** Turns the name into a field, in its place. */
  startRename(key: ItemKey): void {
    this.renaming = key
    this.newName = this.nameOf(key)
    setTimeout(() => {
      const field = document.getElementById('rename-field') as HTMLInputElement
      field?.focus()
      field?.select()
    })
  }

  cancelRename(): void {
    this.renaming = undefined
  }

  async saveRename(): Promise<void> {
    const key = this.renaming
    if (!key) return
    const id = +key.slice(1)
    const name = normalizeFolderName(this.newName)
    if (!name || name === this.nameOf(key)) {
      this.cancelRename()
      return
    }
    if (key[0] === 'f') {
      const wrong = folderNameError(name)
      if (wrong) {
        this.toastService.showError(FOLDER_MESSAGES[wrong])
        return
      }
    }
    // Before the answer: leaving the field must not save it a second time.
    this.renaming = undefined
    try {
      if (key[0] === 'f') {
        await firstValueFrom(this.folderService.update(id, { name }))
      } else {
        await firstValueFrom(
          this.documentService.patch({ id, title: name } as Document)
        )
        this.loadDocuments(true)
      }
    } catch (error) {
      this.toastService.showError(folderErrorMessage(error), error)
    }
  }

  async deleteSelected(): Promise<void> {
    await this.delete([...this.selected])
  }

  /** Moves folders and documents to the trash, after saying what is in them. */
  async delete(keys: ItemKey[]): Promise<void> {
    const { folders, documents } = this.selectionOf(keys)
    let rows: FolderRow[]
    try {
      // What is confirmed must be what is deleted: files may have been added
      // since the page was loaded.
      rows = await Promise.all(
        folders.map((id) => firstValueFrom(this.folderService.get(id)))
      )
    } catch (error) {
      this.toastService.showError(folderErrorMessage(error), error)
      return
    }
    const subfolders = rows.reduce((sum, row) => sum + row.total_folders, 0)
    const inside = rows.reduce((sum, row) => sum + row.total_documents, 0)
    const contents = [
      $localize`:@@folder.delete.documents:Documents: ${inside + documents.length}`,
      $localize`:@@folder.delete.subfolders:Subfolders: ${subfolders}`,
    ].join(' · ')
    const confirmed = await this.dialogService.confirm({
      title:
        keys.length === 1
          ? $localize`:@@folder.delete.one:Delete “${this.nameOf(keys[0])}”?`
          : $localize`:@@folder.delete.many:Delete ${keys.length} items?`,
      message: $localize`:@@folder.delete.message:${contents}. Everything goes to the trash and can be restored from there.`,
      tone: 'danger',
      icon: 'trash',
      confirmLabel: $localize`:@@folder.delete.confirm:Move to the trash`,
      cancelLabel: $localize`:@@folder.cancel:Cancel`,
    })
    if (!confirmed) return

    this.deleting = true
    const leaving = rows.find((row) =>
      this.path.some((step) => step.id === row.id)
    )
    try {
      for (const row of rows) {
        await firstValueFrom(this.folderService.delete(row.id))
      }
      if (documents.length) {
        await firstValueFrom(
          this.documentService.bulkEdit(documents, 'delete', {})
        )
      }
      this.toastService.show({
        content: $localize`:@@folder.deleted:Moved to the trash.`,
        delay: 10000,
        actionName: $localize`:@@folder.openTrash:Open the trash`,
        action: () => this.router.navigate(['/trash']),
      })
      this.clearSelection()
    } catch (error) {
      const refused = Number(error?.error?.undeletable_documents)
      this.toastService.showError(
        refused
          ? $localize`:@@folder.delete.refused:Nothing was deleted from this folder: you may not delete ${refused} of the documents in it.`
          : folderErrorMessage(error),
        error
      )
    }
    this.deleting = false
    if (leaving) this.open(leaving.parent)
    else this.reload(true)
  }

  // ── Uploading ──────────────────────────────────────────────────────────────

  /** What the dialog proposes; nothing at the top level, so one has to choose. */
  private get uploadFolder(): number | undefined {
    return this.currentId ?? undefined
  }

  chooseFiles(): void {
    this.fileInput?.nativeElement.click()
  }

  onFilesChosen(event: Event): void {
    const input = event.target as HTMLInputElement
    const files = Array.from(input.files ?? [])
    // Choosing the same file again resumes an interrupted upload; the browser
    // reports no change unless the input was cleared.
    input.value = ''
    if (files.length) void this.uploads.open(files, [], this.uploadFolder)
  }

  onFolderChosen(event: Event): void {
    const input = event.target as HTMLInputElement
    const files = Array.from(input.files ?? [])
    input.value = ''
    const folders = [...foldersOf(files)].map(([name, inside]) => ({
      kind: 'folder' as const,
      name,
      files: inside,
    }))
    if (folders.length) void this.uploads.open([], folders, this.uploadFolder)
  }
}
