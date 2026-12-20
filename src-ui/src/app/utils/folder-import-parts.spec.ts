import { FolderImportPreview } from '../data/folder-import'
import {
  combineImports,
  combinePreviews,
  programFolder,
  splitIntoParts,
  withoutProgramFiles,
} from './folder-import-parts'

const at = (path: string, name: string) => ({
  path,
  file: new File(['x'], name),
})
const many = (path: string, count: number) =>
  Array.from({ length: count }, (_, i) => at(path, `${i}.txt`))

describe('importing a folder in parts', () => {
  it('should know the files of programs', () => {
    expect(programFolder('app/node_modules/lib', 'a.js')).toBe('node_modules')
    expect(programFolder('app/.git/objects', 'ab')).toBe('.git')
    expect(programFolder('app', 'Thumbs.db')).toBe('Thumbs.db')
    expect(programFolder('app', '~$letter.docx')).toBe('~$letter.docx')
    // Names people give to folders of their own.
    for (const path of ['app/build', 'app/dist', 'app/vendor', 'app/git']) {
      expect(programFolder(path, 'plan.pdf')).toBeNull()
    }
    const { own, left, leftCount } = withoutProgramFiles([
      at('app', 'a.txt'),
      ...many('app/node_modules/x', 3),
      ...many('app/.next', 5),
    ])
    expect(own).toHaveLength(1)
    expect(leftCount).toBe(8)
    expect(left).toEqual([
      { name: '.next', count: 5 },
      { name: 'node_modules', count: 3 },
    ])
  })

  it('should lose no file and repeat none', () => {
    const files = [
      ...many('p/a', 4),
      ...many('p/b', 25),
      ...many('p', 3),
      ...many('p/c', 6),
    ]
    const parts = splitIntoParts(files, 10)
    expect(parts.every((part) => part.length > 0 && part.length <= 10)).toBe(
      true
    )
    const all = parts.flat()
    expect(all).toHaveLength(files.length)
    expect(new Set(all)).toEqual(new Set(files))
    // A folder that fits is not torn apart.
    const holding = parts.filter((part) => part.some((f) => f.path === 'p/c'))
    expect(holding).toHaveLength(1)
    expect(splitIntoParts(files, 100)).toEqual([files])
  })

  it('should split a very large folder quickly', () => {
    const file = new File(['x'], 'x')
    const files = Array.from({ length: 60_000 }, (_, i) => ({
      file,
      path: `p/${i % 9000}`,
    }))
    const before = performance.now()
    const parts = splitIntoParts(files, 5000)
    expect(performance.now() - before).toBeLessThan(3000)
    expect(parts.flat()).toHaveLength(60_000)
  })

  const part = (status: string, values = {}) =>
    ({
      status,
      files_total: 10,
      files_done: 0,
      bytes_total: 100,
      bytes_done: 0,
      created_folders: [1],
      ...values,
    }) as any

  it('should show the parts as one import', () => {
    const planned = [
      { files: 8, bytes: 80 },
      { files: 4, bytes: 40 },
    ]
    const between = combineImports(
      [part('done', { files_done: 10, items: { done: 9, failed: 1 } }), part('ready')],
      planned
    )
    // The first is over, the second not begun: it goes on.
    expect(between.status).toBe('processing')
    expect([between.files_done, between.files_total]).toEqual([10, 14])
    const status = (...all: string[]) =>
      combineImports(all.map((each) => part(each))).status
    expect(status('ready', 'ready')).toBe('ready')
    expect(status('done', 'done')).toBe('done')
    expect(status('done', 'failed')).toBe('failed')
    expect(status('processing', 'ready')).toBe('processing')
    expect(status('cancelling', 'cancelled')).toBe('cancelling')
    expect(
      combineImports([
        part('done', { items: { done: 2 } }),
        part('done', { items: { done: 3, skipped: 1 } }),
      ]).items
    ).toEqual({ done: 5, skipped: 1 })
  })

  it('should count a folder once that several parts use', () => {
    const preview = (files: number, ...paths: string[]) =>
      ({
        summary: {
          files,
          skipped: 1,
          bytes: files,
          issues: { junk: 1 },
          new_folders: paths.length,
          existing_folders: 0,
        },
        folders: paths.map((path) => ({
          path: path.split('/'),
          new: true,
          created: true,
          files: 1,
          size: 1,
        })),
      }) as unknown as FolderImportPreview
    const both = combinePreviews([
      preview(5, 'p', 'p/b'),
      preview(6, 'p', 'p/a'),
    ])
    expect(both.folders.map((folder) => folder.path.join('/'))).toEqual([
      'p',
      'p/a',
      'p/b',
    ])
    expect(both.summary).toEqual({
      files: 11,
      skipped: 2,
      bytes: 11,
      issues: { junk: 2 },
      new_folders: 3,
      existing_folders: 0,
    })
  })
})
