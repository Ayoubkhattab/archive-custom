import {
  folderNameError,
  folderPathText,
  normalizeFolderName,
  splitFolderPath,
} from './folder-names'

// The same cases as in src/documents/tests/test_folder_operations.py: the page
// must not accept what the server refuses, nor the other way round.
describe('folder names', () => {
  it('should normalize like the server', () => {
    expect(normalizeFolderName('  New   folder ')).toEqual('New folder')
    expect(normalizeFolderName('cafe\u0301')).toEqual('caf\u00e9')
    expect(normalizeFolderName('\u202eabc\u200f')).toEqual('abc')
  })

  it.each([
    ['', 'name_empty'],
    [' \u200f ', 'name_empty'],
    ['a/b', 'name_reserved_characters'],
    ['a\\b', 'name_reserved_characters'],
    ['what?', 'name_reserved_characters'],
    ['a\u0007b', 'name_reserved_characters'],
    ['..', 'name_reserved'],
    ['CON', 'name_reserved'],
    ['lpt1.txt', 'name_reserved'],
    ['ends with a dot.', 'name_reserved'],
    ['x'.repeat(256), 'name_too_long'],
    ['العقود ٢٠٢٤', null],
    ['v1.2', null],
    ['console', null],
  ])('should judge %j', (name, expected) => {
    expect(folderNameError(name)).toEqual(expected)
  })

  it('should split and show paths', () => {
    expect(splitFolderPath(' الوثائق > العقود/2024 › يناير ')).toEqual([
      'الوثائق',
      'العقود',
      '2024',
      'يناير',
    ])
    // Each name by itself, so that mixed directions keep their order.
    expect(folderPathText(['أ', 'b'])).toEqual('\u2068أ\u2069 > \u2068b\u2069')
  })
})
