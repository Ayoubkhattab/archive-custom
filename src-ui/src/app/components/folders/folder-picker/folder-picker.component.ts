import {
  Component,
  EventEmitter,
  inject,
  Input,
  OnDestroy,
  OnInit,
  Output,
  ViewChild,
} from '@angular/core'
import { FormsModule } from '@angular/forms'
import { NgxBootstrapIconsModule } from 'ngx-bootstrap-icons'
import { firstValueFrom, of, Subject } from 'rxjs'
import {
  catchError,
  debounceTime,
  distinctUntilChanged,
  switchMap,
  takeUntil,
} from 'rxjs/operators'
import {
  FolderDestination,
  FolderHit,
  FolderStep,
  PathSegment,
} from 'src/app/data/folder-tree'
import { FolderPlacesService } from 'src/app/services/folder-places.service'
import { FolderService } from 'src/app/services/rest/folder.service'
import {
  FOLDER_MESSAGES,
  folderErrorMessage,
} from 'src/app/utils/folder-messages'
import {
  folderNameError,
  folderPathText,
  normalizeFolderName,
  splitFolderPath,
} from 'src/app/utils/folder-names'
import { FolderTreeComponent } from '../folder-tree/folder-tree.component'

/**
 * Choosing a folder: in the tree, by searching, from the recent and pinned
 * ones, or by typing a path such as "Documents > Contracts > 2024". Folders of a
 * typed path that do not exist are shown as new and are created only when the
 * user says so.
 */
@Component({
  selector: 'pngx-folder-picker',
  templateUrl: './folder-picker.component.html',
  styleUrls: ['./folder-picker.component.scss'],
  imports: [FormsModule, FolderTreeComponent, NgxBootstrapIconsModule],
})
export class FolderPickerComponent implements OnInit, OnDestroy {
  private folderService = inject(FolderService)
  private places = inject(FolderPlacesService)

  /** Folders that cannot be chosen, with everything below them. */
  @Input() disabled: number[] = []
  /** Where to begin; undefined if nothing is chosen yet. */
  @Input() initial: number | null | undefined
  @Input() canCreate = true
  /** Whether a typed path may name folders that are still to be created. */
  @Input() allowNew = false

  /** Null while no valid folder is chosen. */
  @Output() destination = new EventEmitter<FolderDestination | null>()

  @ViewChild(FolderTreeComponent) tree?: FolderTreeComponent

  selected: number | null | undefined
  path: FolderStep[] = []

  query = ''
  hits: FolderHit[] | null = null
  searching = false
  shortcuts: { id: number; path: FolderStep[]; pinned: boolean }[] = []

  typing = false
  typedPath = ''
  /** Names of the typed path that do not exist. */
  missing: PathSegment[] = []
  /** The user agreed to create them. */
  createMissing = false

  creating = false
  newName = ''
  busy = false
  error = ''

  private queries = new Subject<string>()
  private unsubscribe = new Subject<void>()

  get chosen(): boolean {
    return this.selected !== undefined
  }

  ngOnInit(): void {
    this.queries
      .pipe(
        debounceTime(250),
        distinctUntilChanged(),
        switchMap((query) => {
          if (!query) return of(null)
          this.searching = true
          return this.folderService
            .search(query)
            .pipe(catchError(() => of({ results: [] as FolderHit[] })))
        }),
        takeUntil(this.unsubscribe)
      )
      .subscribe((found) => {
        this.searching = false
        this.hits = found?.results ?? null
      })

    const pinned = this.places.pinned
    const recent = this.places.recent.filter((id) => !pinned.includes(id))
    this.places.resolve([...pinned, ...recent], (places) => {
      this.shortcuts = places
        .filter(({ path }) => !this.isDisabled(path))
        .map((place) => ({ ...place, pinned: pinned.includes(place.id) }))
    })
    if (this.initial !== undefined) void this.choose(this.initial)
  }

