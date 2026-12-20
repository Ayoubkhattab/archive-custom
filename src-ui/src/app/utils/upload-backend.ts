import {
  FetchBackend,
  HttpBackend,
  HttpContextToken,
  HttpEvent,
  HttpRequest,
  HttpXhrBackend,
} from '@angular/common/http'
import { inject, Injectable } from '@angular/core'
import { Observable } from 'rxjs'

/** Set on requests that upload a file and report how much of it was sent. */
export const REPORT_UPLOAD = new HttpContextToken<boolean>(() => false)

/**
 * Sends file uploads with XMLHttpRequest and everything else with fetch.
 *
 * Browsers do not tell how much of a fetch request was sent: with it alone, an
 * upload's progress bar stays at 0 until the server has answered. Fetch is kept
 * for the rest, as the chat reads its answers while they are written.
 */
@Injectable()
export class UploadBackend implements HttpBackend {
  private fetch = inject(FetchBackend)
  private xhr = inject(HttpXhrBackend)

  handle(request: HttpRequest<any>): Observable<HttpEvent<any>> {
    return (
      request.context.get(REPORT_UPLOAD) ? this.xhr : this.fetch
    ).handle(request)
  }
}
