import { Component, inject } from '@angular/core'
import { NgxBootstrapIconsModule } from 'ngx-bootstrap-icons'
import { TourNgBootstrapModule } from 'ngx-ui-tour-ng-bootstrap'
import { UploadStatusComponent } from 'src/app/components/common/upload-status/upload-status.component'
import { ComponentWithPermissions } from 'src/app/components/with-permissions/with-permissions.component'
import { IfPermissionsDirective } from 'src/app/directives/if-permissions.directive'
import { FolderUploadService } from 'src/app/services/folder-upload.service'
import {
  foldersOf,
  UploadDocumentsService,
} from 'src/app/services/upload-documents.service'
import { WidgetFrameComponent } from '../widget-frame/widget-frame.component'

@Component({
  selector: 'pngx-upload-file-widget',
  templateUrl: './upload-file-widget.component.html',
  styleUrls: ['./upload-file-widget.component.scss'],
  imports: [
    WidgetFrameComponent,
    IfPermissionsDirective,
    NgxBootstrapIconsModule,
    TourNgBootstrapModule,
    UploadStatusComponent,
  ],
})
export class UploadFileWidgetComponent extends ComponentWithPermissions {
  private uploadDocumentsService = inject(UploadDocumentsService)
  private folderUploadService = inject(FolderUploadService)

  public onFileSelected(event: Event) {
    const input = event.target as HTMLInputElement
    const files: File[] = []
    for (let i = 0; i < input.files?.length; i++) {
      const file = input.files.item(i)
      if (file) files.push(file)
    }
    if (FolderUploadService.needsDialog(files)) {
      // Where they go and how they are classified is chosen once for all.
      void this.folderUploadService.open(files, [])
    } else {
      files.forEach((file) => this.uploadDocumentsService.uploadFile(file))
    }
    // Choosing the same file again resumes an interrupted upload; the browser
    // reports no change unless the input was cleared.
    input.value = ''
  }

  public onFolderSelected(event: Event) {
    const input = event.target as HTMLInputElement
    const files = Array.from(input.files ?? [])
    input.value = ''
    const folders = [...foldersOf(files)].map(([name, inside]) => ({
      kind: 'folder' as const,
      name,
      files: inside,
    }))
    if (folders.length) void this.folderUploadService.open([], folders)
  }
}
