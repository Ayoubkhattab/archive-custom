import { Injectable } from '@angular/core'
import { FolderSelection } from '../data/folder-tree'

const TYPE = 'application/x-pngx-folder-items'

/**
 * Dragging folders and documents onto folders. A drag tells its data only when
 * it is dropped, so what is being dragged is kept here, to show beforehand
 * whether it may be dropped somewhere.
 */
@Injectable({ providedIn: 'root' })
export class FolderDragService {
  selection: FolderSelection | null = null
  /** The folder the pointer is over; undefined for none. */
  target: number | null | undefined
  /** Where the dragged things are now; undefined if in different places. */
  private from: number | null | undefined

  start(
    event: DragEvent,
    selection: FolderSelection,
    from: number | null | undefined
  ): void {
    this.selection = selection
    this.from = from
    event.dataTransfer?.setData(TYPE, '1')
    if (event.dataTransfer) event.dataTransfer.effectAllowed = 'move'
  }

  end(): void {
    this.selection = null
    this.target = undefined
  }

  /** @param path ids from the top level down to the folder. */
  canDrop(id: number | null, path: number[]): boolean {
    return (
      !!this.selection &&
      id !== this.from &&
      // Not into itself, nor into anything below it.
      !this.selection.folders.some((folder) => path.includes(folder))
    )
  }

  over(event: DragEvent, id: number | null, path: number[]): boolean {
    if (!this.canDrop(id, path)) return false
    event.preventDefault()
    event.stopPropagation()
    if (event.dataTransfer) event.dataTransfer.dropEffect = 'move'
    this.target = id
    return true
  }

  leave(): void {
    this.target = undefined
  }

  accept(event: DragEvent, id: number | null, path: number[]): boolean {
    this.target = undefined
    if (!this.canDrop(id, path)) return false
    event.preventDefault()
    event.stopPropagation()
    return true
  }

  isTarget(id: number | null): boolean {
    return !!this.selection && this.target === id
  }
}
