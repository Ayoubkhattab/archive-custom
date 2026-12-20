import {
  Component,
  ElementRef,
  EventEmitter,
  inject,
  Input,
  OnDestroy,
  OnInit,
  Output,
  QueryList,
  ViewChildren,
} from '@angular/core'
import { NgxBootstrapIconsModule } from 'ngx-bootstrap-icons'
import { firstValueFrom, Subject } from 'rxjs'
import { debounceTime, takeUntil } from 'rxjs/operators'
import { FolderRow, FolderStep } from 'src/app/data/folder-tree'
import { FolderDragService } from 'src/app/services/folder-drag.service'
import { FolderPlacesService } from 'src/app/services/folder-places.service'
import { FolderService } from 'src/app/services/rest/folder.service'
import { SettingsService } from 'src/app/services/settings.service'

export interface TreeNode {
  row: FolderRow
  parent: TreeNode | null
  level: number
  /** Null until they are asked for. */
  children: TreeNode[] | null
  hasMore: boolean
  page: number
  loading: boolean
}

/** One line of the tree as it is drawn. */
export interface TreeLine {
  key: string
  /** Null for the line of the top level. */
  node: TreeNode | null
  level: number
  position: number
  /** -1 while there are more than have been read. */
  siblings: number
  kind: 'root' | 'folder' | 'more'
}

/**
 * The folder tree, read level by level as branches are opened. Used beside the
 * folder page and in the folder picker. One line can be focused at a time; the
 * arrow keys move between lines as the ARIA tree pattern describes.
 */
@Component({
  selector: 'pngx-folder-tree',
  templateUrl: './folder-tree.component.html',
  styleUrls: ['./folder-tree.component.scss'],
  imports: [NgxBootstrapIconsModule],
})
export class FolderTreeComponent implements OnInit, OnDestroy {
  private folderService = inject(FolderService)
  private places = inject(FolderPlacesService)
  private settings = inject(SettingsService)
  readonly drag = inject(FolderDragService)

  /** The chosen folder; null for the top level, undefined for none. */
  @Input() selected: number | null | undefined
  /** Folders that cannot be chosen, with everything below them. */
  @Input() disabled: number[] = []
  @Input() showCounts = true
  @Input() droppable = false
  /** Branches opened here are open again next time. */
  @Input() remember = false
  @Input() label = $localize`:@@folder.tree.label:Folders`
  @Input() rootLabel = $localize`:@@folder.root:All folders`

  @Output() choose = new EventEmitter<number | null>()
  @Output() dropped = new EventEmitter<number | null>()
  @Output() failed = new EventEmitter<any>()

  @ViewChildren('line') private lineElements?: QueryList<
    ElementRef<HTMLElement>
  >

  lines: TreeLine[] = []
  loading = true
  /** Which line the Tab key reaches. */
  focusKey = 'root'

  private roots: TreeNode[] = []
  private rootsHasMore = false
  private rootsPage = 1
  private opened = new Set<number>()
  private unsubscribe = new Subject<void>()
  private openTimer?: ReturnType<typeof setTimeout>
  private waitingOver?: string

  ngOnInit(): void {
    if (this.remember) this.opened = new Set(this.places.expanded)
    void this.reload()
    this.folderService.changed$
      .pipe(debounceTime(50), takeUntil(this.unsubscribe))
      .subscribe(() => void this.reload())
  }

  ngOnDestroy(): void {
    this.unsubscribe.next()
    this.unsubscribe.complete()
    clearTimeout(this.openTimer)
  }

  /** Reads the open branches again; what is open stays open. */
  async reload(): Promise<void> {
    try {
      const page = await firstValueFrom(this.folderService.children(null))
      const roots = page.results.map((row) => this.node(row, null))
      await this.fill(roots)
      this.roots = roots
      this.rootsHasMore = page.has_more
      this.rootsPage = 1
    } catch (error) {
      this.failed.emit(error)
    }
    this.loading = false
    this.draw()
  }

