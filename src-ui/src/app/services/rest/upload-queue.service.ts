import { HttpClient } from '@angular/common/http'
import { inject, Injectable } from '@angular/core'
import { map, Observable } from 'rxjs'
import {
  QueueAction,
  QueueFilter,
  QueuePage,
  QueueSelection,
} from 'src/app/data/queued-file'
import { environment } from 'src/environments/environment'

/** The files on the server that wait, are processed or are finished. */
@Injectable({
  providedIn: 'root',
})
export class UploadQueueService {
  private http = inject(HttpClient)
  private url = `${environment.apiBaseUrl}upload_queue/`

  list(
    page: number,
    pageSize: number,
    filter: { state?: QueueFilter; search?: string; batch_id?: string } = {}
  ): Observable<QueuePage> {
    const params: Record<string, string | number> = {
      page,
      page_size: pageSize,
    }
    Object.entries(filter).forEach(([key, value]) => {
      if (value) params[key] = value
    })
    return this.http.get<QueuePage>(this.url, { params })
  }

  /** Emits how many files the action applied to. */
  run(action: QueueAction, selection: QueueSelection): Observable<number> {
    return this.http
      .post<{ count: number }>(`${this.url}${action}/`, selection)
      .pipe(map(({ count }) => count))
  }
}
