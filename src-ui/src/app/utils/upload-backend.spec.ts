import {
  FetchBackend,
  HttpBackend,
  HttpClient,
  HttpContext,
  HttpXhrBackend,
  provideHttpClient,
  withFetch,
} from '@angular/common/http'
import { TestBed } from '@angular/core/testing'
import { EMPTY } from 'rxjs'
import { REPORT_UPLOAD, UploadBackend } from './upload-backend'

describe('UploadBackend', () => {
  it('uses XMLHttpRequest for uploads only', () => {
    const fetch = { handle: jest.fn(() => EMPTY) }
    const xhr = { handle: jest.fn(() => EMPTY) }
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(withFetch()),
        { provide: HttpBackend, useClass: UploadBackend },
        { provide: FetchBackend, useValue: fetch },
        { provide: HttpXhrBackend, useValue: xhr },
      ],
    })
    const http = TestBed.inject(HttpClient)

    http.post('chat', {}, { reportProgress: true }).subscribe()
    expect(fetch.handle).toHaveBeenCalledTimes(1)
    expect(xhr.handle).not.toHaveBeenCalled()

    const context = new HttpContext().set(REPORT_UPLOAD, true)
    http.put('chunk', new Blob(['x']), { context }).subscribe()
    expect(fetch.handle).toHaveBeenCalledTimes(1)
    expect(xhr.handle).toHaveBeenCalledTimes(1)
  })
})
