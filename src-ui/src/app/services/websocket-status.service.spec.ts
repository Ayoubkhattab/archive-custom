import {
  HttpEventType,
  HttpResponse,
  provideHttpClient,
  withInterceptorsFromDi,
} from '@angular/common/http'
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing'
import { TestBed } from '@angular/core/testing'
import WS from 'jest-websocket-mock'
import { environment } from 'src/environments/environment'
import { DocumentService } from './rest/document.service'
import { SettingsService } from './settings.service'
import {
  FILE_STATUS_MESSAGES,
  FileStatusPhase,
  WebsocketStatusService,
  WebsocketStatusType,
} from './websocket-status.service'

describe('ConsumerStatusService', () => {
  let httpTestingController: HttpTestingController
  let websocketStatusService: WebsocketStatusService
  let documentService: DocumentService
  let settingsService: SettingsService

  const server = new WS(
    `${environment.webSocketProtocol}//${environment.webSocketHost}${environment.webSocketBaseUrl}status/`,
    { jsonProtocol: true }
  )

  beforeEach(() => {
    TestBed.configureTestingModule({
      imports: [],
      providers: [
        WebsocketStatusService,
        DocumentService,
        SettingsService,
        provideHttpClient(withInterceptorsFromDi()),
        provideHttpClientTesting(),
      ],
    })

    httpTestingController = TestBed.inject(HttpTestingController)
    settingsService = TestBed.inject(SettingsService)
    settingsService.currentUser = {
      id: 1,
      username: 'testuser',
      is_superuser: false,
    }
    websocketStatusService = TestBed.inject(WebsocketStatusService)
    documentService = TestBed.inject(DocumentService)
  })

  afterEach(() => {
    httpTestingController.verify()
  })

  it('should update status on websocket processing progress', () => {
    const task_id = '1234'
    const status = websocketStatusService.newFileUpload('file.pdf')
    expect(status.getProgress()).toEqual(0)

    websocketStatusService.connect()

    websocketStatusService
      .onDocumentConsumptionFinished()
      .subscribe((filestatus) => {
        expect(filestatus.phase).toEqual(FileStatusPhase.SUCCESS)
      })

    websocketStatusService.onDocumentDetected().subscribe((filestatus) => {
      expect(filestatus.phase).toEqual(FileStatusPhase.STARTED)
    })

    server.send({
      type: WebsocketStatusType.STATUS_UPDATE,
      data: {
        task_id,
        filename: 'file.pdf',
        current_progress: 50,
        max_progress: 100,
        document_id: 12,
        status: 'WORKING',
      },
    })

    expect(status.getProgress()).toBeCloseTo(0.6) // (0.8 * 50/100) + .2
    expect(websocketStatusService.getConsumerStatusNotCompleted()).toEqual([
      status,
    ])

    server.send({
      type: WebsocketStatusType.STATUS_UPDATE,
      data: {
        task_id,
        filename: 'file.pdf',
        current_progress: 100,
        max_progress: 100,
        document_id: 12,
        status: 'SUCCESS',
        message: FILE_STATUS_MESSAGES.finished,
      },
    })

    expect(status.getProgress()).toEqual(1)
    expect(websocketStatusService.getConsumerStatusNotCompleted()).toHaveLength(
      0
    )
    expect(websocketStatusService.getConsumerStatusCompleted()).toHaveLength(1)

    websocketStatusService.disconnect()
  })

  it('should update status on websocket failed progress', () => {
    const task_id = '1234'
    const status = websocketStatusService.newFileUpload('file.pdf')
    status.taskId = task_id
    websocketStatusService.connect()

    websocketStatusService
      .onDocumentConsumptionFailed()
      .subscribe((filestatus) => {
        expect(filestatus.phase).toEqual(FileStatusPhase.FAILED)
      })

    server.send({
      type: WebsocketStatusType.STATUS_UPDATE,
      data: {
        task_id,
        filename: 'file.pdf',
        current_progress: 50,
        max_progress: 100,
        document_id: 12,
      },
    })

    expect(websocketStatusService.getConsumerStatusNotCompleted()).toEqual([
      status,
    ])

    server.send({
      type: WebsocketStatusType.STATUS_UPDATE,
      data: {
        task_id,
        filename: 'file.pdf',
        current_progress: 50,
        max_progress: 100,
        document_id: 12,
        status: 'FAILED',
        message: FILE_STATUS_MESSAGES.document_already_exists,
      },
    })

    expect(websocketStatusService.getConsumerStatusNotCompleted()).toHaveLength(
      0
    )
    expect(websocketStatusService.getConsumerStatusCompleted()).toHaveLength(1)
  })

  it('should update status on upload progress', () => {
    const task_id = '1234'
    const status = websocketStatusService.newFileUpload('file.pdf')

    documentService.uploadDocument({}).subscribe((event) => {
      if (event.type === HttpEventType.Response) {
        status.taskId = event.body['task_id']
        status.message = $localize`Upload complete, waiting...`
      } else if (event.type === HttpEventType.UploadProgress) {
        status.updateProgress(
          FileStatusPhase.UPLOADING,
          event.loaded,
          event.total
        )
      }
    })

    const req = httpTestingController.expectOne(
      `${environment.apiBaseUrl}documents/post_document/`
    )

    req.event(
      new HttpResponse({
        body: {
          task_id,
        },
      })
    )

    req.event({
      type: HttpEventType.UploadProgress,
      loaded: 100,
      total: 300,
    })

    expect(
      websocketStatusService.getConsumerStatus(FileStatusPhase.UPLOADING)
    ).toEqual([status])
    expect(websocketStatusService.getConsumerStatus()).toEqual([status])
    expect(websocketStatusService.getConsumerStatusNotCompleted()).toEqual([
      status,
    ])

    req.event({
      type: HttpEventType.UploadProgress,
      loaded: 300,
      total: 300,
    })

    expect(status.getProgress()).toEqual(0.2) // 0.2 * 300/300
  })

  it('should support dismiss completed', () => {
    websocketStatusService.connect()
    server.send({
      type: WebsocketStatusType.STATUS_UPDATE,
      data: {
        task_id: '1234',
        filename: 'file.pdf',
        current_progress: 100,
        max_progress: 100,
        document_id: 12,
        status: 'SUCCESS',
        message: 'finished',
      },
    })

    expect(websocketStatusService.getConsumerStatusCompleted()).toHaveLength(1)
    websocketStatusService.dismissCompleted()
    expect(websocketStatusService.getConsumerStatusCompleted()).toHaveLength(0)
    websocketStatusService.disconnect()
  })

  it('should support dismiss', () => {
    const task_id = '1234'
    const status = websocketStatusService.newFileUpload('file.pdf')
    status.taskId = task_id
    status.updateProgress(FileStatusPhase.UPLOADING, 50, 100)

    const status2 = websocketStatusService.newFileUpload('file2.pdf')
    status2.updateProgress(FileStatusPhase.UPLOADING, 50, 100)

    expect(
      websocketStatusService.getConsumerStatus(FileStatusPhase.UPLOADING)
    ).toEqual([status, status2])
    expect(websocketStatusService.getConsumerStatus()).toEqual([
      status,
      status2,
    ])
    expect(websocketStatusService.getConsumerStatusNotCompleted()).toEqual([
      status,
      status2,
    ])

    websocketStatusService.dismiss(status)
    expect(websocketStatusService.getConsumerStatus()).toEqual([status2])

    websocketStatusService.dismiss(status2)
    expect(websocketStatusService.getConsumerStatus()).toHaveLength(0)
  })

  it('should support fail', () => {
    const task_id = '1234'
    const status = websocketStatusService.newFileUpload('file.pdf')
    status.taskId = task_id
    status.updateProgress(FileStatusPhase.UPLOADING, 50, 100)
    expect(websocketStatusService.getConsumerStatusNotCompleted()).toHaveLength(
      1
    )
    expect(websocketStatusService.getConsumerStatusCompleted()).toHaveLength(0)
    websocketStatusService.fail(status, 'fail')
    expect(websocketStatusService.getConsumerStatusNotCompleted()).toHaveLength(
      0
    )
    expect(websocketStatusService.getConsumerStatusCompleted()).toHaveLength(1)
  })

  it('should notify of document created on status message without upload', () => {
    let detected = false
    websocketStatusService.onDocumentDetected().subscribe((filestatus) => {
      expect(filestatus.phase).toEqual(FileStatusPhase.STARTED)
      detected = true
    })

    websocketStatusService.connect()
    server.send({
      type: WebsocketStatusType.STATUS_UPDATE,
      data: {
        task_id: '1234',
        filename: 'file.pdf',
        current_progress: 0,
        max_progress: 100,
        message: 'new_file',
        status: 'STARTED',
      },
    })

    websocketStatusService.disconnect()
    expect(detected).toBeTruthy()
  })

  it('should notify of document in progress without upload', () => {
    websocketStatusService.connect()
    server.send({
      type: WebsocketStatusType.STATUS_UPDATE,
      data: {
        task_id: '1234',
        filename: 'file.pdf',
        current_progress: 50,
        max_progress: 100,
        docuement_id: 12,
        status: 'WORKING',
      },
    })

    websocketStatusService.disconnect()
    expect(websocketStatusService.getConsumerStatusNotCompleted()).toHaveLength(
      1
    )
  })

  it('should not notify current user if document has different expected owner', () => {
    websocketStatusService.connect()
    server.send({
      type: WebsocketStatusType.STATUS_UPDATE,
      data: {
        task_id: '1234',
        filename: 'file1.pdf',
        current_progress: 50,
        max_progress: 100,
        docuement_id: 12,
        owner_id: 1,
        status: 'WORKING',
      },
    })

    server.send({
      type: WebsocketStatusType.STATUS_UPDATE,
      data: {
        task_id: '5678',
        filename: 'file2.pdf',
        current_progress: 50,
        max_progress: 100,
        docuement_id: 13,
        owner_id: 2,
        status: 'WORKING',
      },
    })

    websocketStatusService.disconnect()
    expect(websocketStatusService.getConsumerStatusNotCompleted()).toHaveLength(
      1
    )
  })

  it('should notify user if user can view or is in group', () => {
    settingsService.currentUser = {
      id: 1,
      username: 'testuser',
      is_superuser: false,
      groups: [1],
    }
    websocketStatusService.connect()
    server.send({
      type: WebsocketStatusType.STATUS_UPDATE,
      data: {
        task_id: '1234',
        filename: 'file1.pdf',
        current_progress: 50,
        max_progress: 100,
        docuement_id: 12,
        owner_id: 2,
        status: 'WORKING',
        users_can_view: [1],
        groups_can_view: [],
      },
    })
    expect(websocketStatusService.getConsumerStatusNotCompleted()).toHaveLength(
      1
    )
    server.send({
      type: WebsocketStatusType.STATUS_UPDATE,
      data: {
        task_id: '5678',
        filename: 'file2.pdf',
        current_progress: 50,
        max_progress: 100,
        docuement_id: 13,
        owner_id: 2,
        status: 'WORKING',
        users_can_view: [],
        groups_can_view: [1],
      },
    })
    expect(websocketStatusService.getConsumerStatusNotCompleted()).toHaveLength(
      2
    )
  })

  describe('progress', () => {
    const send = (data: object) =>
      websocketStatusService.handleProgressUpdate({
        filename: 'x.zip',
        max_progress: 100,
        document_id: null,
        ...data,
      })

    it('never moves back', () => {
      const status = websocketStatusService.newFileUpload('a.pdf')
      status.taskId = 't'
      status.updateProgress(FileStatusPhase.UPLOADING, 60, 100)
      // A chunk that failed and is sent again.
      status.updateProgress(FileStatusPhase.UPLOADING, 40, 100)
      expect(status.getUploadFraction()).toEqual(0.6)

      const started = { task_id: 't', current_progress: 0, status: 'STARTED' }
      send(started)
      expect(status.phase).toEqual(FileStatusPhase.WORKING)
      expect(status.getUploadFraction()).toEqual(1)

      send({ task_id: 't', current_progress: 50, status: 'WORKING' })
      send({ task_id: 't', current_progress: 30, status: 'WORKING' })
      expect(status.getProcessingFraction()).toEqual(0.5)
    })

    it('reports a failure once, with its first message', () => {
      const failed = jest.fn()
      websocketStatusService.onDocumentConsumptionFailed().subscribe(failed)
      const data = { task_id: 't', current_progress: 100, status: 'FAILED' }
      send({ ...data, message: 'document_already_exists' })
      send({ ...data, message: 'raw error' })
      expect(failed).toHaveBeenCalledTimes(1)
      expect(websocketStatusService.getConsumerStatus()[0].message).toEqual(
        FILE_STATUS_MESSAGES.document_already_exists
      )
    })

    it('does not take a failed upload for a new one of that name', () => {
      const old = websocketStatusService.newFileUpload('x.zip')
      websocketStatusService.fail(old, 'no connection')
      const retry = websocketStatusService.newFileUpload('x.zip')
      send({ task_id: 't', current_progress: 10, status: 'WORKING' })
      expect(old.taskId).toBeUndefined()
      expect(retry.taskId).toEqual('t')
    })

    it('joins an entry that came before the answer to the upload', () => {
      const first = websocketStatusService.newFileUpload('x.zip')
      const second = websocketStatusService.newFileUpload('x.zip')
      // Belongs to the second one, but nothing tells yet.
      send({ task_id: 't2', current_progress: 40, status: 'WORKING' })
      websocketStatusService.attachTask(second, 't2')
      websocketStatusService.attachTask(first, 't1')
      expect(second.getProcessingFraction()).toEqual(0.4)
      expect(first.phase).toEqual(FileStatusPhase.UPLOADING)
      expect(first.taskId).toEqual('t1')
      expect(websocketStatusService.getConsumerStatus()).toHaveLength(2)
    })

    it('does not keep the progress of another file of that name', () => {
      const upload = websocketStatusService.newFileUpload('x.zip')
      // An older upload that is still being processed.
      send({ task_id: 'old', current_progress: 73, status: 'WORKING' })
      websocketStatusService.attachTask(upload, 'new')
      expect(upload.getProcessingFraction()).toEqual(0)
      send({ task_id: 'new', current_progress: 10, status: 'WORKING' })
      expect(upload.getProcessingFraction()).toEqual(0.1)
      send({ task_id: 'old', current_progress: 80, status: 'WORKING' })
      expect(websocketStatusService.getConsumerStatus()).toHaveLength(2)
      expect(upload.getProcessingFraction()).toEqual(0.1)
    })

    it('follows the files of an archive', () => {
      const finished = jest.fn()
      websocketStatusService.onDocumentConsumptionFinished().subscribe(finished)
      const batch = { total: 2, done: 0, failed: 0, skipped: 0 }
      send({ task_id: 'zip', current_progress: 5, status: 'WORKING', batch })
      const file = { task_id: 'f1', filename: 'a.pdf', batch_id: 'zip' }
      send({ ...file, current_progress: 50, status: 'WORKING' })
      const [archive, child] = websocketStatusService.getConsumerStatus()
      expect(child.batchId).toEqual('zip')

      send({ ...file, current_progress: 100, status: 'SUCCESS' })
      // Stored files are only counted, not kept in the list.
      expect(websocketStatusService.getConsumerStatus()).toEqual([archive])
      expect(finished).toHaveBeenCalledTimes(1)

      send({
        task_id: 'zip',
        current_progress: 100,
        status: 'SUCCESS',
        batch: { ...batch, done: 2, failed: 1 },
      })
      expect(archive.phase).toEqual(FileStatusPhase.SUCCESS)
      // A message another worker sent earlier.
      send({ task_id: 'zip', current_progress: 50, status: 'WORKING', batch })
      expect(archive.batch.done).toEqual(2)
    })
  })

  describe('after the connection was lost', () => {
    const settle = () => new Promise((resolve) => setTimeout(resolve, 0))
    const tasksUrl = `${environment.apiBaseUrl}tasks/?task_id=t`
    const batchUrl = `${environment.apiBaseUrl}tasks/batch/?task_id=t`

    function unfinished() {
      const status = websocketStatusService.newFileUpload('a.pdf')
      status.taskId = 't'
      websocketStatusService.refreshUnfinished()
      return status
    }

    it('connects again and asks what happened', () => {
      jest.useFakeTimers()
      const refresh = jest
        .spyOn(websocketStatusService, 'refreshUnfinished')
        .mockResolvedValue()
      websocketStatusService.connect()
      const connect = jest.spyOn(websocketStatusService, 'connect')
      websocketStatusService['statusWebSocket'].onclose(null)
      jest.advanceTimersByTime(1000)
      expect(connect).toHaveBeenCalledTimes(1)
      expect(refresh).toHaveBeenCalled()

      // Logging out closes it for good.
      websocketStatusService.disconnect()
      jest.advanceTimersByTime(60_000)
      expect(connect).toHaveBeenCalledTimes(1)
      jest.useRealTimers()
    })

    it('finds a finished document', async () => {
      const status = unfinished()
      httpTestingController
        .expectOne(tasksUrl)
        .flush([{ status: 'SUCCESS', related_document: '12' }])
      await settle()
      expect(status.phase).toEqual(FileStatusPhase.SUCCESS)
      expect(status.documentId).toEqual(12)
    })

    it('finds a failed document', async () => {
      const status = unfinished()
      httpTestingController
        .expectOne(tasksUrl)
        .flush([{ status: 'FAILURE', result: 'Traceback:\n  x\nno space' }])
      await settle()
      expect(status.phase).toEqual(FileStatusPhase.FAILED)
      expect(status.message).toEqual('no space')
    })

    it('finds an archive whose files are still processed', async () => {
      const status = unfinished()
      httpTestingController.expectOne(tasksUrl).flush([{ status: 'SUCCESS' }])
      await settle()
      httpTestingController
        .expectOne(batchUrl)
        .flush({ total: 4, done: 1, failed: 0, skipped: 0 })
      await settle()
      expect(status.finished).toBeFalsy()
      expect(status.batch.done).toEqual(1)
    })
  })

  it('should trigger deleted subject on document deleted', () => {
    let deleted = false
    websocketStatusService.onDocumentDeleted().subscribe(() => {
      deleted = true
    })

    websocketStatusService.connect()
    server.send({
      type: WebsocketStatusType.DOCUMENTS_DELETED,
      data: {
        documents: [1, 2, 3],
      },
    })

    websocketStatusService.disconnect()
    expect(deleted).toBeTruthy()
  })
})
