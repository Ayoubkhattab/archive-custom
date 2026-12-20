import { inject, Injectable } from '@angular/core'
import { first } from 'rxjs'
import { FolderStep } from '../data/folder-tree'
import { SETTINGS_KEYS } from '../data/ui-settings'
import { FolderService } from './rest/folder.service'
import { SettingsService } from './settings.service'

const MAX_RECENT = 8
const EXPANDED_KEY = 'pngx.folders.expanded'
const RECENT_KEY = 'pngx.folders.recent'

/**
 * The folders a person comes back to. Pinned ones belong to the account and are
 * there on every computer; recent ones and which branches are open belong to
 * this browser.
 */
@Injectable({ providedIn: 'root' })
export class FolderPlacesService {
  private settings = inject(SettingsService)
  private folders = inject(FolderService)

  readonly expanded = new Set<number>(this.read(EXPANDED_KEY))

  get pinned(): number[] {
    const value = this.settings.get(SETTINGS_KEYS.PINNED_FOLDERS)
    return Array.isArray(value) ? value : []
  }

  get recent(): number[] {
    return this.read(RECENT_KEY)
  }

  isPinned(id: number): boolean {
    return this.pinned.includes(id)
  }

  togglePinned(id: number): void {
    this.storePinned(
      this.isPinned(id)
        ? this.pinned.filter((other) => other !== id)
        : [...this.pinned, id]
    )
  }

  visited(id: number): void {
    this.write(
      RECENT_KEY,
      [id, ...this.recent.filter((other) => other !== id)].slice(0, MAX_RECENT)
    )
  }

  setExpanded(id: number, open: boolean): void {
    if (open) this.expanded.add(id)
    else this.expanded.delete(id)
    this.write(EXPANDED_KEY, [...this.expanded].slice(-500))
  }

  /** Those of the folders that still exist, in the same order. */
  resolve(
    ids: number[],
    done: (places: { id: number; path: FolderStep[] }[]) => void
  ): void {
    if (!ids.length) {
      done([])
      return
    }
    this.folders
      .paths(ids)
      .pipe(first())
      .subscribe({
        next: (paths) =>
          done(
            ids
              .filter((id) => paths[id]?.length)
              .map((id) => ({ id, path: paths[id] }))
          ),
        error: () => done([]),
      })
  }

  private storePinned(ids: number[]): void {
    this.settings.set(SETTINGS_KEYS.PINNED_FOLDERS, ids)
    this.settings
      .storeSettings()
      .pipe(first())
      .subscribe({ error: () => {} })
  }

  private read(key: string): number[] {
    try {
      const value = JSON.parse(localStorage.getItem(key) ?? '[]')
      return Array.isArray(value) ? value.filter(Number.isInteger) : []
    } catch {
      return []
    }
  }

  private write(key: string, ids: number[]): void {
    try {
      localStorage.setItem(key, JSON.stringify(ids))
    } catch {
      // Private mode or full: it is only a convenience.
    }
  }
}