  /** Opens the branches down to a folder, such as the one of the address bar. */
  async reveal(path: FolderStep[]): Promise<void> {
    const closed = path
      .slice(0, -1)
      .map((step) => step.id)
      .filter((id) => !this.opened.has(id))
    closed.forEach((id) => this.setOpen(id, true))
    if (closed.length) await this.reload()
  }

  isOpen(node: TreeNode): boolean {
    return this.opened.has(node.row.id)
  }

  isDisabled(node: TreeNode | null): boolean {
    for (let at = node; at; at = at.parent) {
      if (this.disabled.includes(at.row.id)) return true
    }
    return false
  }

  isSelected(line: TreeLine): boolean {
    return line.kind !== 'more' && this.selected === this.idOf(line)
  }

  isDropTarget(line: TreeLine): boolean {
    return line.kind !== 'more' && this.drag.isTarget(this.idOf(line))
  }

  /** For aria-expanded; null where there is nothing to open. */
  expandedState(line: TreeLine): boolean | null {
    if (line.kind === 'root') return true
    if (line.kind === 'more' || !line.node.row.child_count) return null
    return this.isOpen(line.node)
  }

  pick(line: TreeLine): void {
    this.focusKey = line.key
    if (line.kind === 'more') {
      void this.loadMore(line.node)
      return
    }
    if (this.isDisabled(line.node)) return
    this.choose.emit(this.idOf(line))
  }

  async toggle(node: TreeNode, event?: Event): Promise<void> {
    if (!node.row.child_count) return
    event?.stopPropagation()
    const open = !this.isOpen(node)
    this.setOpen(node.row.id, open)
    if (open) await this.load(node)
    this.draw()
  }

  private idOf(line: TreeLine): number | null {
    return line.node?.row.id ?? null
  }

  // ── Keyboard ───────────────────────────────────────────────────────────────

  onKeydown(event: KeyboardEvent, index: number): void {
    const line = this.lines[index]
    const node = line.kind === 'folder' ? line.node : null
    // The arrow that points towards the subfolders opens, whichever side it is.
    const [inwards, outwards] = this.settings.isRtl
      ? ['ArrowLeft', 'ArrowRight']
      : ['ArrowRight', 'ArrowLeft']
    switch (event.key) {
      case 'ArrowDown':
        this.focus(index + 1)
        break
      case 'ArrowUp':
        this.focus(index - 1)
        break
      case 'Home':
        this.focus(0)
        break
      case 'End':
        this.focus(this.lines.length - 1)
        break
      case inwards:
        if (node?.row.child_count) {
          if (this.isOpen(node)) this.focus(index + 1)
          else void this.toggle(node)
        }
        break
      case outwards:
        if (node?.row.child_count && this.isOpen(node)) {
          void this.toggle(node)
        } else if (line.kind !== 'root') {
          const above = line.kind === 'more' ? line.node : line.node.parent
          this.focusOn(above ? `f${above.row.id}` : 'root')
        }
        break
      case 'Enter':
      case ' ':
        this.pick(line)
        break
      default:
        return
    }
    event.preventDefault()
    event.stopPropagation()
  }

  private focus(index: number): void {
    const line = this.lines[index]
    if (line) this.focusOn(line.key)
  }

  private focusOn(key: string): void {
    this.focusKey = key
    const index = this.lines.findIndex((line) => line.key === key)
    this.lineElements?.get(index)?.nativeElement.focus()
  }

  // ── Dropping onto a folder ─────────────────────────────────────────────────

  onDragOver(event: DragEvent, line: TreeLine): void {
    if (!this.droppable || line.kind === 'more') return
    const path = this.pathOf(line.node)
    if (!this.drag.over(event, this.idOf(line), path)) return
    // Waiting over a closed folder opens it.
    if (this.waitingOver === line.key) return
    clearTimeout(this.openTimer)
    this.waitingOver = line.key
    if (line.node && !this.isOpen(line.node)) {
      this.openTimer = setTimeout(() => void this.toggle(line.node), 700)
    }
  }

