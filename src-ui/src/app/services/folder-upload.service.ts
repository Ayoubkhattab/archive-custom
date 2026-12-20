import { inject, Injectable } from '@angular/core'
import { NgbModal } from '@ng-bootstrap/ng-bootstrap'
import {
  FolderImportDialogComponent,
  ImportSource,
} from '../components/folders/folder-import-dialog/folder-import-dialog.component'

const ARCHIVE = /\.zip$/i

/**
 * The one way archives and folders are uploaded from the pages: through the
 * dialog that asks for the destination and shows what will happen.
 */
@Injectable({ providedIn: 'root' })
export class FolderUploadService {
  private modals = inject(NgbModal)

  static isArchive(file: File): boolean {
    return ARCHIVE.test(file.name)
  }

  /**
   * @param files archives are imported, the others are uploaded as documents.
   * @param initial the folder proposed; undefined to propose none.
   */
  open(
    files: File[],
    folders: Array<Extract<ImportSource, { kind: 'folder' }>>,
    initial?: number | null
  ): Promise<void> {
    const sources: ImportSource[] = [
      ...files
        .filter(FolderUploadService.isArchive)
        .map((file): ImportSource => ({ kind: 'zip', file })),
      ...folders,
    ]
    const modal = this.modals.open(FolderImportDialogComponent, {
      size: 'xl',
      scrollable: true,
      backdrop: 'static',
      ariaLabelledBy: 'folder-import-title',
    })
    modal.componentInstance.sources = sources
    modal.componentInstance.files = files.filter(
      (file) => !FolderUploadService.isArchive(file)
    )
    modal.componentInstance.initial = initial
    return modal.result.then(
      () => undefined,
      () => undefined
    )
  }
}
