import { TestBed } from '@angular/core/testing'
import { NgbModal } from '@ng-bootstrap/ng-bootstrap'
import { of, throwError } from 'rxjs'
import { MoveResult } from '../data/folder-tree'
import { FOLDER_MESSAGES } from '../utils/folder-messages'
import { FolderActionsService } from './folder-actions.service'
import { FolderPlacesService } from './folder-places.service'
import { FolderService } from './rest/folder.service'
import { ToastService } from './toast.service'

const result = (values: Partial<MoveResult> = {}): MoveResult => ({
  operation: 5,
  moved: 1,
  renamed: 0,
  merged: 0,
  overwritten: 0,
  skipped_count: 0,
  failed_count: 0,
  skipped: [],
  failed: [],
  ...values,
})

describe('FolderActionsService', () => {
  let service: FolderActionsService
  let folders: any
  let toasts: any
  let modal: any
  const selection = { folders: [1], documents: [2, 3] }

  beforeEach(() => {
    folders = {
      move: jest.fn(() => of(result())),
      undo: jest.fn(() => of({ restored: 1, failed: [] })),
      copy: jest.fn(),
      operation: jest.fn(),
      noteChange: jest.fn(),
    }
    toasts = { show: jest.fn(), showInfo: jest.fn(), showError: jest.fn() }
    modal = { componentInstance: {}, result: Promise.resolve('skip') }
    TestBed.configureTestingModule({
      providers: [
        { provide: FolderService, useValue: folders },
        { provide: ToastService, useValue: toasts },
        { provide: FolderPlacesService, useValue: { visited: jest.fn() } },
        { provide: NgbModal, useValue: { open: jest.fn(() => modal) } },
      ],
    })
    service = TestBed.inject(FolderActionsService)
  })

  it('should move and offer to undo', async () => {
    expect(await service.move(selection, 7)).toBe(true)
    expect(folders.move).toHaveBeenCalledWith(selection, 7)
    const toast = toasts.show.mock.calls[0][0]
    expect(toast.actionName).toBeTruthy()
    toast.action()
    expect(folders.undo).toHaveBeenCalledWith(5)
  })

  it('should ask once about all conflicts', async () => {
    folders.move.mockReturnValueOnce(
      throwError(() => ({
        status: 409,
        error: {
          code: 'name_conflict',
          conflicts: [{ type: 'document', id: 2, name: 'a.pdf' }],
          conflict_count: 4,
        },
      }))
    )
    await service.move(selection, 7)
    expect(modal.componentInstance.count).toEqual(4)
    expect(folders.move).toHaveBeenLastCalledWith(selection, 7, 'skip')
  })

  it('should move nothing when the question is dismissed', async () => {
    modal.result = Promise.reject(new Error('dismissed'))
    folders.move.mockReturnValue(
      throwError(() => ({ error: { code: 'name_conflict', conflicts: [] } }))
    )
    expect(await service.move(selection, 7)).toBe(false)
    expect(folders.move).toHaveBeenCalledTimes(1)
    expect(toasts.show).not.toHaveBeenCalled()
  })

  it('should say what was left out and why', () => {
    const text = service.describe(
      result({
        moved: 2,
        failed_count: 2,
        failed: [
          { type: 'folder', id: 1, code: 'into_itself' },
          { type: 'folder', id: 2, code: 'into_itself' },
        ],
      })
    )
    expect(text).toContain('2')
    // Each reason once.
    expect(text.split(FOLDER_MESSAGES['into_itself'])).toHaveLength(2)
  })

  it('should say why nothing could be moved', async () => {
    folders.move.mockReturnValue(
      throwError(() => ({ error: { code: 'destination_not_found' } }))
    )
    expect(await service.move(selection, 7)).toBe(false)
    expect(toasts.showError.mock.calls[0][0]).toEqual(
      FOLDER_MESSAGES['destination_not_found']
    )
  })

  it('should follow a copy to its end', async () => {
    jest.useFakeTimers()
    const operation = { id: 3, status: 'running', summary: { total: 2 } }
    folders.copy.mockReturnValue(of(operation))
    folders.operation
      .mockReturnValueOnce(of(operation))
      .mockReturnValueOnce(
        of({ ...operation, status: 'done', summary: { total: 2, failed: [] } })
      )
    let done: boolean
    service.copy(selection, 7).then((value) => (done = value))
    await jest.advanceTimersByTimeAsync(1000)
    expect(done).toBeUndefined()
    await jest.advanceTimersByTimeAsync(1000)
    expect(done).toBe(true)
    expect(folders.noteChange).toHaveBeenCalled()
    jest.useRealTimers()
  })
})
