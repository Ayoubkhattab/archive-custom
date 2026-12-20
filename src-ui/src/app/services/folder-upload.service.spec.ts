import { TestBed } from '@angular/core/testing'
import { NgbModal } from '@ng-bootstrap/ng-bootstrap'
import { FolderUploadService } from './folder-upload.service'

describe('FolderUploadService', () => {
  let service: FolderUploadService
  let dialog: any
  const zip = new File(['z'], 'a.ZIP')
  const one = new File(['1'], '1.pdf')
  const two = new File(['2'], '2.pdf')

  beforeEach(() => {
    dialog = {}
    TestBed.configureTestingModule({
      providers: [
        {
          provide: NgbModal,
          useValue: {
            open: () => ({
              componentInstance: dialog,
              result: Promise.resolve(),
            }),
          },
        },
      ],
    })
    service = TestBed.inject(FolderUploadService)
  })

  it('should ask about groups and archives, not about one document', () => {
    expect(FolderUploadService.needsDialog([one])).toBe(false)
    expect(FolderUploadService.needsDialog([one, two])).toBe(true)
    expect(FolderUploadService.needsDialog([zip])).toBe(true)
  })

  it('should take documents as one group and archives one by one', () => {
    void service.open([one, zip, two], [])
    expect(dialog.sources).toHaveLength(2)
    expect(dialog.sources[0]).toMatchObject({
      loose: true,
      files: [
        { file: one, path: '' },
        { file: two, path: '' },
      ],
    })
    expect(dialog.sources[1]).toEqual({ kind: 'zip', file: zip })
    // Where an archive goes has to be chosen.
    expect(dialog.initial).toBeUndefined()
  })

  it('should propose a place for documents', () => {
    void service.open([one, two], [])
    expect(dialog.initial).toBeNull()
    void service.open([one, two], [], 7)
    expect(dialog.initial).toBe(7)
  })
})
