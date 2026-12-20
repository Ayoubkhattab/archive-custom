import { TestBed } from '@angular/core/testing'
import { NgbActiveModal } from '@ng-bootstrap/ng-bootstrap'
import { of, throwError } from 'rxjs'
import { FolderPlacesService } from 'src/app/services/folder-places.service'
import { FolderImportService } from 'src/app/services/rest/folder-import.service'
import { PermissionsService } from 'src/app/services/permissions.service'
import { CorrespondentService } from 'src/app/services/rest/correspondent.service'
import { DocumentClassificationService } from 'src/app/services/rest/document-classification.service'
import { DocumentTypeService } from 'src/app/services/rest/document-type.service'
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
        {
          provide: PermissionsService,
          useValue: { currentUserCan: () => true },
        },
        {
          provide: DocumentTypeService,
          useValue: {
            listAll: () => of({ results: [{ id: 4, name: 'Contract' }] }),
          },
        },
        {
          provide: CorrespondentService,
          // One list that cannot be read does not spoil the others.
          useValue: { listAll: () => throwError(() => ({ status: 403 })) },
        },
        {
          provide: DocumentClassificationService,
          useValue: { listAll: () => of({ results: [] }) },
        },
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
    expect(imports.createFromUpload).toHaveBeenCalledWith(
      'session',
      { destination: 2, segments: ['2024'], create_segments: true },
      expect.anything()
    )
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

    const row = { id: 3, mapped_to: null, part: 0 } as any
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

  const folderOf = (count: number, path = 'Project/sub') =>
    Array.from({ length: count }, (_, i) => ({
      file: new File(['x'], `${i}.txt`),
      path,
    }))

  it('should split a large folder and confirm it once', async () => {
    let id = 0
    imports.createFromFolder.mockImplementation(() =>
      of(imported({ id: ++id, kind: 'folder' }))
    )
    imports.commit.mockImplementation((each: number) =>
      of(imported({ id: each, status: 'processing', uploads: [] }))
    )
    imports.get.mockImplementation((each: number) =>
      of(imported({ id: each, status: 'done', items: { done: 2 } }))
    )
    uploads.uploadImportedFolder.mockReturnValue({
      sent: Promise.resolve(),
      cancel: jest.fn(),
    })
    component.sources = [
      { kind: 'folder', name: 'Project', files: folderOf(12_000) },
    ]
    choose()
    await component.confirmDestination()
    const sizes = imports.createFromFolder.mock.calls.map(
      (call: any[]) => call[1].length
    )
    expect(sizes).toEqual([5000, 5000, 2000])
    expect(component.preview.summary.files).toBe(6)

    // An option holds for all parts.
    await component.setOption('on_conflict', 'skip')
    expect(imports.update.mock.calls.map((call: any[]) => call[0])).toEqual([
      1, 2, 3,
    ])

    await component.commit()
    expect(imports.commit.mock.calls.map((call: any[]) => call[0])).toEqual([
      1, 2, 3,
    ])
    expect(component.step).toEqual('finished')
    expect(component.count('done')).toBe(6)
    expect(component.reports).toEqual(['report/1', 'report/2', 'report/3'])

    // The last one first, see rollback().
    await component.rollback()
    expect(imports.rollback.mock.calls.map((call: any[]) => call[0])).toEqual([
      3, 2, 1,
    ])
  })

  it('should make smaller parts when the server allows less', async () => {
    imports.createFromFolder.mockImplementation((_: string, entries: any[]) =>
      entries.length > 40
        ? throwError(() => ({
            error: { code: 'import_too_many_files', max: 40 },
          }))
        : of(imported({ kind: 'folder' }))
    )
    component.sources = [
      { kind: 'folder', name: 'Project', files: folderOf(100) },
    ]
    choose()
    await component.confirmDestination()
    expect(component.parts).toHaveLength(3)
    expect(component.step).toEqual('preview')
  })

  it('should leave files of programs out unless they are wanted', async () => {
    component.sources = [
      {
        kind: 'folder',
        name: 'app',
        files: [
          ...folderOf(2, 'app'),
          ...folderOf(30, 'app/node_modules/x'),
          ...folderOf(5, 'app/.git'),
        ],
      },
    ]
    choose()
    await component.confirmDestination()
    expect(imports.createFromFolder.mock.calls[0][1]).toHaveLength(2)
    expect(component.leftOutCount).toBe(35)
    expect(component.leftOut[0]).toEqual({ name: 'node_modules', count: 30 })

    await component.setIncludePrograms(true)
    // The first preview is given up for one of all files.
    expect(imports.cancel).toHaveBeenCalledWith(5)
    const [, entries, , options] = imports.createFromFolder.mock.calls.at(-1)
    expect(entries).toHaveLength(37)
    expect(options).toMatchObject({ include_junk: true })
  })

  it('should say so when a folder holds nothing else', async () => {
    component.sources = [
      { kind: 'folder', name: 'x', files: folderOf(3, 'x/node_modules') },
    ]
    choose()
    await component.confirmDestination()
    expect(component.step).toEqual('destination')
    expect(component.error).toBeTruthy()
    expect(imports.createFromFolder).not.toHaveBeenCalled()
  })

  it('should classify a group of documents together', async () => {
    const files = folderOf(3, '')
    component.sources = [
      { kind: 'folder', loose: true, name: '3 files', files },
    ]
    component.ngOnInit()
    expect(component.documentTypes).toEqual([{ id: 4, name: 'Contract' }])
    component.metadata = {
      document_type: 4,
      correspondent: null,
      classification: null,
      tags: [1, 2],
    }
    expect(component.metadataText).toContain('Contract')
    choose()
    await component.confirmDestination()
    const [, entries, , options] = imports.createFromFolder.mock.calls[0]
    expect(entries[0]).toEqual({ path: '0.txt', size: 1 })
    // Straight into the chosen folder.
    expect(options).toMatchObject({
      keep_root: false,
      metadata: { document_type: 4, tags: [1, 2] },
    })
    expect(component.loose).toBe(true)
  })

  it('should classify what is in an archive as well', async () => {
    component.metadata.document_type = 4
    choose()
    await component.confirmDestination()
    expect(imports.createFromUpload.mock.calls[0][2]).toMatchObject({
      metadata: { document_type: 4 },
    })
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
