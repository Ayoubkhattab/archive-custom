import { provideHttpClient } from '@angular/common/http'
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing'
import { ComponentFixture, TestBed } from '@angular/core/testing'
import { provideRouter } from '@angular/router'
import { allIcons, NgxBootstrapIconsModule } from 'ngx-bootstrap-icons'
import { QueuedFile, QueueSummary } from 'src/app/data/queued-file'
import { DialogService } from 'src/app/services/dialog.service'
import { PermissionsService } from 'src/app/services/permissions.service'
import { ToastService } from 'src/app/services/toast.service'
import { UploadDocumentsService } from 'src/app/services/upload-documents.service'
import { WebsocketStatusService } from 'src/app/services/websocket-status.service'
import { environment } from 'src/environments/environment'
import { formatDuration, UploadsComponent } from './uploads.component'

const url = `${environment.apiBaseUrl}upload_queue/`
const summary: QueueSummary = {
  waiting: 120,
  processing: 1,
  done: 3,
  failed: 2,
  unread: 1,
  cancelled: 0,
  waiting_bytes: 10,
}
const file = (changes: Partial<QueuedFile>): QueuedFile => ({
  id: 1,
  task_id: 't1',
  filename: 'كتاب.pdf',
  state: 'waiting',
  can_retry: false,
  cancelling: false,
  ...changes,
})

describe('UploadsComponent', () => {
  let component: UploadsComponent
  let fixture: ComponentFixture<UploadsComponent>
  let http: HttpTestingController
  let status: WebsocketStatusService
  let uploads: UploadDocumentsService
  let dialog: { confirm: jest.Mock }
  let toast: { showInfo: jest.Mock; showError: jest.Mock }

  beforeEach(() => {
    dialog = { confirm: jest.fn().mockResolvedValue(true) }
    toast = { showInfo: jest.fn(), showError: jest.fn() }
    TestBed.configureTestingModule({
      imports: [NgxBootstrapIconsModule.pick(allIcons), UploadsComponent],
      providers: [
        provideRouter([]),
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: DialogService, useValue: dialog },
        { provide: ToastService, useValue: toast },
        {
          provide: PermissionsService,
          useValue: { currentUserCan: () => true },
        },
      ],
    })
    http = TestBed.inject(HttpTestingController)
    status = TestBed.inject(WebsocketStatusService)
    uploads = TestBed.inject(UploadDocumentsService)
    fixture = TestBed.createComponent(UploadsComponent)
    component = fixture.componentInstance
  })

  afterEach(() => fixture.destroy())

  function show(files: QueuedFile[], count = files.length) {
    http
      .match((r) => r.url === url && r.method === 'GET')
      .filter((r) => !r.cancelled)
      .forEach((r) => r.flush({ results: files, count, summary }))
    fixture.detectChanges()
  }

  const text = () => fixture.nativeElement.textContent as string

  it('shows the files with their counts and reasons', () => {
    fixture.detectChanges()
    show([
      file({ needs_ocr: true, file_size: 5 * 1024 * 1024 }),
      file({ task_id: 't2', state: 'failed', message: 'no service' }),
      file({ task_id: 't3', state: 'done', message: 'protected' }),
      file({ task_id: 't4', state: 'failed', related_document: '7' }),
    ])
    expect(component.tabCount(component.tabs[0])).toEqual(126)
    expect(text()).toContain('120')
    expect(text()).toContain('تعرّف ضوئي')
    expect(text()).toContain('5.0 MB')
    expect(text()).toContain('no service')
    expect(text()).toContain('محمي بكلمة مرور')
    expect(text()).toContain('الملف نفسه موجود في الأرشيف')
  })

  it('follows a file page by page', () => {
    fixture.detectChanges()
    show([file({ state: 'processing' })])
    expect(component.percent(component.files[0])).toBeNull()
    status.handleProgressUpdate({
      task_id: 't1',
      filename: 'كتاب.pdf',
      status: 'WORKING',
      current_progress: 40,
      max_progress: 100,
      document_id: null,
      detail: { stage: 'ocr', current: 12, total: 300 },
    })
    fixture.detectChanges()
    expect(text()).toContain('صفحة 12 من 300')
    expect(text()).toContain('40%')
  })

  it('filters by state, name and folder', () => {
    jest.useFakeTimers()
    fixture.detectChanges()
    show([])
    component.setFilter('failed')
    const params = (r) => r.request.params
    let request = http.expectOne((r) => r.url === url)
    expect(params(request).get('state')).toEqual('failed')
    component.showBatch(file({ batch_id: 'b1', batch_name: 'x' }))
    expect(request.cancelled).toBeTruthy()
    request = http.expectOne((r) => r.params.get('batch_id') === 'b1')
    component.search = ' عقد '
    component.onSearch()
    jest.advanceTimersByTime(300)
    request = http.expectOne((r) => r.params.get('search') === 'عقد')
    jest.useRealTimers()
  })

  it('applies an action to what was selected, after asking', async () => {
    fixture.detectChanges()
    show([file({}), file({ task_id: 't2' })])
    component.toggle(component.files[1])
    await component.runOnSelection('cancel')
    expect(dialog.confirm).toHaveBeenCalled()
    const request = http.expectOne(`${url}cancel/`)
    expect(request.request.body).toEqual({ task_ids: ['t2'] })
    request.flush({ count: 1 })
    expect(component.selectionCount).toEqual(0)
    expect(toast.showInfo).toHaveBeenCalled()

    dialog.confirm.mockResolvedValue(false)
    await component.runOnState('cancel', 'waiting')
    http.expectNone(`${url}cancel/`)
    // Nothing is lost by these, so they are done at once.
    dialog.confirm.mockClear()
    await component.runOn('move_to_front', component.files[0])
    expect(dialog.confirm).not.toHaveBeenCalled()
    http.expectOne(`${url}move_to_front/`)
  })

  it('can mean all files of a state, not only those of the page', async () => {
    fixture.detectChanges()
    show([file({})], 120)
    component.togglePage()
    // Without a filter "all" would be everything: not offered.
    expect(component.canSelectAll).toBeFalsy()
    component.setFilter('waiting')
    show([file({})], 120)
    component.togglePage()
    expect(component.canSelectAll).toBeTruthy()
    component.allSelected = true
    expect(component.selectionCount).toEqual(120)
    await component.runOnSelection('move_to_front')
    expect(http.expectOne(`${url}move_to_front/`).request.body).toEqual({
      state: 'waiting',
    })
  })

  it('manages what this browser is sending', async () => {
    fixture.detectChanges()
    show([])
    uploads.uploadFile(new File(['abc'], 'a.pdf'))
    const post = () =>
      http.match(`${environment.apiBaseUrl}documents/post_document/`)
    const [first] = post()
    fixture.detectChanges()
    expect(text()).toContain('الرفع من هذا الجهاز')
    const [upload] = component.sending

    component.pauseAll()
    expect(first.cancelled).toBeTruthy()
    expect(upload.paused).toBeTruthy()
    component.resumeAll()
    const [second] = post()
    expect(upload.paused).toBeFalsy()

    await component.cancelUpload(upload)
    expect(second.cancelled).toBeTruthy()
    expect(component.sending).toEqual([])
  })

  it('formats durations', () => {
    expect(formatDuration(75)).toEqual('1:15')
    expect(formatDuration(3725)).toEqual('1:02:05')
  })
})
