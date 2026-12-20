import { TestBed } from '@angular/core/testing'
import { of, Subject, throwError } from 'rxjs'
import { FolderRow } from 'src/app/data/folder-tree'
import { FolderDragService } from 'src/app/services/folder-drag.service'
import { FolderPlacesService } from 'src/app/services/folder-places.service'
import { FolderService } from 'src/app/services/rest/folder.service'
import { SettingsService } from 'src/app/services/settings.service'
import { FolderTreeComponent } from './folder-tree.component'

const row = (id: number, name: string, parent: number | null, children = 0) =>
  ({ id, name, parent, child_count: children }) as FolderRow

const levels: Record<string, FolderRow[]> = {
  null: [row(1, 'Project', null, 1), row(4, 'Archive', null)],
  1: [row(2, 'plans', 1, 1)],
  2: [row(3, 'old', 2)],
}

const settle = () => new Promise((resolve) => setTimeout(resolve))

describe('FolderTreeComponent', () => {
  let component: FolderTreeComponent
  let service: any
  let settings: any
  let places: any
  let drag: FolderDragService

  beforeEach(async () => {
    service = {
      changed$: new Subject<void>(),
      children: jest.fn((parent: number | null) =>
        of({
          results: levels[`${parent}`] ?? [],
          has_more: false,
          count: 0,
          parent,
        })
      ),
    }
    settings = { isRtl: false }
    places = { expanded: new Set<number>(), setExpanded: jest.fn() }
    TestBed.configureTestingModule({
      providers: [
        { provide: FolderService, useValue: service },
        { provide: SettingsService, useValue: settings },
        { provide: FolderPlacesService, useValue: places },
      ],
    })
    drag = TestBed.inject(FolderDragService)
    component = TestBed.runInInjectionContext(() => new FolderTreeComponent())
    component.ngOnInit()
    await settle()
  })

  afterEach(() => component.ngOnDestroy())

  const names = () =>
    component.lines.map((line) => line.node?.row.name ?? line.kind)
  const line = (name: string) =>
    component.lines.findIndex((each) => each.node?.row.name === name)
  const press = async (key: string, name: string) => {
    const event = new KeyboardEvent('keydown', { key })
    component.onKeydown(event, line(name))
    await settle()
  }

  it('should read only the levels that are open', async () => {
    expect(names()).toEqual(['root', 'Project', 'Archive'])
    expect(service.children).toHaveBeenCalledTimes(1)
    await component.toggle(component.lines[1].node)
    expect(names()).toEqual(['root', 'Project', 'plans', 'Archive'])
    expect(service.children).toHaveBeenCalledTimes(2)
    // Closing and opening again reads nothing.
    await component.toggle(component.lines[1].node)
    await component.toggle(component.lines[1].node)
    expect(service.children).toHaveBeenCalledTimes(2)
  })

  it('should show the way to a folder', async () => {
    await component.reveal([
      { id: 1, name: 'Project' },
      { id: 2, name: 'plans' },
      { id: 3, name: 'old' },
    ])
    expect(names()).toEqual(['root', 'Project', 'plans', 'old', 'Archive'])
  })

  it('should tell assistive technology where a line is', async () => {
    await component.toggle(component.lines[1].node)
    const plans = component.lines[line('plans')]
    expect([plans.level, plans.position, plans.siblings]).toEqual([3, 1, 1])
    expect(component.expandedState(component.lines[1])).toBe(true)
    expect(component.expandedState(plans)).toBe(false)
    expect(component.expandedState(component.lines[line('Archive')])).toBeNull()
  })

  it('should be usable with the keyboard', async () => {
    await press('ArrowRight', 'Project')
    expect(names()).toContain('plans')
    await press('ArrowRight', 'Project')
    expect(component.focusKey).toEqual('f2')
    await press('ArrowLeft', 'plans')
    expect(component.focusKey).toEqual('f1')
    await press('ArrowLeft', 'Project')
    expect(names()).not.toContain('plans')
    await press('End', 'Project')
    expect(component.focusKey).toEqual('f4')
    const chosen = jest.fn()
    component.choose.subscribe(chosen)
    await press('Enter', 'Archive')
    expect(chosen).toHaveBeenCalledWith(4)
  })

  it('should mirror the arrow keys from right to left', async () => {
    settings.isRtl = true
    await press('ArrowRight', 'Project')
    expect(names()).not.toContain('plans')
    await press('ArrowLeft', 'Project')
    expect(names()).toContain('plans')
  })

  it('should not offer disabled folders or what is in them', async () => {
    component.disabled = [1]
    await component.toggle(component.lines[1].node)
    const chosen = jest.fn()
    component.choose.subscribe(chosen)
    component.pick(component.lines[line('Project')])
    component.pick(component.lines[line('plans')])
    expect(chosen).not.toHaveBeenCalled()
    component.pick(component.lines[0])
    expect(chosen).toHaveBeenCalledWith(null)
  })

  it('should read long levels in parts', async () => {
    service.children.mockImplementation((_: any, page = 1) =>
      of({ results: [row(page, `page ${page}`, null)], has_more: page < 2 })
    )
    await component.reload()
    expect(names()).toEqual(['root', 'page 1', 'more'])
    component.pick(component.lines[2])
    await settle()
    expect(names()).toEqual(['root', 'page 1', 'page 2'])
  })

  it('should accept drops, but not of a folder into itself', async () => {
    component.droppable = true
    await component.toggle(component.lines[1].node)
    const event = () =>
      ({
        preventDefault: jest.fn(),
        stopPropagation: jest.fn(),
      }) as unknown as DragEvent
    const dropped = jest.fn()
    component.dropped.subscribe(dropped)

    drag.start(event(), { folders: [1], documents: [] }, null)
    for (const name of ['Project', 'plans']) {
      const over = event()
      component.onDragOver(over, component.lines[line(name)])
      expect(over.preventDefault).not.toHaveBeenCalled()
      component.onDrop(event(), component.lines[line(name)])
    }
    expect(dropped).not.toHaveBeenCalled()

    const archive = component.lines[line('Archive')]
    component.onDragOver(event(), archive)
    expect(component.isDropTarget(archive)).toBe(true)
    component.onDrop(event(), archive)
    expect(dropped).toHaveBeenCalledWith(4)
  })

  it('should close a branch that cannot be read', async () => {
    const failed = jest.fn()
    component.failed.subscribe(failed)
    service.children.mockReturnValue(throwError(() => new Error('offline')))
    await component.toggle(component.lines[1].node)
    expect(failed).toHaveBeenCalled()
    expect(component.isOpen(component.lines[1].node)).toBe(false)
  })
})
