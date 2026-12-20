import { Component, inject } from '@angular/core'
import { NgbActiveModal } from '@ng-bootstrap/ng-bootstrap'
import { NgxBootstrapIconsModule } from 'ngx-bootstrap-icons'
import { FolderDestination, FolderSelection } from 'src/app/data/folder-tree'
import { folderPathText } from 'src/app/utils/folder-names'
import { FolderPickerComponent } from '../folder-picker/folder-picker.component'

/** Choosing where folders and documents go. Closes with the destination. */
@Component({
  selector: 'pngx-folder-move-dialog',
  templateUrl: './folder-move-dialog.component.html',
  styleUrls: ['./folder-move-dialog.component.scss'],
  imports: [FolderPickerComponent, NgxBootstrapIconsModule],
})
export class FolderMoveDialogComponent {
  readonly activeModal = inject(NgbActiveModal)

  mode: 'move' | 'copy' = 'move'
  selection: FolderSelection = { folders: [], documents: [] }
  /** Names of what is moved, as far as they are known. */
  names: string[] = []
  /** Where it is now; undefined if in different places. */
  source?: string[]
  sourceId?: number | null

  destination: FolderDestination | null = null

  get count(): number {
    return this.selection.folders.length + this.selection.documents.length
  }

  get sourceText(): string {
    return this.source ? this.describe(this.source) : ''
  }

  get destinationText(): string {
    return this.destination ? this.describe(this.destination.path) : ''
  }

  /** Moving something to where it is would do nothing. */
  get unchanged(): boolean {
    return (
      this.mode === 'move' &&
      !!this.destination &&
      this.sourceId !== undefined &&
      this.destination.id === this.sourceId
    )
  }

  confirm(): void {
    if (this.destination && !this.unchanged) {
      this.activeModal.close(this.destination)
    }
  }

  private describe(path: string[]): string {
    return path.length
      ? folderPathText(path)
      : $localize`:@@folder.topLevel:Top level`
  }
}
