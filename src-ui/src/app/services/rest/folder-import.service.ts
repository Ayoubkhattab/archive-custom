import { HttpClient } from '@angular/common/http'
import { inject, Injectable } from '@angular/core'
import { Observable } from 'rxjs'
import {
  FolderImport,
  FolderImportFile,
  FolderImportOptions,
  FolderImportPreview,
} from 'src/app/data/folder-import'
import { ConflictPolicy } from 'src/app/data/folder-tree'
import { environment } from 'src/environments/environment'

export interface ImportDestination {
  destination: number | null
  segments: string[]
  create_segments: boolean
}

/** Importing archives and folders, see src/documents/folder_views.py. */
@Injectable({ providedIn: 'root' })
export class FolderImportService {
  private http = inject(HttpClient)
  private url = `${environment.apiBaseUrl}folder_imports/`

  createFromUpload(
    uploadSession: string,
    destination: ImportDestination,
    options: Partial<FolderImportOptions> = {}
  ): Observable<FolderImport> {
    return this.http.post<FolderImport>(this.url, {
      upload_session: uploadSession,
      ...destination,
      ...options,
    })
  }

  createFromFolder(
    name: string,
    entries: { path: string; size: number }[],
    destination: ImportDestination,
    options: Partial<FolderImportOptions> = {}
  ): Observable<FolderImport> {
    return this.http.post<FolderImport>(this.url, {
      name,
      entries,
      ...destination,
      ...options,
    })
  }

  get(id: number): Observable<FolderImport> {
    return this.http.get<FolderImport>(`${this.url}${id}/`)
  }

  active(): Observable<{ count: number; results: FolderImport[] }> {
    return this.http.get<{ count: number; results: FolderImport[] }>(this.url, {
      params: { active: true },
    })
  }

  update(
    id: number,
    changes: Partial<FolderImportOptions & ImportDestination>
  ): Observable<FolderImport> {
    return this.http.patch<FolderImport>(`${this.url}${id}/`, changes)
  }

  preview(id: number): Observable<FolderImportPreview> {
    return this.http.get<FolderImportPreview>(`${this.url}${id}/preview/`)
  }

  files(
    id: number,
    issue: string,
    page: number,
    pageSize: number
  ): Observable<{ count: number; results: FolderImportFile[] }> {
    return this.http.get<{ count: number; results: FolderImportFile[] }>(
      `${this.url}${id}/files/`,
      { params: { issue, page, page_size: pageSize } }
    )
  }

  resolve(
    id: number,
    items: number[],
    choice: { resolution?: ConflictPolicy | ''; mapped_to?: string[] | null }
  ): Observable<{ count: number }> {
    return this.http.post<{ count: number }>(`${this.url}${id}/resolve/`, {
      items,
      ...choice,
    })
  }

  commit(id: number): Observable<FolderImport> {
    return this.http.post<FolderImport>(`${this.url}${id}/commit/`, {})
  }

  cancel(id: number): Observable<FolderImport> {
    return this.http.post<FolderImport>(`${this.url}${id}/cancel/`, {})
  }

  rollback(
    id: number
  ): Observable<{ documents: number; folders: number; kept_folders: number }> {
    return this.http.post<{
      documents: number
      folders: number
      kept_folders: number
    }>(`${this.url}${id}/rollback/`, {})
  }

  reportUrl(id: number): string {
    return `${this.url}${id}/report/`
  }
}