  ngOnDestroy(): void {
    this.unsubscribe.next()
    this.unsubscribe.complete()
  }

  onQuery(query: string): void {
    this.query = query.trim()
    this.hits = null
    this.queries.next(this.query)
  }

  pathText(path: FolderStep[]): string {
    return folderPathText(path.map((step) => step.name))
  }

  isDisabled(path: FolderStep[]): boolean {
    return path.some((step) => this.disabled.includes(step.id))
  }

  async choose(id: number | null, path?: FolderStep[]): Promise<void> {
    this.error = ''
    this.typing = false
    if (id === null) {
      this.take(null, [])
      return
    }
    if (!path) {
      try {
        path = (await firstValueFrom(this.folderService.paths([id])))[id]
      } catch (error) {
        this.error = folderErrorMessage(error)
        return
      }
    }
    if (!path?.length) {
      this.error = FOLDER_MESSAGES['folder_not_found']
    } else if (this.isDisabled(path)) {
      this.error = FOLDER_MESSAGES['into_itself']
    } else {
      this.take(id, path)
      void this.tree?.reveal(path)
    }
  }

  private take(
    id: number | null,
    path: FolderStep[],
    missing: PathSegment[] = []
  ): void {
    this.selected = id
    this.path = path
    this.missing = missing
    this.createMissing = false
    this.creating = false
    this.report()
  }

  private report(): void {
    if (this.missing.length && !this.createMissing) {
      this.destination.emit(null)
      return
    }
    const segments = this.missing.map((segment) => segment.name)
    this.destination.emit({
      id: this.selected,
      segments,
      path: [...this.path.map((step) => step.name), ...segments],
    })
  }

  // ── Typing a path ──────────────────────────────────────────────────────────

  startTyping(): void {
    this.typing = true
    this.creating = false
    this.error = ''
    this.typedPath = this.path.map((step) => `${step.name} > `).join('')
  }

  async followPath(): Promise<void> {
    const names = splitFolderPath(this.typedPath)
    if (!names.length) {
      await this.choose(null)
      return
    }
    const wrong = names.map(folderNameError).find(Boolean)
    if (wrong) {
      this.error = FOLDER_MESSAGES[wrong]
      return
    }
    this.busy = true
    this.error = ''
    try {
      const { segments } = await firstValueFrom(
        this.folderService.resolvePath(names.join(' > '))
      )
      const path = segments
        .filter((segment) => segment.id !== null)
        .map(({ id, name }) => ({ id, name }))
      const missing = segments.filter((segment) => segment.id === null)
      if (this.isDisabled(path)) {
        this.error = FOLDER_MESSAGES['into_itself']
        return
      }
      if (missing.length && !this.allowNew) {
        this.error = $localize`:@@folder.path.notFound:There is no folder “${missing[0].name}” there. Choose its parent and create it with “New folder here”.`
        return
      }
      this.typing = false
      this.take(path[path.length - 1]?.id ?? null, path, missing)
      if (path.length) void this.tree?.reveal(path)
    } catch (error) {
      this.error = folderErrorMessage(error)
    } finally {
      this.busy = false
    }
  }

  confirmMissing(): void {
    this.createMissing = true
    this.report()
  }

  // ── A new folder in the chosen one ─────────────────────────────────────────

  startCreating(): void {
    this.creating = true
    this.typing = false
    this.newName = ''
    this.error = ''
  }

  async create(): Promise<void> {
    const wrong = folderNameError(this.newName)
    if (wrong) {
      this.error = FOLDER_MESSAGES[wrong]
      return
    }
    this.busy = true
    this.error = ''
    try {
      const folder = await firstValueFrom(
        this.folderService.create(
          normalizeFolderName(this.newName),
          this.selected ?? null
        )
      )
      await this.choose(folder.id, [
        ...this.path,
        { id: folder.id, name: folder.name },
      ])
    } catch (error) {
      this.error = folderErrorMessage(error)
    } finally {
      this.busy = false
    }
  }
}
