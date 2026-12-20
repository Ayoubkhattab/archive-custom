/**
 * The rules for folder names, as in src/documents/folder_names.py. The server
 * has the last word; this says it before anything is sent.
 */
export const MAX_FOLDER_NAME_LENGTH = 255

const RESERVED = /[/\\:*?"<>|\u0000-\u001f\u007f]/
const DEVICE_NAMES = /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)/i
const DIRECTION_MARKS = /[\u200e\u200f\u061c\u202a-\u202e\u2066-\u2069\ufeff]/g

export type FolderNameError =
  | 'name_empty'
  | 'name_reserved_characters'
  | 'name_reserved'
  | 'name_too_long'

export function normalizeFolderName(name: string): string {
  return name
    .replace(DIRECTION_MARKS, '')
    .normalize('NFC')
    .split(/\s+/)
    .filter(Boolean)
    .join(' ')
}

/** Why a folder cannot be called that, or null if it can. */
export function folderNameError(name: string): FolderNameError | null {
  const clean = normalizeFolderName(name)
  if (!clean) return 'name_empty'
  if (RESERVED.test(clean)) return 'name_reserved_characters'
  if (clean === '..' || clean.endsWith('.') || DEVICE_NAMES.test(clean))
    return 'name_reserved'
  if (clean.length > MAX_FOLDER_NAME_LENGTH) return 'name_too_long'
  return null
}

/** The names in "Documents > Contracts > 2024". */
export function splitFolderPath(path: string): string[] {
  return path
    .split(/[>/\\›»]/)
    .map(normalizeFolderName)
    .filter(Boolean)
}

/**
 * "Documents > Contracts > 2024" for showing in one line. Each name is isolated,
 * or an English name would swap places with the Arabic ones around it.
 */
export function folderPathText(names: string[]): string {
  return names.map((name) => `\u2068${name}\u2069`).join(' > ')
}
