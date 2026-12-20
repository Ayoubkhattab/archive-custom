import { TestBed } from '@angular/core/testing'
import { ActivatedRoute, convertToParamMap, Router } from '@angular/router'
import { BehaviorSubject, of, Subject, throwError } from 'rxjs'
import { DialogService } from 'src/app/services/dialog.service'
import { FolderActionsService } from 'src/app/services/folder-actions.service'
import { FolderPlacesService } from 'src/app/services/folder-places.service'
import { FolderUploadService } from 'src/app/services/folder-upload.service'
import { PermissionsService } from 'src/app/services/permissions.service'
import { DocumentService } from 'src/app/services/rest/document.service'
import { FolderService } from 'src/app/services/rest/folder.service'
import { ToastService } from 'src/app/services/toast.service'
import { WebsocketStatusService } from 'src/app/services/websocket-status.service'
import { FOLDER_MESSAGES } from 'src/app/utils/folder-messages'
import { FoldersComponent } from './folders.component'

const plans = {
  id: 2,
  name: 'plans',
  parent: 1,
  total_documents: 2,
  total_folders: 1,
  child_count: 1,
  size: 10,
  user_can_change: true,
  path: [
    { id: 1, name: 'Project' },
    { id: 2, name: 'plans' },
  ],
}
const children = [
  { id: 3, name: 'old', size: 5, created: '2024', total_documents: 4 },
  { id: 4, name: 'Arabic عربي', size: 9, created: '2023', total_documents: 0 },
]

const settle = () => new Promise((resolve) => setTimeout(resolve))

