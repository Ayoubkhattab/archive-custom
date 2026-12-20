import { DecimalPipe, NgTemplateOutlet } from '@angular/common'
import { Component, inject } from '@angular/core'
import { RouterModule } from '@angular/router'
import { NgxBootstrapIconsModule } from 'ngx-bootstrap-icons'
import { SETTINGS_KEYS } from 'src/app/data/ui-settings'
import {
  PermissionAction,
  PermissionsService,
  PermissionType,
} from 'src/app/services/permissions.service'
import { SettingsService } from 'src/app/services/settings.service'
import { formatBytes } from 'src/app/services/upload-documents.service'
import {
  FILE_STATUS_MESSAGES,
  FileStatus,
  FileStatusPhase,
  WebsocketStatusService,
} from 'src/app/services/websocket-status.service'

/**
 * The files being uploaded and processed, in a panel at the bottom of the page.
 * Each file has one bar in two parts, its upload and the work on the server;
 * a ZIP archive is one entry that shows how many of its files are finished.
 */
@Component({
  selector: 'pngx-upload-status',
  templateUrl: './upload-status.component.html',
  styleUrls: ['./upload-status.component.scss'],
  imports: [
    DecimalPipe,
    NgTemplateOutlet,
    NgxBootstrapIconsModule,
    RouterModule,
  ],
})
export class UploadStatusComponent {
  private websocketStatusService = inject(WebsocketStatusService)
  private settingsService = inject(SettingsService)
  private permissionsService = inject(PermissionsService)

  collapsed = false

  get slimSidebarEnabled(): boolean {
    return this.settingsService.get(SETTINGS_KEYS.SLIM_SIDEBAR)
  }

  get canOpenDocuments(): boolean {
    return this.permissionsService.currentUserCan(
      PermissionAction.View,
      PermissionType.Document
    )
  }

  /** The entries of the list; files of a listed archive appear under it. */
  getStatus(): FileStatus[] {
    const all = this.websocketStatusService.getConsumerStatus()
    const archives = new Set(all.filter((s) => s.batch).map((s) => s.taskId))
    return all.filter((s) => !s.batchId || s.batch || !archives.has(s.batchId))
  }

  getActiveFiles(archive: FileStatus): FileStatus[] {
    return this.websocketStatusService
      .getConsumerStatus()
      .filter((s) => this.isFileOf(s, archive) && !s.finished)
  }

  /** The reason a file of an archive failed, in the user's language. */
  getFailureMessage(message: string): string {
    return FILE_STATUS_MESSAGES[message] ?? message
  }

  private isFileOf(status: FileStatus, archive: FileStatus): boolean {
    return !!archive.batch && !status.batch && status.batchId === archive.taskId
  }

  getStatusCompleted(): FileStatus[] {
    return this.getStatus().filter((s) => s.finished)
  }

  getStatusSummary(): string {
    let processing = 0
    let failed = 0
    let added = 0
    for (const status of this.getStatus()) {
      if (status.batch) {
        const { total, done, failed: failedFiles } = status.batch
        processing += total - done
        failed += failedFiles
        added += done - failedFiles
      } else if (status.phase === FileStatusPhase.FAILED) failed++
      else if (status.phase === FileStatusPhase.SUCCESS) added++
      else processing++
    }
    const strings = []
    if (processing > 0) strings.push($localize`Processing: ${processing}`)
    if (failed > 0) strings.push($localize`Failed: ${failed}`)
    if (added > 0) strings.push($localize`Added: ${added}`)
    return strings.join(
      $localize`:this string is used to separate processing, failed and added on the file upload widget:, `
    )
  }

  /** 0..1 over all entries. */
  getTotalProgress(): number {
    const entries = this.getStatus()
    if (!entries.length) return 0
    const sum = entries.reduce((total, status) => {
      const processing = this.getProcessingFraction(status)
      return (
        total +
        (status.uploaded
          ? (status.getUploadFraction() + processing) / 2
          : processing)
      )
    }, 0)
    return sum / entries.length
  }

