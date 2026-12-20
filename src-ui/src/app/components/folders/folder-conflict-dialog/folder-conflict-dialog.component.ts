import { Component, inject } from '@angular/core'
import { FormsModule } from '@angular/forms'
import { NgbActiveModal } from '@ng-bootstrap/ng-bootstrap'
import { ConflictPolicy, MoveProblem } from 'src/app/data/folder-tree'
import {
  CONFLICT_LABELS,
  CONFLICT_POLICIES,
} from 'src/app/utils/folder-messages'

/** Asks once what to do with all names that are taken at the destination. */
@Component({
  selector: 'pngx-folder-conflict-dialog',
  templateUrl: './folder-conflict-dialog.component.html',
  imports: [FormsModule],
})
export class FolderConflictDialogComponent {
  readonly activeModal = inject(NgbActiveModal)

  conflicts: MoveProblem[] = []
  count = 0
  destination = ''
  /** Loses nothing, so it is what happens if one just confirms. */
  policy: ConflictPolicy = 'rename'

  readonly policies = CONFLICT_POLICIES
  readonly labels = CONFLICT_LABELS
  readonly hints: Record<ConflictPolicy, string> = {
    rename: $localize`:@@folder.conflict.rename.hint:The moved one gets a number, such as “Report (2)”.`,
    keep_both: $localize`:@@folder.conflict.keepBoth.hint:Documents may have the same name. Folders get a number.`,
    overwrite: $localize`:@@folder.conflict.overwrite.hint:The documents there go to the trash. Folders are merged.`,
    skip: $localize`:@@folder.conflict.skip.hint:What has a taken name stays where it is.`,
  }

  get more(): number {
    return this.count - this.conflicts.slice(0, 8).length
  }
}
