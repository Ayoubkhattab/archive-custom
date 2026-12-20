import { fakeAsync, TestBed, tick } from '@angular/core/testing'
import { of, throwError } from 'rxjs'
import { FolderDestination } from 'src/app/data/folder-tree'
import { FolderPlacesService } from 'src/app/services/folder-places.service'
import { FolderService } from 'src/app/services/rest/folder.service'
import { FOLDER_MESSAGES } from 'src/app/utils/folder-messages'
import { FolderPickerComponent } from './folder-picker.component'

const contracts = [
  { id: 1, name: 'الوثائق' },
  { id: 2, name: 'العقود' },
]

describe('FolderPickerComponent', () => {
  let component: FolderPickerComponent
  let service: any
  let last: FolderDestination | null | undefined

  beforeEach(() => {
    service = {
      paths: jest.fn(() => of({ 2: contracts })),
      search: jest.fn(() => of({ results: [] })),
      resolvePath: jest.fn(),
      create: jest.fn(() => of({ id: 9, name: '2025' })),
    }
    TestBed.configureTestingModule({
      providers: [
        { provide: FolderService, useValue: service },
        {
          provide: FolderPlacesService,
          useValue: {
            pinned: [2],
            recent: [2],
            resolve: (ids: number[], done: any) =>
              done(ids.map((id) => ({ id, path: contracts }))),
          },
        },
      ],
    })
    component = TestBed.runInInjectionContext(() => new FolderPickerComponent())
    last = undefined
    component.destination.subscribe((value) => (last = value))
  })

  afterEach(() => component.ngOnDestroy())

  it('should have nothing chosen at first', () => {
    component.ngOnInit()
    expect(component.chosen).toBe(false)
    expect(last).toBeUndefined()
    // Pinned and recent, but each only once.
    expect(component.shortcuts).toHaveLength(1)
    expect(component.shortcuts[0].pinned).toBe(true)
  })

  it('should tell the whole path of the chosen folder', async () => {
    await component.choose(2)
    expect(last).toEqual({ id: 2, segments: [], path: ['الوثائق', 'العقود'] })
    await component.choose(null)
    expect(last).toEqual({ id: null, segments: [], path: [] })
  })

  it('should not choose a folder inside one that is moved', async () => {
    component.disabled = [1]
    await component.choose(2)
    expect(last).toBeUndefined()
    expect(component.error).toEqual(FOLDER_MESSAGES['into_itself'])
  })

  it('should search once the user stops typing', fakeAsync(() => {
    component.ngOnInit()
    component.onQuery('ع')
    tick(100)
    component.onQuery('عقود')
    tick(300)
    expect(service.search).toHaveBeenCalledTimes(1)
    expect(service.search).toHaveBeenCalledWith('عقود')
    expect(component.hits).toEqual([])
  }))

  it('should create the missing folders of a path only when told to', async () => {
    component.allowNew = true
    service.resolvePath.mockReturnValue(
      of({ segments: [...contracts, { id: null, name: '2024' }], missing: 1 })
    )
    component.typedPath = 'الوثائق > العقود > 2024'
    await component.followPath()
    // No destination yet: that would be creating it silently.
    expect(last).toBeNull()
    component.confirmMissing()
    expect(last).toEqual({
      id: 2,
      segments: ['2024'],
      path: ['الوثائق', 'العقود', '2024'],
    })
    expect(service.create).not.toHaveBeenCalled()
  })

  it('should refuse a path that does not exist where none can be created', async () => {
    service.resolvePath.mockReturnValue(
      of({ segments: [{ id: null, name: 'x' }], missing: 1 })
    )
    component.typedPath = 'x'
    await component.followPath()
    expect(component.error).toContain('x')
    expect(last).toBeUndefined()
  })

  it('should create a folder in the chosen one', async () => {
    await component.choose(2)
    component.startCreating()
    component.newName = 'a?b'
    await component.create()
    expect(component.error).toEqual(FOLDER_MESSAGES['name_reserved_characters'])
    component.newName = ' 2025 '
    await component.create()
    expect(service.create).toHaveBeenCalledWith('2025', 2)
    expect(last.id).toEqual(9)
    expect(last.path).toEqual(['الوثائق', 'العقود', '2025'])
  })

  it('should say why a folder could not be created', async () => {
    service.create.mockReturnValue(
      throwError(() => ({ status: 409, error: { code: 'name_conflict' } }))
    )
    component.startCreating()
    component.newName = 'x'
    await component.create()
    expect(component.error).toEqual(FOLDER_MESSAGES['name_conflict'])
    expect(component.creating).toBe(true)
  })
})
