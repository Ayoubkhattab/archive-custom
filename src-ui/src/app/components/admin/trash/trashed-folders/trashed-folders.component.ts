import { Component, EventEmitter, inject, OnInit, Output } from '@angular/core'
import { Router } from '@angular/router'
import { NgbPaginationModule } from '@ng-bootstrap/ng-bootstrap'
import { NgxBootstrapIconsModule } from 'ngx-bootstrap-icons'
import { firstValueFrom } from 'rxjs'
import { TrashedFolder } from 'src/app/data/folder-tree'
import { CustomDatePipe } from 'src/app/pipes/custom-date.pipe'
import { DialogService } from 'src/app/services/dialog.service'
import { FolderService } from 'src/app/services/rest/folder.service'
import { ToastService } from 'src/app/services/toast.service'
import {
  FOLDER_MESSAGES,
  folderErrorMessage,
} from 'src/app/utils/folder-messages'
import { folderPathText } from 'src/app/utils/folder-names'

/**
 * The folders in the trash. Each stands for everything that was deleted with it
 * and comes back, or goes for good, as a whole.
 */
@Component({
  selector: 'pngx-trashed-folders',
  templateUrl: './trashed-folders.component.html',
  imports: [CustomDatePipe, NgbPaginationModule, NgxBootstrapIconsModule],
})
export class TrashedFoldersComponent implements OnInit {
  private folderService = inject(FolderService)
  private dialogService = inject(DialogService)
  private toastService = inject(ToastService)
  private router = inject(Router)

  /** The documents in the trash are no longer the same. */
  @Output() changed = new EventEmitter<void>()

  folders: TrashedFolder[] = []
  count = 0
  page = 1
  /** Being restored or deleted. */
  busy?: number

  ngOnInit(): void {
    this.reload()
  }

  reload(): void {
    this.folderService.trash(this.page).subscribe({
      next: ({ count, results }) => {
        this.folders = results
        this.count = count
      },
      error: (error) => {
        if (this.page > 1) {
          this.page = 1
          this.reload()
          return
        }
        this.toastService.showError(folderErrorMessage(error), error)
      },
    })
  }

  /** Where it was, without its own name. */
  place(folder: TrashedFolder): string {
    const names = folder.path.slice(0, -1).map((step) => step.name)
    return names.length
      ? folderPathText(names)
      : $localize`:@@folder.topLevel:Top level`
  }

  async restore(folder: TrashedFolder): Promise<void> {
    await this.run(folder, async () => {
      const { results } = await firstValueFrom(
        this.folderService.restore([folder.id])
      )
      this.toastService.show({
        content: $localize`:@@folder.restored:Restored to: ${results[0].path}`,
        delay: 10000,
        actionName: $localize`:@@folder.open:Open the folder`,
        action: () => this.router.navigate(['/folders', folder.id]),
      })
    })
  }

  async purge(folder: TrashedFolder): Promise<void> {
    const confirmed = await this.dialogService.confirm({
      title: $localize`:@@folder.purge.title:Delete “${folder.name}” for good?`,
      message: $localize`:@@folder.purge.message:Documents: ${folder.documents} · Subfolders: ${folder.folders}. They cannot be restored afterwards.`,
      tone: 'danger',
      icon: 'trash',
      confirmLabel: $localize`:@@folder.purge.confirm:Delete for good`,
      cancelLabel: $localize`:@@folder.cancel:Cancel`,
    })
    if (!confirmed) return
    await this.run(folder, () =>
      firstValueFrom(this.folderService.emptyTrash([folder.id]))
    )
  }

  /** Everything, for "Empty trash". Says what could not be deleted. */
  async empty(): Promise<void> {
    const { failed } = await firstValueFrom(this.folderService.emptyTrash())
    if (failed.length) {
      this.toastService.showError(
        FOLDER_MESSAGES[failed[0].code] ?? FOLDER_MESSAGES['purge_failed']
      )
    }
    this.reload()
  }

  private async run(
    folder: TrashedFolder,
    action: () => Promise<unknown>
  ): Promise<void> {
    this.busy = folder.id
    try {
      await action()
      this.changed.emit()
    } catch (error) {
      this.toastService.showError(folderErrorMessage(error), error)
    }
    this.busy = undefined
    this.reload()
  }
}
