import { inject, Injectable } from '@angular/core'
import { firstValueFrom } from 'rxjs'
import { FINISHED_IMPORT, FolderImport } from '../data/folder-import'
import { FolderImportService } from './rest/folder-import.service'
import { FolderService } from './rest/folder.service'
import {
  FolderFile,
  FolderSending,
  UploadDocumentsService,
} from './upload-documents.service'

/** A confirmed import, perhaps in several parts. */
export class ImportRun {
  /** Which part is being sent, counted from 0. */
  at = 0
  stopped = false
  /** Why it could not go on; the parts before are not affected. */
  error: any = null
  sending?: FolderSending

  constructor(
    readonly parts: FolderImport[],
    /** The files of each part; none for an archive, which is sent already. */
    readonly files: FolderFile[][]
  ) {}

  get over(): boolean {
    return this.at >= this.parts.length || this.stopped || !!this.error
  }
}

const RETRIES = 10
const RETRY_MS = 5000

/**
 * Carries out confirmed imports, one part after the other. Not in the dialog:
 * it goes on when that is closed, as long as the page stays open.
 */
@Injectable({ providedIn: 'root' })
export class FolderImportRunnerService {
  private imports = inject(FolderImportService)
  private uploads = inject(UploadDocumentsService)
  private folders = inject(FolderService)

  retryMs = RETRY_MS
  private active = new Set<ImportRun>()

  private readonly beforeUnload = (event: BeforeUnloadEvent) => {
    // The parts still to come would be lost.
    event.preventDefault()
    event.returnValue = ''
  }

  /**
   * Confirms the first part; rejects if that is refused, so that the user can
   * change something. The others follow by themselves.
   */
  async start(
    parts: FolderImport[],
    files: FolderFile[][]
  ): Promise<ImportRun> {
    const run = new ImportRun([...parts], files)
    // A part may hold only files that are left out; not all of them, though.
    while (!(await this.confirm(run, run.at === parts.length - 1))) run.at++
    this.active.add(run)
    this.guard()
    void this.follow(run)
    return run
  }

  private async follow(run: ImportRun): Promise<void> {
    try {
      while (!run.over) {
        if (run.parts[run.at].status === 'ready') await this.confirm(run)
        if (run.sending) await run.sending.sent
        run.sending = undefined
        if (run.stopped) break
        run.at++
      }
    } catch (error) {
      run.error = error
    }
    this.active.delete(run)
    this.guard()
    this.folders.noteChange()
  }

  /** @returns false if there was nothing to do in this part. */
  private async confirm(run: ImportRun, strict = false): Promise<boolean> {
    const { at } = run
    for (let attempt = 0; ; attempt++) {
      try {
        run.parts[at] = await firstValueFrom(
          this.imports.commit(run.parts[at].id)
        )
        break
      } catch (error) {
        if (error?.error?.code === 'import_nothing_to_do' && !strict) {
          run.parts[at] = await firstValueFrom(
            this.imports.cancel(run.parts[at].id)
          )
          return false
        }
        // The first one is confirmed while the user waits for the answer.
        const passing = [0, 502, 503, 504].includes(error?.status)
        if (!at || !passing || attempt >= RETRIES || run.stopped) throw error
        await new Promise((resolve) => setTimeout(resolve, this.retryMs))
      }
    }
    if (run.files[at]) {
      run.sending = this.uploads.uploadImportedFolder(
        run.parts[at],
        run.files[at]
      )
    }
    this.folders.noteChange()
    return true
  }

  /** Stops sending and cancels what is not finished on the server. */
  async stop(run: ImportRun): Promise<void> {
    run.stopped = true
    run.sending?.cancel()
    await this.forOpenParts(run, (part) => this.imports.cancel(part.id))
  }

  private async forOpenParts(
    run: ImportRun,
    action: (part: FolderImport) => ReturnType<FolderImportService['cancel']>
  ): Promise<void> {
    for (const [i, part] of run.parts.entries()) {
      if (FINISHED_IMPORT.includes(part.status)) continue
      try {
        run.parts[i] = await firstValueFrom(action(part))
      } catch (error) {
        // Finished in the meantime.
        if (error?.error?.code !== 'import_wrong_state') throw error
      }
    }
  }

  private guard(): void {
    if (this.active.size) {
      window.addEventListener('beforeunload', this.beforeUnload)
    } else {
      window.removeEventListener('beforeunload', this.beforeUnload)
    }
  }
}