  /** Includes how far the files of an archive are that are being processed. */
  getProcessingFraction(status: FileStatus): number {
    if (!status.batch || status.finished || !status.batch.total) {
      return status.getProcessingFraction()
    }
    const active = this.getActiveFiles(status).reduce(
      (sum, file) => sum + file.getProcessingFraction(),
      0
    )
    return Math.max(
      status.getProcessingFraction(),
      Math.min(1, (status.batch.done + active) / status.batch.total)
    )
  }

  isUploading(status: FileStatus): boolean {
    return (
      status.uploaded &&
      status.phase <= FileStatusPhase.UPLOADING &&
      // A folder stays in this phase while its files are processed.
      !(status.folderUpload && status.getUploadFraction() >= 1)
    )
  }

  /** The percentage of the current part: the upload, then the processing. */
  getPercent(status: FileStatus): number {
    return Math.floor(
      100 *
        (this.isUploading(status)
          ? status.getUploadFraction()
          : this.getProcessingFraction(status))
    )
  }

  getStatusColor(status: FileStatus) {
    switch (status.phase) {
      case FileStatusPhase.FAILED:
        return 'danger'
      case FileStatusPhase.SUCCESS:
        return status.batch?.failed ? 'warning' : 'success'
      default:
        return 'primary'
    }
  }

  getIcon(status: FileStatus): string {
    if (status.phase === FileStatusPhase.FAILED) return 'x-circle'
    if (status.phase === FileStatusPhase.SUCCESS) {
      return status.batch?.failed ? 'exclamation-triangle' : 'check-circle'
    }
    if (this.isUploading(status)) return 'cloud-arrow-up'
    if (status.folderUpload) return 'folder-fill'
    return status.batch ? 'file-earmark-zip' : 'file-text'
  }

  getMessage(status: FileStatus): string {
    if (this.isUploading(status)) return status.message
    if (status.batch) {
      const { done, total } = status.batch
      return $localize`:@@upload.zip.files:${done} of ${total} files processed`
    }
    if (status.phase === FileStatusPhase.WORKING && status.detail) {
      const { stage, current, total } = status.detail
      switch (stage) {
        case 'scan':
          return $localize`:@@upload.stage.scan:Reading the document (${total} pages)...`
        case 'ocr':
          return $localize`:@@upload.stage.ocr:Recognizing text: page ${current} of ${total}`
        case 'pdfa':
          return $localize`:@@upload.stage.pdfa:Creating the archive copy: page ${current} of ${total}`
        case 'finish':
          return $localize`:@@upload.stage.finish:Finishing the document...`
        case 'unpack':
          return $localize`:@@upload.stage.unpack:Unpacking the archive: file ${current} of ${total}`
      }
    }
    return status.message
  }

  /** Why some files of an archive were not added. */
  getBatchProblems(status: FileStatus): string {
    const problems = []
    if (status.batch?.failed) {
      problems.push(
        $localize`:@@upload.zip.failedCount:${status.batch.failed} could not be added`
      )
    }
    if (status.batch?.skipped) {
      problems.push(
        $localize`:@@upload.zip.skippedCount:${status.batch.skipped} skipped (empty or encrypted)`
      )
    }
    return problems.join(' · ')
  }

  getSpeed(status: FileStatus): string {
    if (!this.isUploading(status) || !status.uploadSpeed) return ''
    return `${formatBytes(status.uploadSpeed)}/s`
  }

  getTimeLeft(status: FileStatus): string {
    const seconds = status.uploadSecondsLeft
    if (!this.isUploading(status) || seconds === undefined) return ''
    if (!Number.isFinite(seconds) || seconds > 99 * 3600) return ''
    const pad = (n: number) => String(n).padStart(2, '0')
    const s = Math.ceil(seconds)
    const hours = Math.floor(s / 3600)
    const minutes = Math.floor((s % 3600) / 60)
    return hours
      ? `${hours}:${pad(minutes)}:${pad(s % 60)}`
      : `${minutes}:${pad(s % 60)}`
  }

  dismiss(status: FileStatus) {
    this.websocketStatusService.dismiss(status)
  }

  dismissCompleted() {
    this.getStatusCompleted().forEach((status) => this.dismiss(status))
  }
}