describe('FoldersComponent', () => {
  let component: FoldersComponent
  let params: BehaviorSubject<any>
  let folderService: any
  let documentService: any
  let dialog: any
  let router: any
  let uploads: any
  let toast: any
  let actions: any

  beforeEach(async () => {
    params = new BehaviorSubject(convertToParamMap({ id: '2' }))
    folderService = {
      changed$: new Subject<void>(),
      get: jest.fn(() => of(plans)),
      children: jest.fn(() => of({ results: children, has_more: false })),
      search: jest.fn(() => of({ results: [] })),
      paths: jest.fn(() => of({ 3: [...plans.path, { id: 3, name: 'old' }] })),
      create: jest.fn(() => of({})),
      update: jest.fn(() => of({})),
      delete: jest.fn(() => of({})),
    }
    documentService = {
      listFiltered: jest.fn(() =>
        of({
          count: 2,
          results: [
            { id: 7, title: 'site', folder: 3 },
            { id: 8, title: 'map', folder: 2 },
          ],
        })
      ),
      bulkEdit: jest.fn(() => of({})),
      patch: jest.fn(() => of({})),
      getThumbUrl: (id: number) => `thumb/${id}`,
      getDownloadUrl: (id: number) => `download/${id}`,
    }
    dialog = { prompt: jest.fn(), confirm: jest.fn() }
    router = { navigate: jest.fn() }
    uploads = { open: jest.fn() }
    toast = { show: jest.fn(), showError: jest.fn(), showInfo: jest.fn() }
    actions = {
      done$: new Subject<void>(),
      move: jest.fn(() => Promise.resolve(true)),
      moveTo: jest.fn(() => Promise.resolve(true)),
      copyTo: jest.fn(() => Promise.resolve(true)),
    }
    TestBed.configureTestingModule({
      providers: [
        { provide: FolderService, useValue: folderService },
        { provide: DocumentService, useValue: documentService },
        { provide: DialogService, useValue: dialog },
        { provide: Router, useValue: router },
        { provide: FolderUploadService, useValue: uploads },
        { provide: FolderActionsService, useValue: actions },
        { provide: ToastService, useValue: toast },
        {
          provide: FolderPlacesService,
          useValue: {
            pinned: [],
            visited: jest.fn(),
            resolve: (_: any, done: any) => done([]),
          },
        },
        {
          provide: WebsocketStatusService,
          useValue: { onDocumentConsumptionFinished: () => new Subject() },
        },
        {
          provide: PermissionsService,
          useValue: { currentUserCan: () => true },
        },
        { provide: ActivatedRoute, useValue: { paramMap: params } },
      ],
    })
    // Constructed directly: rendering specs cannot run in this environment.
    component = TestBed.runInInjectionContext(() => new FoldersComponent())
    component.ngOnInit()
    await settle()
  })

  afterEach(() => component.ngOnDestroy())

  const lastQuery = () => documentService.listFiltered.mock.calls.at(-1)

  it('should open the folder of the address', () => {
    expect(component.title).toEqual('plans')
    expect(component.path.map((step) => step.name)).toEqual([
      'Project',
      'plans',
    ])
    expect(component.folders.map((folder) => folder.id)).toEqual([4, 3])
    expect(lastQuery()).toEqual([
      1,
      50,
      'title',
      false,
      [],
      { folder__id: 2, truncate_content: true },
    ])
  })

  it('should list only folders at the top level', () => {
    documentService.listFiltered.mockClear()
    params.next(convertToParamMap({}))
    expect(component.current).toBeUndefined()
    expect(component.documents).toEqual([])
    expect(documentService.listFiltered).not.toHaveBeenCalled()
  })

  it('should say when a folder does not exist', () => {
    folderService.get.mockReturnValue(throwError(() => ({ status: 404 })))
    params.next(convertToParamMap({ id: '99' }))
    expect(component.missing).toBe(true)
    expect(toast.showError).not.toHaveBeenCalled()
  })

  it('should sort folders and documents alike', () => {
    component.setSort('size')
    expect(component.folders.map((folder) => folder.size)).toEqual([9, 5])
    expect(lastQuery().slice(2, 4)).toEqual(['size', true])
    component.setSort('size')
    expect(component.folders.map((folder) => folder.size)).toEqual([5, 9])
    component.setFileType('pdf')
    expect(lastQuery()[5]).toMatchObject({ file_type: 'pdf' })
  })

  it('should search here or everywhere and show where things are', async () => {
    component.onQuery(' site ')
    component['search']()
    await settle()
    expect(lastQuery()[5]).toMatchObject({
      folder__id__tree: 2,
      title__icontains: 'site',
    })
    expect(folderService.search).toHaveBeenCalledWith('site', 2)
    expect(component.documentPath(component.documents[0])).toContain('old')

    component.setSearchHere(false)
    expect(lastQuery()[5]).not.toHaveProperty('folder__id__tree')
    expect(folderService.search).toHaveBeenLastCalledWith('site', null)
  })

  it('should select with shift and control', () => {
    const click = (key: string, keys = {}) =>
      component.onRowClick(
        { target: document.createElement('div'), ...keys } as any,
        key
      )
    expect(component.keys).toEqual(['f4', 'f3', 'd7', 'd8'])
    click('f3')
    click('d8', { shiftKey: true })
    expect([...component.selected]).toEqual(['f3', 'd7', 'd8'])
    click('d7', { ctrlKey: true })
    expect(component.selection).toEqual({ folders: [3], documents: [8] })
    click('d7')
    expect([...component.selected]).toEqual(['d7'])
    component.toggleAll()
    expect(component.allSelected).toBe(true)
    component.toggleAll()
    expect(component.selected.size).toEqual(0)
  })

  it('should move what is selected and say where it is now', async () => {
    component.selected.add('f3').add('d7')
    await component.move()
    expect(actions.moveTo).toHaveBeenCalledWith(
      { folders: [3], documents: [7] },
      {
        names: ['old', 'site'],
        source: ['Project', 'plans'],
        sourceId: 2,
      }
    )
    expect(component.selected.size).toEqual(0)
  })

  it('should know that the open folder is in the one above', async () => {
    await component.move('f2')
    expect(actions.moveTo.mock.calls[0][1]).toEqual({
      names: ['plans'],
      source: ['Project'],
      sourceId: 1,
    })
  })

  it('should drop on a folder of the path, but not where things are', async () => {
    const event = () =>
      ({ preventDefault: jest.fn(), stopPropagation: jest.fn() }) as any
    component.onDragStart(event(), 'd7')
    component.onDrop(event(), 2)
    expect(actions.move).not.toHaveBeenCalled()
    component.onDragStart(event(), 'd7')
    component.onDrop(event(), 1)
    await settle()
    expect(actions.move).toHaveBeenCalledWith(
      { folders: [], documents: [7] },
      1
    )
  })

  it('should rename in place', async () => {
    component.startRename('f3')
    expect(component.newName).toEqual('old')
    component.newName = 'a/b'
    await component.saveRename()
    expect(toast.showError).toHaveBeenCalledWith(
      FOLDER_MESSAGES['name_reserved_characters']
    )
    component.newName = ' new '
    await component.saveRename()
    expect(folderService.update).toHaveBeenCalledWith(3, { name: 'new' })
    // The field losing its focus afterwards saves nothing again.
    await component.saveRename()
    expect(folderService.update).toHaveBeenCalledTimes(1)

    component.startRename('d7')
    component.newName = 'a: b'
    await component.saveRename()
    expect(documentService.patch).toHaveBeenCalledWith({ id: 7, title: 'a: b' })
  })

  it('should listen to the keyboard, but not while something is typed', () => {
    const remove = jest.spyOn(component, 'deleteSelected').mockResolvedValue()
    const press = (key: string, type: string) => {
      const target = document.createElement('input')
      target.type = type
      component.onKeydown({ key, target, preventDefault: jest.fn() } as any)
    }
    // The focus stays on the checkbox something was selected with.
    component.toggle('f3')
    press('F2', 'checkbox')
    expect(component.renaming).toEqual('f3')
    component.cancelRename()
    press('Delete', 'text')
    expect(remove).not.toHaveBeenCalled()
    press('Delete', 'checkbox')
    expect(remove).toHaveBeenCalled()
    press('Escape', 'checkbox')
    expect(component.selected.size).toEqual(0)
  })

  it('should confirm with the current numbers and delete', async () => {
    // Files were processed into it after the page was loaded.
    folderService.get.mockReturnValue(of({ ...plans, total_documents: 7 }))
    dialog.confirm.mockResolvedValue(false)
    await component.delete(['f2'])
    const { message } = dialog.confirm.mock.calls[0][0]
    expect(message).toContain('7')
    expect(folderService.delete).not.toHaveBeenCalled()

    dialog.confirm.mockResolvedValue(true)
    await component.delete(['f2'])
    expect(folderService.delete).toHaveBeenCalledWith(2)
    // It was open: go to the one above.
    expect(router.navigate).toHaveBeenCalledWith(['/folders', 1])
  })

  it('should delete folders and documents together', async () => {
    folderService.get.mockReturnValue(of({ ...plans, id: 3 }))
    dialog.confirm.mockResolvedValue(true)
    component.selected.add('f3').add('d8')
    await component.deleteSelected()
    expect(folderService.delete).toHaveBeenCalledWith(3)
    expect(documentService.bulkEdit).toHaveBeenCalledWith([8], 'delete', {})
    expect(component.selected.size).toEqual(0)
  })

  it('should say that nothing was deleted when documents are protected', async () => {
    dialog.confirm.mockResolvedValue(true)
    folderService.delete.mockReturnValue(
      throwError(() => ({
        status: 403,
        error: { code: 'documents_not_deletable', undeletable_documents: 3 },
      }))
    )
    await component.delete(['f2'])
    expect(toast.showError.mock.calls[0][0]).toContain('3')
    expect(component.deleting).toBe(false)
  })

  it('should create a folder in the open one', async () => {
    dialog.prompt.mockResolvedValue('  New  ')
    await component.createFolder()
    expect(folderService.create).toHaveBeenCalledWith('New', 2)
    dialog.prompt.mockResolvedValue(null)
    await component.createFolder()
    expect(folderService.create).toHaveBeenCalledTimes(1)
  })

  it('should upload through the dialog, proposing the open folder', () => {
    const files = [new File(['x'], 'archive.zip'), new File(['y'], 'a.dwg')]
    const input = { files, value: 'x' }
    component.onFilesChosen({ target: input } as any)
    expect(uploads.open).toHaveBeenCalledWith(files, [], 2)
    expect(input.value).toEqual('')

    params.next(convertToParamMap({}))
    component.onFilesChosen({ target: { files } } as any)
    expect(uploads.open).toHaveBeenLastCalledWith(files, [], undefined)
  })

  it('should show the file type from the original name', () => {
    const extension = (original_file_name: string) =>
      component.fileExtension({ original_file_name } as any)
    expect(extension('Plan.dwg')).toEqual('DWG')
    expect(extension('README')).toEqual('')
  })
})
