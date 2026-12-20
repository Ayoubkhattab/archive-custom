import { TestBed } from '@angular/core/testing'
import { NgbActiveModal } from '@ng-bootstrap/ng-bootstrap'
import { of, throwError } from 'rxjs'
import { FolderPlacesService } from 'src/app/services/folder-places.service'
import { FolderImportService } from 'src/app/services/rest/folder-import.service'
import { FolderService } from 'src/app/services/rest/folder.service'
import { UploadDocumentsService } from 'src/app/services/upload-documents.service'
import { FOLDER_MESSAGES } from 'src/app/utils/folder-messages'
import { FolderImportDialogComponent } from './folder-import-dialog.component'

const imported = (values = {}) => ({
  id: 5,
  kind: 'zip',
  status: 'ready',
  source_name: 'a.zip',
  destination: 2,
  created_folders: [],
  files_total: 2,
  files_done: 0,
  bytes_total: 0,
  bytes_done: 0,
  ...values,
})

describe('FolderImportDialogComponent', () => {
  let component: FolderImportDialogComponent
  let imports: any
  let uploads: any
  let folders: any
  let modal: any
  const zip = new File(['zip'], 'a.zip')

  beforeEach(() => {
    jest
      .spyOn(FolderImportDialogComponent.prototype as any, 'wait')
      .mockResolvedValue(undefined)
    imports = {
      createFromUpload: jest.fn(() => of(imported())),
      createFromFolder: jest.fn(() => of(imported({ kind: 'folder' }))),
      get: jest.fn(() => of(imported({ status: 'done', items: { done: 2 } }))),
      preview: jest.fn(() =>
        of({
          ...imported(),
          classification_path: ['العقود'],
          new_segments: [],
          summary: { files: 2, new_folders: 1, issues: { name_conflict: 1 } },
          folders: [{ path: ['a'], created: true, files: 2 }],
        })
      ),
      files: jest.fn(() => of({ count: 0, results: [] })),
      commit: jest.fn(() => of(imported({ status: 'processing' }))),
      cancel: jest.fn(() => of(imported({ status: 'cancelled' }))),
      update: jest.fn(() => of(imported())),
      resolve: jest.fn(() => of({ count: 1 })),
      rollback: jest.fn(() => of({})),
      reportUrl: (id: number) => `report/${id}`,
    }
    uploads = {
      uploadFile: jest.fn(),
      uploadImportedFolder: jest.fn(),
      uploadArchive: jest.fn(() => ({
        status: { getUploadFraction: () => 0.5 },
        session: Promise.resolve('session'),
        cancel: jest.fn(),
      })),
    }
    folders = {
      create: jest.fn((name: string) => of({ id: 8, name })),
      noteChange: jest.fn(),
    }
    modal = { close: jest.fn(), dismiss: jest.fn() }
    TestBed.configureTestingModule({
      providers: [
        { provide: FolderImportService, useValue: imports },
        { provide: UploadDocumentsService, useValue: uploads },
        { provide: FolderService, useValue: folders },
        { provide: FolderPlacesService, useValue: { visited: jest.fn() } },
        { provide: NgbActiveModal, useValue: modal },
      ],
    })
    component = TestBed.runInInjectionContext(
      () => new FolderImportDialogComponent()
    )
    component.sources = [{ kind: 'zip', file: zip }]
  })

  afterEach(() => jest.restoreAllMocks())

  const choose = (segments: string[] = []) =>
    (component.destination = { id: 2, segments, path: ['العقود', ...segments] })

  it('should send nothing without a destination', async () => {
    component.ngOnInit()
    await component.confirmDestination()
    expect(uploads.uploadArchive).not.toHaveBeenCalled()
    expect(component.step).toEqual('destination')
  })

  it('should show the preview before anything is imported', async () => {
    choose(['2024'])
    await component.confirmDestination()
    expect(imports.createFromUpload).toHaveBeenCalledWith('session', {
      destination: 2,
      segments: ['2024'],
      create_segments: true,
    })
    expect(component.step).toEqual('preview')
    expect(imports.commit).not.toHaveBeenCalled()
    expect(component.issues).toEqual([
      {
        code: 'name_conflict',
        count: 1,
        label: FOLDER_MESSAGES['name_conflict'],
      },
    ])
    expect(component.folders).toHaveLength(1)
  })

  it('should wait for the archive to be read', async () => {
    imports.createFromUpload.mockReturnValue(
      of(imported({ status: 'analyzing' }))
    )
    imports.get.mockReturnValueOnce(of(imported({ status: 'analyzing' })))
    imports.get.mockReturnValueOnce(of(imported()))
    choose()
    await component.confirmDestination()
    expect(imports.get).toHaveBeenCalledTimes(2)
    expect(component.step).toEqual('preview')
  })

  it('should import, follow and finish', async () => {
    choose()
    await component.confirmDestination()
    await component.commit()
    expect(component.step).toEqual('finished')
    expect(component.count('done')).toEqual(2)
    expect(folders.noteChange).toHaveBeenCalled()
    expect(component.hasNext).toBe(false)
  })

  it('should say why an archive was refused', async () => {
    imports.createFromUpload.mockReturnValue(
      of(imported({ status: 'failed', error_code: 'archive_damaged' }))
    )
    choose()
    await component.confirmDestination()
    expect(component.step).toEqual('finished')
    expect(imports.preview).not.toHaveBeenCalled()
  })

  it('should go back to the destination when it is gone', async () => {
    imports.createFromUpload.mockReturnValue(
      throwError(() => ({ error: { code: 'destination_not_found' } }))
    )
    choose()
    await component.confirmDestination()
    expect(component.step).toEqual('destination')
    expect(component.error).toEqual(FOLDER_MESSAGES['destination_not_found'])
  })

  it('should change the plan and show the new one', async () => {
    choose()
    await component.confirmDestination()
    await component.setOption('keep_root', false)
    expect(imports.update).toHaveBeenCalledWith(5, { keep_root: false })
    expect(imports.preview).toHaveBeenCalledTimes(2)

    const row = { id: 3, mapped_to: null } as any
    await component.resolve(row, 'overwrite')
    expect(imports.resolve).toHaveBeenLastCalledWith(5, [3], {
      resolution: 'overwrite',
    })
    await component.map(row, 'Letters > 2024')
    expect(imports.resolve).toHaveBeenLastCalledWith(5, [3], {
      mapped_to: ['Letters', '2024'],
    })
    await component.map(row, 'a:b')
    expect(component.error).toEqual(FOLDER_MESSAGES['name_reserved_characters'])
  })

  it('should send the files of a folder after it was confirmed', async () => {
    const files = [{ file: new File(['x'], 'x.txt'), path: 'Project/sub' }]
    component.sources = [{ kind: 'folder', name: 'Project', files }]
    const confirmed = imported({
      kind: 'folder',
      status: 'processing',
      uploads: [{ position: 0, import_item: 11 }],
    })
    imports.commit.mockReturnValue(of(confirmed))
    choose()
    await component.confirmDestination()
    expect(imports.createFromFolder.mock.calls[0][1]).toEqual([
      { path: 'Project/sub/x.txt', size: 1 },
    ])
    expect(uploads.uploadImportedFolder).not.toHaveBeenCalled()
    await component.commit()
    expect(uploads.uploadImportedFolder).toHaveBeenCalledWith(confirmed, files)
  })

  it('should upload ordinary files to the chosen folder', async () => {
    const file = new File(['x'], 'x.pdf')
    component.sources = []
    component.files = [file]
    choose(['2024'])
    await component.confirmDestination()
    expect(folders.create).toHaveBeenCalledWith('2024', 2)
    expect(uploads.uploadFile).toHaveBeenCalledWith(file, { folder: 8 })
    expect(modal.close).toHaveBeenCalled()
  })

  it('should give up the archive when closed before confirming', async () => {
    choose()
    await component.confirmDestination()
    component.ngOnDestroy()
    expect(imports.cancel).toHaveBeenCalledWith(5)
  })

  it('should go on when closed afterwards', async () => {
    choose()
    await component.confirmDestination()
    await component.commit()
    component.ngOnDestroy()
    expect(imports.cancel).not.toHaveBeenCalled()
  })
})
