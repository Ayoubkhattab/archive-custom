import { Component, HostListener, inject } from '@angular/core'
import { Router } from '@angular/router'
import {
  PermissionAction,
  PermissionsService,
  PermissionType,
} from 'src/app/services/permissions.service'
import { FolderUploadService } from 'src/app/services/folder-upload.service'
import { SettingsService } from 'src/app/services/settings.service'
import { ToastService } from 'src/app/services/toast.service'
import {
  FolderFile,
  UploadDocumentsService,
  UploadOptions,
} from 'src/app/services/upload-documents.service'

@Component({
  selector: 'pngx-file-drop',
  templateUrl: './file-drop.component.html',
  styleUrls: ['./file-drop.component.scss'],
  imports: [],
})
export class FileDropComponent {
  private settings = inject(SettingsService)
  private toastService = inject(ToastService)
  private uploadDocumentsService = inject(UploadDocumentsService)
  private folderUploadService = inject(FolderUploadService)
  private permissionsService = inject(PermissionsService)
  private router = inject(Router)

  private fileLeaveTimeoutID: any
  fileIsOver: boolean = false
  hidden: boolean = true

  public get dragDropEnabled(): boolean {
    return (
      this.settings.globalDropzoneEnabled &&
      this.permissionsService.currentUserCan(
        PermissionAction.Add,
        PermissionType.Document
      )
    )
  }

  @HostListener('document:dragover', ['$event']) onDragOver(event: DragEvent) {
    if (!this.dragDropEnabled || !event.dataTransfer?.types?.includes('Files'))
      return
    event.preventDefault()
    event.stopImmediatePropagation()
    this.settings.globalDropzoneActive = true
    // allows transition
    setTimeout(() => {
      this.fileIsOver = true
    }, 1)
    this.hidden = false
    // stop fileLeave timeout
    clearTimeout(this.fileLeaveTimeoutID)
  }

  @HostListener('document:dragleave', ['$event']) public onDragLeave(
    event: DragEvent,
    immediate: boolean = false
  ) {
    if (!this.dragDropEnabled) return
    event?.preventDefault()
    event?.stopImmediatePropagation()
    this.settings.globalDropzoneActive = false

    const ms = immediate ? 0 : 500

    this.fileLeaveTimeoutID = setTimeout(() => {
      this.fileIsOver = false
      // await transition completed
      setTimeout(() => {
        this.hidden = true
      }, 150)
    }, ms)
  }

  /** All files in the entry, each with the folder it is in. */
  private traverseFileTree(
    entry: FileSystemEntry,
    path = ''
  ): Promise<FolderFile[]> {
    if (entry.isFile) {
      return new Promise((resolve, reject) => {
        ;(entry as FileSystemFileEntry).file(resolve, reject)
      }).then((file: File) => [{ file, path }])
    }

    if (entry.isDirectory) {
      const folderPath = path ? `${path}/${entry.name}` : entry.name
      return new Promise<FolderFile[]>((resolve, reject) => {
        const dirReader = (entry as FileSystemDirectoryEntry).createReader()
        const allEntries: FileSystemEntry[] = []

        const readEntries = () => {
          dirReader.readEntries((batch) => {
            if (batch.length === 0) {
              const promises = allEntries.map((child) =>
                this.traverseFileTree(child, folderPath)
              )
              Promise.all(promises)
                .then((results) => resolve([].concat(...results)))
                .catch(reject)
            } else {
              allEntries.push(...batch)
              readEntries() // keep reading
            }
          }, reject)
        }

        readEntries()
      })
    }

    return Promise.resolve([])
  }

  @HostListener('document:drop', ['$event']) public onDrop(event: DragEvent) {
    if (!this.dragDropEnabled) return
    event.preventDefault()
    event.stopImmediatePropagation()

    // Dropped on an open folder: that is where the files go.
    const openFolder = /^\/folders\/(\d+)/.exec(this.router.url)
    const options: UploadOptions = openFolder ? { folder: +openFolder[1] } : {}

    const files: File[] = []
    const entries: FileSystemEntry[] = []
    if (event.dataTransfer?.items && event.dataTransfer.items.length) {
      for (const item of Array.from(event.dataTransfer.items)) {
        if (item.webkitGetAsEntry) {
          // webkitGetAsEntry not standard, but is widely supported
          const entry = item.webkitGetAsEntry()
          if (entry) entries.push(entry)
        } else if (item.kind === 'file') {
          const file = item.getAsFile()
          if (file) files.push(file)
        }
      }
    } else if (event.dataTransfer?.files) {
      // Fallback for browsers without DataTransferItem API
      for (const file of Array.from(event.dataTransfer.files)) {
        files.push(file)
      }
    }

    if (entries.length) {
      const promises = entries.map((entry) => this.traverseFileTree(entry))
      Promise.all(promises)
        .then((results) => {
          const folders: { name: string; files: FolderFile[] }[] = []
          results.forEach((found, i) => {
            if (entries[i].isDirectory) {
              folders.push({ name: entries[i].name, files: found })
            } else files.push(...found.map(({ file }) => file))
          })
          this.upload(files, folders, options)
        })
        .catch((e) => {
          this.toastService.showError(
            $localize`Failed to read dropped items: ${e.message}`
          )
        })
    } else if (files.length) {
      this.upload(files, [], options)
    }

    this.onDragLeave(event, true)
  }

  /**
   * Archives, folders and groups of documents go through the dialog, which asks
   * where to and how to classify them. A single one is uploaded straight away.
   */
  private upload(
    files: File[],
    folders: { name: string; files: FolderFile[] }[],
    options: UploadOptions
  ) {
    if (folders.length || FolderUploadService.needsDialog(files)) {
      void this.folderUploadService.open(
        files,
        folders.map((folder) => ({ kind: 'folder', ...folder })),
        options.folder
      )
      return
    }
    this.toastService.showInfo($localize`Initiating upload...`, 3000)
    files.forEach((file) =>
      this.uploadDocumentsService.uploadFile(file, options)
    )
  }

  @HostListener('window:blur') public onWindowBlur() {
    if (this.fileIsOver) this.onDragLeave(null)
  }

  @HostListener('document:visibilitychange') public onVisibilityChange() {
    if (document.hidden && this.fileIsOver) this.onDragLeave(null)
  }
}
