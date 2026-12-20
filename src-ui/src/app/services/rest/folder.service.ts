import { HttpClient } from '@angular/common/http'
import { inject, Injectable } from '@angular/core'
import { BehaviorSubject, Observable, Subject, tap } from 'rxjs'
import { Folder } from 'src/app/data/folder'
import {
  ConflictPolicy,
  FolderHit,
  FolderOperation,
  FolderPage,
  FolderRow,
  FolderSelection,
  FolderStep,
  MoveResult,
  PathSegment,
  TrashedFolder,
} from 'src/app/data/folder-tree'
import { environment } from 'src/environments/environment'

/**
 * The folder tree. `children`, `search` and `paths` read only what is shown.
 * `list` returns every folder at once, for the selects that offer all of them;
 * the last list is kept so pages can share it.
 */
@Injectable({
  providedIn: 'root',
})
export class FolderService {
  private http = inject(HttpClient)
  private url = `${environment.apiBaseUrl}folders/`

  private folders = new BehaviorSubject<Folder[] | null>(null)
  private changes = new Subject<void>()

  /** The last loaded list, or null before the first load. */
  readonly folders$ = this.folders.asObservable()

  /** After anything in the tree was changed from this page. */
  readonly changed$ = this.changes.asObservable()

  list(): Observable<Folder[]> {
    return this.http
      .get<Folder[]>(this.url)
      .pipe(tap((folders) => this.folders.next(folders)))
  }

  /** One level of the tree; null for the top level. */
  children(
    parent: number | null,
    page = 1,
    pageSize = 200
  ): Observable<FolderPage> {
    return this.http.get<FolderPage>(`${this.url}children/`, {
      params: {
        ...(parent === null ? {} : { parent }),
        page,
        page_size: pageSize,
      },
    })
  }

  /** A folder with its numbers and the way to it. */
  get(id: number): Observable<FolderRow> {
    return this.http.get<FolderRow>(`${this.url}${id}/`)
  }

  search(
    query: string,
    under: number | null = null,
    limit = 50
  ): Observable<{ results: FolderHit[] }> {
    return this.http.get<{ results: FolderHit[] }>(`${this.url}search/`, {
      params: { query, limit, ...(under === null ? {} : { under }) },
    })
  }

  /** The way to each folder; those that no longer exist are missing. */
  paths(ids: number[]): Observable<Record<number, FolderStep[]>> {
    return this.http.get<Record<number, FolderStep[]>>(`${this.url}paths/`, {
      params: { ids: ids.join(',') },
    })
  }

  /** Which folders of "Documents > Contracts > 2024" exist. Creates nothing. */
  resolvePath(
    path: string,
    parent: number | null = null
  ): Observable<{ segments: PathSegment[]; missing: number }> {
    return this.http.post<{ segments: PathSegment[]; missing: number }>(
      `${this.url}resolve_path/`,
      { path, parent }
    )
  }

  create(name: string, parent: number | null): Observable<Folder> {
    return this.http
      .post<Folder>(this.url, { name, parent })
      .pipe(tap(() => this.noteChange()))
  }

  update(id: number, changes: Partial<Folder>): Observable<Folder> {
    return this.http
      .patch<Folder>(`${this.url}${id}/`, changes)
      .pipe(tap(() => this.noteChange()))
  }

  /** Moves it to the trash with everything in it. */
  delete(id: number): Observable<unknown> {
    return this.http
      .delete(`${this.url}${id}/`)
      .pipe(tap(() => this.noteChange()))
  }

  /** Without a policy, taken names are answered with 409 and the conflicts. */
  move(
    selection: FolderSelection,
    destination: number | null,
    onConflict?: ConflictPolicy
  ): Observable<MoveResult> {
    return this.http
      .post<MoveResult>(`${this.url}move/`, {
        ...selection,
        destination,
        ...(onConflict ? { on_conflict: onConflict } : {}),
      })
      .pipe(tap(() => this.noteChange()))
  }

  /** Copies in the background; follow it with `operation`. */
  copy(
    selection: FolderSelection,
    destination: number | null
  ): Observable<FolderOperation> {
    return this.http.post<FolderOperation>(`${this.url}copy/`, {
      ...selection,
      destination,
    })
  }

  operation(id: number): Observable<FolderOperation> {
    return this.http.get<FolderOperation>(`${this.url}operations/${id}/`)
  }

  operations(
    page = 1,
    kind?: string
  ): Observable<{ count: number; results: FolderOperation[] }> {
    return this.http.get<{ count: number; results: FolderOperation[] }>(
      `${this.url}operations/`,
      { params: { page, ...(kind ? { kind } : {}) } }
    )
  }

  undo(
    operation: number
  ): Observable<{ restored: number; failed: { code: string }[] }> {
    return this.http
      .post<{
        restored: number
        failed: { code: string }[]
      }>(`${this.url}operations/${operation}/undo/`, {})
      .pipe(tap(() => this.noteChange()))
  }

  trash(page = 1): Observable<{ count: number; results: TrashedFolder[] }> {
    return this.http.get<{ count: number; results: TrashedFolder[] }>(
      `${this.url}trash/`,
      { params: { page } }
    )
  }

  restore(folders: number[]): Observable<{
    results: { id: number; path: string; renamed: boolean }[]
    failed: { id: number; code: string }[]
  }> {
    return this.http
      .post<any>(`${this.url}trash/`, { action: 'restore', folders })
      .pipe(tap(() => this.noteChange()))
  }

  /** Deletes for good; without ids everything in the trash. */
  emptyTrash(
    folders?: number[]
  ): Observable<{ failed: { id: number; code: string }[] }> {
    return this.http.post<any>(`${this.url}trash/`, {
      action: 'empty',
      ...(folders ? { folders } : {}),
    })
  }

  /** Tells the open trees, and refreshes the shared list if anyone uses it. */
  noteChange(): void {
    this.changes.next()
    if (this.folders.value !== null) this.reload()
  }

  /** Refreshes the shared list in the background. */
  reload(): void {
    this.list().subscribe({ error: () => {} })
  }
}
