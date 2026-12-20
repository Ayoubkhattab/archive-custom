import { TestBed } from '@angular/core/testing'
import { of, throwError } from 'rxjs'
import { FolderImportRunnerService } from './folder-import-runner.service'
import { FolderImportService } from './rest/folder-import.service'
import { FolderService } from './rest/folder.service'
import { UploadDocumentsService } from './upload-documents.service'

/** Waits until something has happened, however long it takes here. */
const until = async (happened: () => boolean) => {
  while (!happened()) await new Promise((resolve) => setTimeout(resolve, 1))
}
const settle = () => new Promise((resolve) => setTimeout(resolve, 5))

describe('FolderImportRunnerService', () => {
  let runner: FolderImportRunnerService
  let imports: any
  let uploads: any
  let log: string[]
  let finish: Record<number, () => void>
  const parts = (count: number) =>
    Array.from({ length: count }, (_, i) => ({ id: i, status: 'ready' }) as any)
  const files = (count: number) => Array.from({ length: count }, () => [])

  beforeEach(() => {
    log = []
    finish = {}
    imports = {
      commit: jest.fn((id: number) => {
        log.push(`commit ${id}`)
        return of({ id, status: 'processing' })
      }),
      cancel: jest.fn((id: number) => {
        log.push(`cancel ${id}`)
        return of({ id, status: 'cancelled' })
      }),
    }
    uploads = {
      uploadImportedFolder: jest.fn(({ id }) => {
        log.push(`send ${id}`)
        return {
          sent: new Promise<void>((resolve) => (finish[id] = resolve)),
          cancel: () => {
            log.push(`stop sending ${id}`)
            finish[id]()
          },
        }
      }),
    }
    TestBed.configureTestingModule({
      providers: [
        { provide: FolderImportService, useValue: imports },
        { provide: UploadDocumentsService, useValue: uploads },
        { provide: FolderService, useValue: { noteChange: jest.fn() } },
      ],
    })
    runner = TestBed.inject(FolderImportRunnerService)
    runner.retryMs = 0
  })

  it('should send one part after the other', async () => {
    const run = await runner.start(parts(3), files(3))
    await settle()
    expect(log).toEqual(['commit 0', 'send 0'])
    finish[0]()
    await settle()
    expect(log.slice(2)).toEqual(['commit 1', 'send 1'])
    finish[1]()
    await settle()
    finish[2]()
    await settle()
    expect(run.over).toBe(true)
    expect(log).toHaveLength(6)
  })

  it('should tell at once when the first part is refused', async () => {
    const refusal = { status: 404, error: { code: 'destination_not_found' } }
    imports.commit.mockReturnValue(throwError(() => refusal))
    await expect(runner.start(parts(2), files(2))).rejects.toBe(refusal)
    expect(uploads.uploadImportedFolder).not.toHaveBeenCalled()
  })

  it('should pass over parts in which there is nothing to do', async () => {
    const commit = imports.commit.getMockImplementation()
    imports.commit.mockImplementation((id: number) =>
      id < 2
        ? throwError(() => ({ error: { code: 'import_nothing_to_do' } }))
        : commit(id)
    )
    const run = await runner.start(parts(3), files(3))
    await settle()
    expect(log).toEqual(['cancel 0', 'cancel 1', 'commit 2', 'send 2'])
    expect(run.at).toBe(2)
  })

  it('should try again when the connection was lost between two parts', async () => {
    const run = await runner.start(parts(2), files(2))
    const commit = imports.commit.getMockImplementation()
    let failures = 2
    imports.commit.mockImplementation((id: number) =>
      failures-- > 0 ? throwError(() => ({ status: 0 })) : commit(id)
    )
    finish[0]()
    await until(() => log.includes('send 1') || !!run.error)
    expect(run.error).toBeNull()
    // Not only tried once.
    expect(imports.commit).toHaveBeenCalledTimes(4)
  })

  it('should keep what is done when a later part cannot be begun', async () => {
    const run = await runner.start(parts(3), files(3))
    const refusal = { status: 404, error: { code: 'destination_not_found' } }
    imports.commit.mockReturnValue(throwError(() => refusal))
    finish[0]()
    await settle()
    expect(run.error).toBe(refusal)
    expect(run.over).toBe(true)
    expect(imports.cancel).not.toHaveBeenCalled()
  })

  it('should stop sending and begin no further part', async () => {
    const run = await runner.start(parts(3), files(3))
    await runner.stop(run)
    await settle()
    expect(log).toEqual([
      'commit 0',
      'send 0',
      'stop sending 0',
      'cancel 0',
      'cancel 1',
      'cancel 2',
    ])
  })

  it('should warn before the page is left meanwhile', async () => {
    const add = jest.spyOn(window, 'addEventListener')
    const remove = jest.spyOn(window, 'removeEventListener')
    await runner.start(parts(1), files(1))
    expect(add).toHaveBeenCalledWith('beforeunload', expect.anything())
    finish[0]()
    await settle()
    expect(remove).toHaveBeenCalledWith('beforeunload', expect.anything())
  })
})
