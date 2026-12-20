import { provideHttpClient } from '@angular/common/http'
import { provideHttpClientTesting } from '@angular/common/http/testing'
import { ComponentFixture, TestBed } from '@angular/core/testing'
import { provideRouter } from '@angular/router'
import { allIcons, NgxBootstrapIconsModule } from 'ngx-bootstrap-icons'
import { PermissionsService } from 'src/app/services/permissions.service'
import {
  FileStatus,
  FileStatusPhase,
  WebsocketStatusService,
} from 'src/app/services/websocket-status.service'
import { UploadStatusComponent } from './upload-status.component'

describe('UploadStatusComponent', () => {
  let component: UploadStatusComponent
  let fixture: ComponentFixture<UploadStatusComponent>
  let service: WebsocketStatusService

  beforeEach(() => {
    TestBed.configureTestingModule({
      imports: [NgxBootstrapIconsModule.pick(allIcons), UploadStatusComponent],
      providers: [
        provideRouter([]),
        {
          provide: PermissionsService,
          useValue: { currentUserCan: () => true },
        },
        provideHttpClient(),
        provideHttpClientTesting(),
      ],
    })
    service = TestBed.inject(WebsocketStatusService)
    fixture = TestBed.createComponent(UploadStatusComponent)
    component = fixture.componentInstance
  })

  function add(changes: Partial<FileStatus>): FileStatus {
    return Object.assign(
      service.newFileUpload(changes.filename ?? 'f'),
      changes
    )
  }

  const working = (progress: number): Partial<FileStatus> => ({
    phase: FileStatusPhase.WORKING,
    currentPhaseProgress: progress,
    currentPhaseMaxProgress: 100,
  })

  function addArchive() {
    const archive = add({
      filename: 'x.zip',
      taskId: 'zip',
      ...working(5),
      batch: {
        total: 10,
        done: 4,
        failed: 1,
        skipped: 2,
        failures: [{ filename: 'b.pdf', message: 'document_already_exists' }],
      },
    })
    const active = add({
      filename: 'a.pdf',
      taskId: 'a',
      batchId: 'zip',
      uploaded: false,
      ...working(50),
      detail: { stage: 'ocr', current: 12, total: 300 },
    })
    return { archive, active }
  }

  const bars = () =>
    Array.from(fixture.nativeElement.querySelectorAll('.progress-bar')).map(
      (bar: HTMLElement) => bar.style.width
    )

  it('shows nothing without uploads', () => {
    fixture.detectChanges()
    expect(fixture.nativeElement.querySelector('.card')).toBeNull()
  })

  it('shows the upload and the processing as two parts of one bar', () => {
    const status = add({
      phase: FileStatusPhase.UPLOADING,
      currentPhaseProgress: 30,
      currentPhaseMaxProgress: 100,
      uploadSpeed: 2 * 1024 * 1024,
      uploadSecondsLeft: 75,
      message: 'Uploading...',
    })
    fixture.detectChanges()
    expect(bars()).toEqual(['30%', '0%'])
    const text = fixture.nativeElement.textContent
    expect(text).toContain('30%')
    expect(text).toContain('2.0 MB/s')
    expect(text).toContain('1:15')

    Object.assign(status, working(40), {
      detail: { stage: 'ocr', current: 12, total: 300 },
    })
    fixture.detectChanges()
    expect(bars()).toEqual(['100%', '40%'])
    expect(fixture.nativeElement.textContent).toContain('page 12 of 300')
    expect(fixture.nativeElement.textContent).not.toContain('MB/s')
  })

  it('lists the files of an archive under it', () => {
    const { archive, active } = addArchive()
    expect(component.getStatus()).toEqual([archive])
    expect(component.getActiveFiles(archive)).toEqual([active])
    // 4 finished and half of another one, of 10.
    expect(component.getPercent(archive)).toEqual(45)
    expect(component.getStatusSummary()).toEqual(
      'Processing: 6, Failed: 1, Added: 3'
    )
    fixture.detectChanges()
    const text = fixture.nativeElement.textContent
    expect(text).toContain('4 of 10 files processed')
    expect(text).toContain('1 could not be added')
    expect(text).toContain('2 skipped')
    expect(text).toContain('b.pdf')
    expect(text).toContain('Document already exists')
  })

  it('shows a file of an archive that is not listed itself', () => {
    const file = add({ batchId: 'unknown', ...working(10) })
    expect(component.getStatus()).toEqual([file])
  })

  it('dismisses an archive with its files, and only what is finished', () => {
    const { archive } = addArchive()
    const other = add({ ...working(10) })
    component.dismissCompleted()
    expect(component.getStatus()).toEqual([archive, other])
    archive.phase = FileStatusPhase.SUCCESS
    component.dismissCompleted()
    expect(component.getStatus()).toEqual([other])
  })

  it('colors by outcome', () => {
    const { archive } = addArchive()
    expect(component.getStatusColor(archive)).toEqual('primary')
    expect(
      component.getStatusColor(add({ phase: FileStatusPhase.FAILED }))
    ).toEqual('danger')
    archive.phase = FileStatusPhase.SUCCESS
    expect(component.getStatusColor(archive)).toEqual('warning')
    archive.batch.failed = 0
    expect(component.getStatusColor(archive)).toEqual('success')
  })

  it('can be collapsed to one bar', () => {
    add({ uploaded: false, ...working(50) })
    component.collapsed = true
    fixture.detectChanges()
    expect(bars()).toEqual(['50%'])
  })
})
