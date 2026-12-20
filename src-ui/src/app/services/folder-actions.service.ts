import { inject, Injectable } from '@angular/core'
import { NgbModal } from '@ng-bootstrap/ng-bootstrap'
import { firstValueFrom, Subject } from 'rxjs'
import { FolderConflictDialogComponent } from '../components/folders/folder-conflict-dialog/folder-conflict-dialog.component'
import { FolderMoveDialogComponent } from '../components/folders/folder-move-dialog/folder-move-dialog.component'
import {
  ConflictPolicy,
  FolderDestination,
  FolderOperation,
  FolderSelection,
  MoveResult,
} from '../data/folder-tree'
import { FOLDER_MESSAGES, folderErrorMessage } from '../utils/folder-messages'
import { FolderPlacesService } from './folder-places.service'
import { FolderService } from './rest/folder.service'
import { ToastService } from './toast.service'

/** What is known about the things to move, for showing it. */
export interface SelectionInfo {
  names?: string[]
  /** Where they are now, if all are in the same place. */
  source?: string[]
  sourceId?: number | null
}

const COPY_POLL_MS = 1000

/**
 * Moving, copying and undoing, with the questions and messages around it. The
 * context menu, dragging, the bulk bar and the document list all use this.
 */
@Injectable({ providedIn: 'root' })
export class FolderActionsService {
  private folderService = inject(FolderService)
  private places = inject(FolderPlacesService)
  private toasts = inject(ToastService)
  private modals = inject(NgbModal)

  private done = new Subject<void>()
  /** After documents or folders were moved, copied or put back. */
  readonly done$ = this.done.asObservable()

  /** Asks where to, and moves. */
  async moveTo(
    selection: FolderSelection,
    info: SelectionInfo = {}
  ): Promise<boolean> {
    const destination = await this.ask('move', selection, info)
    return destination ? this.move(selection, destination.id) : false
  }

  async copyTo(
    selection: FolderSelection,
    info: SelectionInfo = {}
  ): Promise<boolean> {
    const destination = await this.ask('copy', selection, info)
    return destination ? this.copy(selection, destination.id) : false
  }

  private async ask(
    mode: 'move' | 'copy',
    selection: FolderSelection,
    info: SelectionInfo
  ): Promise<FolderDestination | null> {
    const modal = this.modals.open(FolderMoveDialogComponent, {
      size: 'lg',
      backdrop: 'static',
      ariaLabelledBy: 'folder-move-title',
    })
    Object.assign(modal.componentInstance, {
      mode,
      selection,
      names: info.names ?? [],
      source: info.source,
      sourceId: info.sourceId,
    })
    return modal.result.catch(() => null)
  }

  /** Moves to a known folder, as when something is dropped on it. */
  async move(
    selection: FolderSelection,
    destination: number | null
  ): Promise<boolean> {
    try {
      const result = await this.tryMove(selection, destination)
      if (!result) return false
      if (destination !== null) this.places.visited(destination)
      this.report(result)
      this.done.next()
      return result.moved + result.merged > 0
    } catch (error) {
      this.toasts.showError(folderErrorMessage(error), error)
      return false
    }
  }

  private async tryMove(
    selection: FolderSelection,
    destination: number | null
  ): Promise<MoveResult | null> {
    try {
      return await firstValueFrom(
        this.folderService.move(selection, destination)
      )
    } catch (error) {
      if (error?.error?.code !== 'name_conflict') throw error
      const policy = await this.askAboutConflicts(error.error)
      if (!policy) return null
      return firstValueFrom(
        this.folderService.move(selection, destination, policy)
      )
    }
  }

  private askAboutConflicts(refusal: any): Promise<ConflictPolicy | null> {
    const modal = this.modals.open(FolderConflictDialogComponent, {
      backdrop: 'static',
      ariaLabelledBy: 'folder-conflict-title',
    })
    modal.componentInstance.conflicts = refusal.conflicts
    modal.componentInstance.count = refusal.conflict_count
    return modal.result.catch(() => null)
  }

  /** "Moved: 3, skipped: 1", with the reasons, and a way back. */
  describe(result: MoveResult): string {
    const parts = [$localize`:@@folder.result.moved:Moved: ${result.moved}`]
    if (result.renamed)
      parts.push($localize`:@@folder.result.renamed:Renamed: ${result.renamed}`)
    if (result.merged)
      parts.push(
        $localize`:@@folder.result.merged:Merged folders: ${result.merged}`
      )
    if (result.overwritten)
      parts.push(
        $localize`:@@folder.result.overwritten:Replaced: ${result.overwritten}`
      )
    if (result.skipped_count)
      parts.push(
        $localize`:@@folder.result.skipped:Skipped: ${result.skipped_count}`
      )
    if (result.failed_count)
      parts.push(
        $localize`:@@folder.result.failed:Not moved: ${result.failed_count}`
      )
    const reasons = new Set(
      [...result.failed, ...result.skipped].map(
        ({ code }) => FOLDER_MESSAGES[code] ?? code
      )
    )
    return [parts.join(' · '), ...reasons].join(' — ')
  }

  private report(result: MoveResult): void {
    this.toasts.show({
      content: this.describe(result),
      delay: 12000,
      classname: result.failed_count ? 'error' : undefined,
      ...(result.operation
        ? {
            actionName: $localize`:@@folder.undo:Undo`,
            action: () => void this.undo(result.operation),
          }
        : {}),
    })
  }

  async undo(operation: number): Promise<void> {
    try {
      const result = await firstValueFrom(this.folderService.undo(operation))
      this.toasts.showInfo(
        result.failed.length
          ? $localize`:@@folder.undone.partly:Put back: ${result.restored}. Changed in the meantime and left as they are: ${result.failed.length}`
          : $localize`:@@folder.undone:Put back.`
      )
      this.done.next()
    } catch (error) {
      this.toasts.showError(folderErrorMessage(error), error)
    }
  }

  async copy(
    selection: FolderSelection,
    destination: number | null
  ): Promise<boolean> {
    try {
      let operation = await firstValueFrom(
        this.folderService.copy(selection, destination)
      )
      this.toasts.showInfo(
        $localize`:@@folder.copy.started:Copying. You can go on working meanwhile.`
      )
      operation = await this.follow(operation)
      this.folderService.noteChange()
      this.done.next()
      const failed = operation.summary.failed?.length ?? 0
      if (operation.status === 'failed' || failed) {
        this.toasts.showError(
          failed
            ? $localize`:@@folder.copy.partly:Not copied: ${failed} of ${operation.summary.total}`
            : folderErrorMessage({ error: operation.summary })
        )
        return false
      }
      this.toasts.showInfo(
        $localize`:@@folder.copy.done:Copied. Documents: ${operation.summary.total}`
      )
      return true
    } catch (error) {
      this.toasts.showError(folderErrorMessage(error), error)
      return false
    }
  }

  private async follow(operation: FolderOperation): Promise<FolderOperation> {
    while (operation.status === 'running') {
      await new Promise((resolve) => setTimeout(resolve, COPY_POLL_MS))
      operation = await firstValueFrom(
        this.folderService.operation(operation.id)
      )
    }
    return operation
  }
}
