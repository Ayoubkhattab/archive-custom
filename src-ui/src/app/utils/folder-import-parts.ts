import {
  FolderImport,
  FolderImportPreview,
  FolderImportPreviewFolder,
  FolderImportStatus,
} from '../data/folder-import'

/**
 * A large folder is imported in parts: each is an import of its own on the
 * server, small enough to be planned quickly, and the user sees them as one.
 */
export const FILES_PER_PART = 5000

// As IGNORED_* and GENERATED_DIRECTORIES in src/documents/zip_import.py.
const PROGRAM_FOLDERS = new Set([
  '__macosx',
  '.git',
  '.svn',
  '@eadir',
  'node_modules',
  'bower_components',
  '.next',
  '.nuxt',
  '.turbo',
  '.cache',
  '.gradle',
  '.venv',
  '.tox',
  '__pycache__',
  '.pytest_cache',
  '.mypy_cache',
  '.ruff_cache',
])
const SYSTEM_FILES = /^(\.ds_store|thumbs\.db|desktop\.ini|\._.*|~\$.*)$/i

/**
 * The folder or file name that shows that nobody wrote this file: it belongs to
 * the system or a program. Null for the user's own files.
 * @param path its folder, as "Project/plans"
 */
export function programFolder(path: string, name: string): string | null {
  return (
    path.split('/').find((part) => PROGRAM_FOLDERS.has(part.toLowerCase())) ??
    (SYSTEM_FILES.test(name) ? name : null)
  )
}

interface Located {
  file: File
  path: string
}

/** Separates what programs have left in the folder, with the number by place. */
export function withoutProgramFiles<T extends Located>(
  files: T[]
): { own: T[]; left: { name: string; count: number }[]; leftCount: number } {
  const counts = new Map<string, number>()
  const own = files.filter(({ file, path }) => {
    const name = programFolder(path, file.name)
    if (name !== null) counts.set(name, (counts.get(name) ?? 0) + 1)
    return name === null
  })
  return {
    own,
    left: [...counts]
      .map(([name, count]) => ({ name, count }))
      .sort((a, b) => b.count - a.count),
    leftCount: files.length - own.length,
  }
}

/** Parts of at most `size` files. Files of one folder stay together if possible. */
export function splitIntoParts<T extends Located>(
  files: T[],
  size = FILES_PER_PART
): T[][] {
  if (files.length <= size) return [files]
  const folders = new Map<string, T[]>()
  for (const file of files) {
    const folder = folders.get(file.path)
    if (folder) folder.push(file)
    else folders.set(file.path, [file])
  }
  const parts: T[][] = []
  let part: T[] = []
  for (const path of [...folders.keys()].sort()) {
    const inside = folders.get(path)
    if (part.length && part.length + inside.length > size) {
      parts.push(part)
      part = []
    }
    for (let at = 0; at < inside.length; at += size) {
      const some = inside.slice(at, at + size)
      if (part.length + some.length > size) {
        parts.push(part)
        part = []
      }
      part = part.concat(some)
    }
  }
  if (part.length) parts.push(part)
  return parts
}

const sum = <T>(items: T[], value: (item: T) => number) =>
  items.reduce((total, item) => total + value(item), 0)

function addCounts(
  counts: Record<string, number>[]
): Record<string, number> {
  const result: Record<string, number> = {}
  for (const each of counts) {
    for (const [key, count] of Object.entries(each ?? {})) {
      result[key] = (result[key] ?? 0) + count
    }
  }
  return result
}

// While one part is at work the whole is; what is over counts last.
const STATUS_ORDER: FolderImportStatus[] = [
  'cancelling',
  'analyzing',
  'importing',
  'processing',
  'failed',
  'cancelled',
  'rolled_back',
  'done',
]

/**
 * The parts as one import. `planned` is the number of files and bytes of the
 * parts that have not been confirmed yet.
 */
export function combineImports(
  parts: FolderImport[],
  planned: { files: number; bytes: number }[] = []
): FolderImport {
  if (parts.length === 1) return parts[0]
  const waiting = parts.map((part) => part.status === 'ready')
  const begun = waiting.some((each) => !each)
  const statuses = new Set(parts.map((part) => part.status))
  const status = STATUS_ORDER.find((each) => statuses.has(each)) ?? 'ready'
  const over = !['cancelling', 'analyzing', 'importing'].includes(status)
  return {
    ...parts[0],
    // Between two parts nothing is being done, but it isn't over.
    status:
      begun && over && waiting.some(Boolean)
        ? 'processing'
        : begun
          ? status
          : 'ready',
    files_total: sum(parts, (part) =>
      part.status === 'ready'
        ? (planned[parts.indexOf(part)]?.files ?? part.files_total)
        : part.files_total
    ),
    bytes_total: sum(parts, (part) =>
      part.status === 'ready'
        ? (planned[parts.indexOf(part)]?.bytes ?? part.bytes_total)
        : part.bytes_total
    ),
    files_done: sum(parts, (part) => part.files_done),
    bytes_done: sum(parts, (part) => part.bytes_done),
    created_folders: parts.flatMap((part) => part.created_folders),
    current_file: parts.find((part) => part.current_file)?.current_file ?? '',
    error_code: parts.find((part) => part.error_code)?.error_code ?? '',
    items: addCounts(parts.map((part) => part.items)),
  }
}

/** The previews of all parts as one. A folder several parts use counts once. */
export function combinePreviews(
  previews: FolderImportPreview[]
): FolderImportPreview {
  if (previews.length === 1) return previews[0]
  const folders = new Map<string, FolderImportPreviewFolder>()
  for (const folder of previews.flatMap((preview) => preview.folders)) {
    const key = folder.path.join('/').toLowerCase()
    const known = folders.get(key)
    folders.set(
      key,
      known
        ? {
            ...known,
            created: known.created || folder.created,
            files: known.files + folder.files,
            size: known.size + folder.size,
            name_differs_by_case:
              known.name_differs_by_case || folder.name_differs_by_case,
          }
        : folder
    )
  }
  const all = [...folders.values()].sort((a, b) => comparePaths(a.path, b.path))
  return {
    ...previews[0],
    folders: all,
    summary: {
      new_folders: all.filter((folder) => folder.created).length,
      existing_folders: all.filter((folder) => !folder.new).length,
      files: sum(previews, ({ summary }) => summary.files),
      skipped: sum(previews, ({ summary }) => summary.skipped),
      bytes: sum(previews, ({ summary }) => summary.bytes),
      issues: addCounts(previews.map(({ summary }) => summary.issues)),
    },
  }
}

/** A folder before what is in it. */
function comparePaths(a: string[], b: string[]): number {
  for (let i = 0; i < Math.min(a.length, b.length); i++) {
    const order = a[i].toLowerCase().localeCompare(b[i].toLowerCase())
    if (order) return order
  }
  return a.length - b.length
}
