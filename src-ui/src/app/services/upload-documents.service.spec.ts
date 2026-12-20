import {
  HttpEventType,
  provideHttpClient,
  withInterceptorsFromDi,
} from '@angular/common/http'
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing'
import { TestBed } from '@angular/core/testing'
import { environment } from 'src/environments/environment'
import { UploadDocumentsService } from './upload-documents.service'
import {
  FileStatusPhase,
  WebsocketStatusService,
} from './websocket-status.service'

describe('UploadDocumentsService', () => {
  let httpTestingController: HttpTestingController
  let uploadDocumentsService: UploadDocumentsService
  let websocketStatusService: WebsocketStatusService

  beforeEach(() => {
    TestBed.configureTestingModule({
      imports: [],
      providers: [
        UploadDocumentsService,
        WebsocketStatusService,
        provideHttpClient(withInterceptorsFromDi()),
        provideHttpClientTesting(),
      ],
    })

    httpTestingController = TestBed.inject(HttpTestingController)
    uploadDocumentsService = TestBed.inject(UploadDocumentsService)
    websocketStatusService = TestBed.inject(WebsocketStatusService)
  })

  afterEach(() => {
    httpTestingController.verify()
  })

  it('calls post_document api endpoint on upload', () => {
    const file = new File(
      [new Blob(['testing'], { type: 'application/pdf' })],
      'file.pdf'
    )
    uploadDocumentsService.uploadFile(file)
    const req = httpTestingController.match(
      `${environment.apiBaseUrl}documents/post_document/`
    )
    expect(req[0].request.method).toEqual('POST')

    req[0].flush('123-456')
  })

  it('files the upload in a folder when asked', () => {
    const file = new File(['x'], 'archive.zip')
    uploadDocumentsService.uploadFile(file, { folder: 12 })
    const [req] = httpTestingController.match(
      `${environment.apiBaseUrl}documents/post_document/`
    )
    const body = req.request.body as FormData
    expect(body.get('folder')).toEqual('12')
    expect(body.get('from_webui')).toEqual('true')
    req.flush('123-456')

    uploadDocumentsService.uploadFile(new File(['y'], 'b.pdf'))
    const [plain] = httpTestingController.match(
      `${environment.apiBaseUrl}documents/post_document/`
    )
    expect((plain.request.body as FormData).has('folder')).toBeFalsy()
    plain.flush('789')
  })

  it('updates progress during upload and failure', () => {
    const file = new File(
      [new Blob(['testing'], { type: 'application/pdf' })],
      'file.pdf'
    )
    const file2 = new File(
      [new Blob(['testing'], { type: 'application/pdf' })],
      'file2.pdf'
    )
    uploadDocumentsService.uploadFile(file)
    uploadDocumentsService.uploadFile(file2)

    expect(websocketStatusService.getConsumerStatusNotCompleted()).toHaveLength(
      2
    )
    expect(
      websocketStatusService.getConsumerStatus(FileStatusPhase.UPLOADING)
    ).toHaveLength(0)

    const req = httpTestingController.match(
      `${environment.apiBaseUrl}documents/post_document/`
    )

    req[0].event({
      type: HttpEventType.UploadProgress,
      loaded: 100,
      total: 300,
    })

    expect(
      websocketStatusService.getConsumerStatus(FileStatusPhase.UPLOADING)
    ).toHaveLength(1)
  })

  it('updates progress on failure', () => {
    const file = new File(
      [new Blob(['testing'], { type: 'application/pdf' })],
      'file.pdf'
    )
    uploadDocumentsService.uploadFile(file)

    let req = httpTestingController.match(
      `${environment.apiBaseUrl}documents/post_document/`
    )

    expect(
      websocketStatusService.getConsumerStatus(FileStatusPhase.FAILED)
    ).toHaveLength(0)

    req[0].flush(
      {},
      {
        status: 400,
        statusText: 'failed',
      }
    )

    expect(
      websocketStatusService.getConsumerStatus(FileStatusPhase.FAILED)
    ).toHaveLength(1)

    uploadDocumentsService.uploadFile(file)

    req = httpTestingController.match(
      `${environment.apiBaseUrl}documents/post_document/`
    )

    req[0].flush(
      {},
      {
        status: 500,
        statusText: 'failed',
      }
    )

    expect(
      websocketStatusService.getConsumerStatus(FileStatusPhase.FAILED)
    ).toHaveLength(2)
  })

  it('keeps uploads of files with the same name apart', () => {
    // A dropped folder can hold a/1.pdf and b/1.pdf.
    for (let i = 0; i < 5; i++) {
      uploadDocumentsService.uploadFile(new File([`${i}`], '1.pdf'))
    }
    const url = `${environment.apiBaseUrl}documents/post_document/`
    const first = httpTestingController.match(url)
    expect(first).toHaveLength(4)
    first.forEach((req, i) => req.flush(`task-${i}`))
    // Every answer freed its slot, so the last one is sent too.
    httpTestingController.expectOne(url).flush('task-4')
    expect(
      websocketStatusService.getConsumerStatus().map((s) => s.taskId)
    ).toEqual(['task-0', 'task-1', 'task-2', 'task-3', 'task-4'])
  })

  describe('folders', () => {
    const url = `${environment.apiBaseUrl}documents/post_document/`
    const folderFile = (name: string, path: string, content = 'x') => ({
      file: new File([content], name),
      path,
    })
    const batchMessage = (id: string, done: number, failed = 0) =>
      websocketStatusService.handleProgressUpdate({
        task_id: id,
        filename: 'Project',
        status: 'WORKING',
        document_id: null,
        batch: { total: 2, done, failed, skipped: 0 },
      })

    it('keeps the structure and shows one entry', () => {
      uploadDocumentsService.uploadFolder(
        'Project',
        [
          folderFile('a.pdf', 'Project', '12345678'),
          folderFile('b.pdf', 'Project/plans', '12'),
          folderFile('empty.txt', 'Project', ''),
          folderFile('Thumbs.db', 'Project/plans'),
          folderFile('config', 'Project/.git'),
        ],
        { folder: 5 }
      )
      const [status, ...others] = websocketStatusService.getConsumerStatus()
      expect(others).toEqual([])
      expect(status.batch).toMatchObject({ total: 2, done: 0, skipped: 1 })

      const requests = httpTestingController.match(url)
      const bodies = requests.map((r) => r.request.body as FormData)
      expect(bodies.map((b) => b.get('folder_path'))).toEqual([
        'Project',
        'Project/plans',
      ])
      expect(bodies.map((b) => b.get('folder'))).toEqual(['5', '5'])
      expect(bodies.map((b) => b.get('batch_total'))).toEqual(['2', '2'])
      expect(bodies[0].get('batch_id')).toEqual(status.taskId)

      requests[0].flush('task-a')
      // 8 of 10 bytes.
      expect(status.getUploadFraction()).toEqual(0.8)
      // Processing starts while the other file is still being sent.
      batchMessage(status.taskId, 1)
      expect(status.getProcessingFraction()).toEqual(0.5)
      expect(status.getUploadFraction()).toEqual(0.8)

      requests[1].flush('task-b')
      expect(status.getUploadFraction()).toEqual(1)
      expect(status.finished).toBeFalsy()
      batchMessage(status.taskId, 2)
      expect(status.phase).toEqual(FileStatusPhase.SUCCESS)
    })

    it('finishes although a file could not be sent', () => {
      uploadDocumentsService.uploadFolder('Project', [
        folderFile('a.pdf', 'Project'),
        folderFile('b.pdf', 'Project'),
      ])
      const [status] = websocketStatusService.getConsumerStatus()
      const [first, second] = httpTestingController.match(url)
      first.flush('task-a')
      second.flush(
        { document: ['refused'] },
        { status: 400, statusText: 'Bad Request' }
      )
      expect(status.finished).toBeFalsy()
      expect(status.batch.failures).toEqual([
        { filename: 'b.pdf', message: 'refused' },
      ])
      batchMessage(status.taskId, 1)
      expect(status.phase).toEqual(FileStatusPhase.SUCCESS)
      expect(status.batch).toMatchObject({ done: 2, failed: 1 })
    })

    it('says when there is nothing to upload', () => {
      uploadDocumentsService.uploadFolder('Empty', [])
      expect(
        websocketStatusService.getConsumerStatus(FileStatusPhase.FAILED)
      ).toHaveLength(1)
    })

    it('reads the folders of a folder input', () => {
      const upload = jest
        .spyOn(uploadDocumentsService, 'uploadFolder')
        .mockReturnValue()
      const file = new File(['x'], 'a.pdf')
      Object.defineProperty(file, 'webkitRelativePath', {
        value: 'Project/plans/a.pdf',
      })
      uploadDocumentsService.uploadChosenFolder([file], { folder: 3 })
      expect(upload).toHaveBeenCalledWith(
        'Project',
        [{ file, path: 'Project/plans' }],
        { folder: 3 }
      )
    })
  })

  it('sends the files of a confirmed folder import', () => {
    const files = ['a', 'b', 'c'].map((name) => ({
      file: new File([name], `${name}.txt`),
      path: 'Project',
    }))
    uploadDocumentsService.uploadImportedFolder(
      {
        id: 4,
        source_name: 'Project',
        // "b" was left out in the preview.
        uploads: [
          { position: 0, import_item: 10 },
          { position: 2, import_item: 12 },
        ],
      } as any,
      files
    )
    const requests = httpTestingController.match(
      `${environment.apiBaseUrl}documents/post_document/`
    )
    const sent = requests.map(({ request }) => {
      const body = request.body as FormData
      return [(body.get('document') as File).name, body.get('import_item')]
    })
    expect(sent).toEqual([
      ['a.txt', '10'],
      ['c.txt', '12'],
    ])
    const [status] = websocketStatusService.getConsumerStatus()
    expect(status.taskId).toEqual('import-4')
    expect(status.batch.total).toEqual(2)
    requests.forEach((request) => request.flush('task'))
  })

  it('sends a file of an import again after a lost connection', async () => {
    uploadDocumentsService.retryBaseDelayMs = 0
    const url = `${environment.apiBaseUrl}documents/post_document/`
    const file = { file: new File(['a'], 'a.txt'), path: '' }
    const sending = uploadDocumentsService.uploadImportedFolder(
      {
        id: 4,
        source_name: 'x',
        uploads: [{ position: 0, import_item: 10 }],
      } as any,
      [file]
    )
    let sent = false
    void sending.sent.then(() => (sent = true))
    const next = async () => {
      for (;;) {
        const [request] = httpTestingController.match(url)
        if (request) return request
        await new Promise((resolve) => setTimeout(resolve, 1))
      }
    }
    ;(await next()).error(new ProgressEvent('error'))
    ;(await next()).flush('', { status: 503, statusText: 'Busy' })
    expect(sent).toBe(false)
    ;(await next()).flush('task')
    await sending.sent
    const [status] = websocketStatusService.getConsumerStatus()
    expect(status.batch.failed).toBe(0)
  })

  it('does not send again what the server has refused', async () => {
    const url = `${environment.apiBaseUrl}documents/post_document/`
    const sending = uploadDocumentsService.uploadImportedFolder(
      {
        id: 4,
        source_name: 'x',
        uploads: [{ position: 0, import_item: 10 }],
      } as any,
      [{ file: new File(['a'], 'a.txt'), path: '' }]
    )
    httpTestingController
      .expectOne(url)
      .flush({ code: 'upload_not_found' }, { status: 404, statusText: 'No' })
    await sending.sent
    const [status] = websocketStatusService.getConsumerStatus()
    expect(status.batch.failed).toBe(1)
  })

  describe('managing uploads', () => {
    const url = `${environment.apiBaseUrl}documents/post_document/`
    const post = () => httpTestingController.match(url)
    const upload = (name = 'a.pdf') => {
      uploadDocumentsService.uploadFile(new File(['abc'], name))
      return websocketStatusService.getConsumerStatus().at(-1)
    }

    it('pauses and resumes', () => {
      const status = upload()
      const [first] = post()
      first.event({ type: HttpEventType.UploadProgress, loaded: 2, total: 4 })
      uploadDocumentsService.pause(status)
      expect(first.cancelled).toBeTruthy()
      expect(uploadDocumentsService.canPause(status)).toBeFalsy()

      uploadDocumentsService.resume(status)
      const [second] = post()
      second.flush('task')
      expect(status.taskId).toEqual('task')
      expect(uploadDocumentsService.canCancel(status)).toBeFalsy()
    })

    it('does not send twice what was resumed while it waited', () => {
      const statuses = ['1', '2', '3', '4', '5'].map((n) => upload(n))
      const first = post()
      expect(first).toHaveLength(4)
      uploadDocumentsService.pause(statuses[4])
      uploadDocumentsService.resume(statuses[4])
      first.forEach((r, i) => r.flush(`task-${i}`))
      const rest = post()
      expect(rest).toHaveLength(1)
      rest[0].flush('task-4')
    })

    it('frees the place of a cancelled upload for the next one', () => {
      const statuses = ['1', '2', '3', '4', '5'].map((n) => upload(n))
      const first = post()
      uploadDocumentsService.cancel(statuses[0])
      expect(first[0].cancelled).toBeTruthy()
      expect(websocketStatusService.getConsumerStatus()).not.toContain(
        statuses[0]
      )
      expect(post()).toHaveLength(1)
    })

    it('sends a failed file again', () => {
      const status = upload()
      post()[0].flush({}, { status: 500, statusText: 'x' })
      expect(status.phase).toEqual(FileStatusPhase.FAILED)
      expect(uploadDocumentsService.canRetry(status)).toBeTruthy()
      uploadDocumentsService.retry(status)
      post()[0].flush('task')
      expect(status.taskId).toEqual('task')
      expect(status.phase).toEqual(FileStatusPhase.UPLOADING)
    })

    it('sends the failed files of a folder again', () => {
      const files = ['a', 'b'].map((n) => ({
        file: new File(['x'], n),
        path: 'P',
      }))
      uploadDocumentsService.uploadFolder('P', files)
      const [status] = websocketStatusService.getConsumerStatus()
      const [a, b] = post()
      a.flush('task-a')
      b.flush({}, { status: 500, statusText: 'x' })
      expect(status.batch.failed).toEqual(1)
      uploadDocumentsService.retry(status)
      expect(status.batch.failed).toEqual(0)
      post()[0].flush('task-b')
      expect(uploadDocumentsService.canRetry(status)).toBeFalsy()
    })

    it('finishes a cancelled folder with what was sent', () => {
      const files = ['a', 'b'].map((n) => ({
        file: new File(['x'], n),
        path: 'P',
      }))
      uploadDocumentsService.uploadFolder('P', files)
      const [status] = websocketStatusService.getConsumerStatus()
      post()[0].flush('task-a')
      uploadDocumentsService.cancel(status)
      expect(status.batch).toMatchObject({ total: 2, done: 1, failed: 1 })
      websocketStatusService.handleProgressUpdate({
        task_id: status.taskId,
        status: 'SUCCESS',
        document_id: null,
        batch: { total: 2, done: 1, failed: 0, skipped: 0 },
      })
      expect(status.phase).toEqual(FileStatusPhase.SUCCESS)
    })
  })

  describe('chunked uploads', () => {
    const sessionId = 'a'.repeat(32)
    const sessionsUrl = `${environment.apiBaseUrl}documents/upload_sessions/`
    const chunkUrl = (i: number) => `${sessionsUrl}${sessionId}/chunks/${i}/`
    const completeUrl = `${sessionsUrl}${sessionId}/complete/`
    // Lets the awaits inside the service run.
    const settle = () => new Promise((resolve) => setTimeout(resolve, 0))
    const bigFile = () => new File(['0123456789'], 'big.pdf')
    const session = (received: number[] = []) => ({
      id: sessionId,
      chunk_size: 4,
      total_chunks: 3,
      received,
      task_id: null,
    })

    beforeEach(() => {
      uploadDocumentsService.chunkedThreshold = 4
      uploadDocumentsService.retryBaseDelayMs = 0
    })

    it('sends chunk 0 first, then the rest, then completes', async () => {
      uploadDocumentsService.uploadFile(bigFile())

      const create = httpTestingController.expectOne(sessionsUrl)
      expect(create.request.method).toEqual('POST')
      expect(create.request.body).toMatchObject({
        filename: 'big.pdf',
        size: 10,
      })
      create.flush(session())
      await settle()

      const first = httpTestingController.expectOne(chunkUrl(0))
      expect(first.request.method).toEqual('PUT')
      expect((first.request.body as Blob).size).toEqual(4)
      // Nothing else is sent until the server accepted the file type.
      httpTestingController.expectNone(chunkUrl(1))
      first.flush({ index: 0 })
      await settle()

      const last = httpTestingController.expectOne(chunkUrl(2))
      expect((last.request.body as Blob).size).toEqual(2)
      httpTestingController.expectOne(chunkUrl(1)).flush({ index: 1 })
      last.flush({ index: 2 })
      await settle()

      const complete = httpTestingController.expectOne(completeUrl)
      expect(complete.request.body).toEqual({ from_webui: true })
      complete.flush('task-1')
      await settle()

      const [status] = websocketStatusService.getConsumerStatus()
      expect(status.taskId).toEqual('task-1')
      expect(status.phase).toEqual(FileStatusPhase.UPLOADING)
    })

    it('sends the folder with the completion of a chunked upload', async () => {
      uploadDocumentsService.uploadFile(bigFile(), { folder: 5 })
      httpTestingController.expectOne(sessionsUrl).flush(session([0, 1, 2]))
      await settle()
      const complete = httpTestingController.expectOne(completeUrl)
      expect(complete.request.body).toEqual({ from_webui: true, folder: 5 })
      complete.flush('task-2')
      await settle()
    })

    it('only sends an archive, however small, without processing it', async () => {
      uploadDocumentsService.chunkedThreshold = 1000
      const upload = uploadDocumentsService.uploadArchive(bigFile())
      httpTestingController.expectOne(sessionsUrl).flush(session([0, 1]))
      await settle()
      expect(upload.status.getUploadFraction()).toBeCloseTo(0.8)
      httpTestingController.expectOne(chunkUrl(2)).flush({ index: 2 })
      await expect(upload.session).resolves.toEqual(sessionId)
      httpTestingController.expectNone(completeUrl)
      // The dialog shows it, not the upload list.
      expect(websocketStatusService.getConsumerStatus()).toEqual([])
    })

    it('tells why an archive could not be sent, and can be cancelled', async () => {
      const refused = uploadDocumentsService.uploadArchive(bigFile())
      httpTestingController
        .expectOne(sessionsUrl)
        .flush(
          { document: ['No space'] },
          { status: 507, statusText: 'Insufficient Storage' }
        )
      await expect(refused.session).rejects.toThrow('No space')

      const cancelled = uploadDocumentsService.uploadArchive(bigFile())
      httpTestingController.expectOne(sessionsUrl).flush(session([0, 1]))
      await settle()
      const chunk = httpTestingController.expectOne(chunkUrl(2))
      cancelled.cancel()
      await expect(cancelled.session).rejects.toThrow()
      expect(chunk.cancelled).toBe(true)
      const removal = httpTestingController.expectOne(
        `${sessionsUrl}${sessionId}/`
      )
      expect(removal.request.method).toEqual('DELETE')
      removal.flush(null)
    })

    it('resumes by sending only the chunks the server is missing', async () => {
      uploadDocumentsService.uploadFile(bigFile())

      httpTestingController.expectOne(sessionsUrl).flush(session([0, 1]))
      await settle()

      httpTestingController.expectNone(chunkUrl(0))
      httpTestingController.expectNone(chunkUrl(1))
      httpTestingController.expectOne(chunkUrl(2)).flush({ index: 2 })
      await settle()

      httpTestingController.expectOne(completeUrl).flush('task-2')
      await settle()
      expect(websocketStatusService.getConsumerStatus()[0].taskId).toEqual(
        'task-2'
      )
    })

    it('retries a chunk after a network error', async () => {
      uploadDocumentsService.uploadFile(bigFile())
      httpTestingController.expectOne(sessionsUrl).flush(session([1, 2]))
      await settle()

      httpTestingController
        .expectOne(chunkUrl(0))
        .error(new ProgressEvent('error'))
      await settle()
      await settle()

      httpTestingController.expectOne(chunkUrl(0)).flush({ index: 0 })
      await settle()
      httpTestingController.expectOne(completeUrl).flush('task-3')
      await settle()
      expect(websocketStatusService.getConsumerStatus()[0].taskId).toEqual(
        'task-3'
      )
    })

    it('continues a paused upload with the missing chunks', async () => {
      uploadDocumentsService.uploadFile(bigFile())
      const [status] = websocketStatusService.getConsumerStatus()
      httpTestingController.expectOne(sessionsUrl).flush(session())
      await settle()
      httpTestingController.expectOne(chunkUrl(0)).flush({ index: 0 })
      await settle()
      const inFlight = httpTestingController.expectOne(chunkUrl(1))
      httpTestingController.expectOne(chunkUrl(2))
      uploadDocumentsService.pause(status)
      expect(inFlight.cancelled).toBeTruthy()
      await settle()
      expect(status.phase).toEqual(FileStatusPhase.UPLOADING)

      uploadDocumentsService.resume(status)
      httpTestingController.expectOne(sessionsUrl).flush(session([0]))
      await settle()
      httpTestingController.expectNone(chunkUrl(0))
      httpTestingController.expectOne(chunkUrl(1)).flush({ index: 1 })
      httpTestingController.expectOne(chunkUrl(2)).flush({ index: 2 })
      await settle()
      httpTestingController.expectOne(completeUrl).flush('task-9')
      await settle()
      expect(status.taskId).toEqual('task-9')
    })

    it('removes a cancelled upload from the server', async () => {
      uploadDocumentsService.uploadFile(bigFile())
      const [status] = websocketStatusService.getConsumerStatus()
      httpTestingController.expectOne(sessionsUrl).flush(session())
      await settle()
      httpTestingController.expectOne(chunkUrl(0))
      uploadDocumentsService.cancel(status)
      const request = httpTestingController.expectOne(
        `${sessionsUrl}${sessionId}/`
      )
      expect(request.request.method).toEqual('DELETE')
      request.flush(null)
      await settle()
      expect(websocketStatusService.getConsumerStatus()).toEqual([])
    })

    it('reports an interrupted upload after the retries run out', async () => {
      uploadDocumentsService.maxRetries = 1
      uploadDocumentsService.uploadFile(bigFile())
      httpTestingController.expectOne(sessionsUrl).flush(session([1, 2]))
      await settle()

      for (let attempt = 0; attempt < 2; attempt++) {
        httpTestingController
          .expectOne(chunkUrl(0))
          .flush(null, { status: 502, statusText: 'Bad Gateway' })
        await settle()
        await settle()
      }

      const [status] = websocketStatusService.getConsumerStatus(
        FileStatusPhase.FAILED
      )
      // Chunks 1 and 2 (6 of 10 bytes) were already on the server.
      expect(status.message).toContain('60%')
    })

    it('fails at once when the server refuses the file type', async () => {
      uploadDocumentsService.uploadFile(bigFile())
      httpTestingController.expectOne(sessionsUrl).flush(session())
      await settle()

      httpTestingController
        .expectOne(chunkUrl(0))
        .flush(
          { document: ['File type text/plain not supported'] },
          { status: 400, statusText: 'Bad Request' }
        )
      await settle()

      const [status] = websocketStatusService.getConsumerStatus(
        FileStatusPhase.FAILED
      )
      expect(status.message).toEqual(['File type text/plain not supported'])
      httpTestingController.expectNone(chunkUrl(1))
    })
  })
})
