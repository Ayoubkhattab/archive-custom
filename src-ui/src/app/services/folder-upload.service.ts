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

  /** Whether the files go through the dialog: a single document need not. */
  static needsDialog(files: File[]): boolean {
    return files.length > 1 || files.some(FolderUploadService.isArchive)
  }

  /**
   * @param files archives are imported one by one, the others as one group.
   * @param initial the folder proposed; undefined to propose none.
   */
  open(
    files: File[],
    folders: Array<Extract<ImportSource, { kind: 'folder' }>>,
    initial?: number | null
  ): Promise<void> {
    const loose = files.filter((file) => !FolderUploadService.isArchive(file))
    const sources: ImportSource[] = [
      ...(loose.length
        ? [
            {
              kind: 'folder' as const,
              loose: true,
              name:
                loose.length === 1
                  ? loose[0].name
                  : $localize`:@@folder.upload.group:Documents: ${loose.length}`,
              files: loose.map((file) => ({ file, path: '' })),
            },
          ]
        : []),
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
    // Documents need no folder, so the top level will do unless one is open.
    modal.componentInstance.initial =
      initial === undefined && loose.length === files.length && !folders.length
        ? null
        : initial
    return modal.result.then(
      () => undefined,
      () => undefined
    )
  }
}