  onDragLeave(): void {
    clearTimeout(this.openTimer)
    this.waitingOver = undefined
    this.drag.leave()
  }

  onDrop(event: DragEvent, line: TreeLine): void {
    clearTimeout(this.openTimer)
    this.waitingOver = undefined
    if (!this.droppable || line.kind === 'more') return
    const id = this.idOf(line)
    if (this.drag.accept(event, id, this.pathOf(line.node))) {
      this.dropped.emit(id)
    }
  }

  private pathOf(node: TreeNode | null): number[] {
    const ids: number[] = []
    for (let at = node; at; at = at.parent) ids.unshift(at.row.id)
    return ids
  }

  // ── Reading ────────────────────────────────────────────────────────────────

  private node(row: FolderRow, parent: TreeNode | null): TreeNode {
    return {
      row,
      parent,
      level: parent ? parent.level + 1 : 1,
      children: null,
      hasMore: false,
      page: 1,
      loading: false,
    }
  }

  private setOpen(id: number, open: boolean): void {
    if (open) this.opened.add(id)
    else this.opened.delete(id)
    if (this.remember) this.places.setExpanded(id, open)
  }

  private async load(node: TreeNode): Promise<void> {
    if (node.children) return
    node.loading = true
    try {
      const page = await firstValueFrom(
        this.folderService.children(node.row.id)
      )
      node.children = page.results.map((row) => this.node(row, node))
      node.hasMore = page.has_more
      node.page = 1
      await this.fill(node.children)
    } catch (error) {
      this.setOpen(node.row.id, false)
      this.failed.emit(error)
    }
    node.loading = false
  }

  /** Reads the branches among these that are open. */
  private async fill(nodes: TreeNode[]): Promise<void> {
    await Promise.all(
      nodes
        .filter((node) => this.isOpen(node) && node.row.child_count)
        .map((node) => this.load(node))
    )
  }

  private async loadMore(node: TreeNode | null): Promise<void> {
    const next = (node ? node.page : this.rootsPage) + 1
    try {
      const page = await firstValueFrom(
        this.folderService.children(node?.row.id ?? null, next)
      )
      const more = page.results.map((row) => this.node(row, node))
      await this.fill(more)
      if (node) {
        node.children = [...node.children, ...more]
        node.hasMore = page.has_more
        node.page = next
      } else {
        this.roots = [...this.roots, ...more]
        this.rootsHasMore = page.has_more
        this.rootsPage = next
      }
      if (more.length) this.focusKey = `f${more[0].row.id}`
    } catch (error) {
      this.failed.emit(error)
    }
    this.draw()
  }

  private draw(): void {
    const lines: TreeLine[] = [
      {
        key: 'root',
        node: null,
        level: 1,
        position: 1,
        siblings: 1,
        kind: 'root',
      },
    ]
    const add = (
      nodes: TreeNode[],
      parent: TreeNode | null,
      hasMore: boolean
    ) => {
      nodes.forEach((node, i) => {
        lines.push({
          key: `f${node.row.id}`,
          node,
          level: node.level + 1,
          position: i + 1,
          siblings: hasMore ? -1 : nodes.length,
          kind: 'folder',
        })
        if (this.isOpen(node) && node.children) {
          add(node.children, node, node.hasMore)
        }
      })
      if (hasMore) {
        lines.push({
          key: `m${parent?.row.id ?? 'root'}`,
          node: parent,
          level: (parent?.level ?? 0) + 2,
          position: nodes.length + 1,
          siblings: -1,
          kind: 'more',
        })
      }
    }
    add(this.roots, null, this.rootsHasMore)
    this.lines = lines
    if (!lines.some((line) => line.key === this.focusKey)) {
      const chosen = `f${this.selected}`
      this.focusKey = lines.some((line) => line.key === chosen)
        ? chosen
        : 'root'
    }
  }
}
