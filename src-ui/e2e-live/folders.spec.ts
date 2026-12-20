import { APIRequestContext, expect, Page, test } from '@playwright/test'
import { deflateRawSync } from 'node:zlib'

const USER = process.env.E2E_USER ?? 'admin'
const PASSWORD = process.env.E2E_PASSWORD ?? 'admin'
// Unique, so that the test can run again on the same server.
const run = Date.now().toString(36)
const ROOT = `الوثائق ${run}`

/** A ZIP archive with UTF-8 names, as small as the format allows. */
function zip(files: Record<string, string>): Buffer {
  const table = Array.from({ length: 256 }, (_, n) => {
    for (let k = 0; k < 8; k++) n = n & 1 ? 0xedb88320 ^ (n >>> 1) : n >>> 1
    return n >>> 0
  })
  const crc = (data: Buffer) => {
    let c = 0xffffffff
    for (const byte of data) c = table[(c ^ byte) & 0xff] ^ (c >>> 8)
    return (c ^ 0xffffffff) >>> 0
  }
  const local: Buffer[] = []
  const central: Buffer[] = []
  let offset = 0
  for (const [path, text] of Object.entries(files)) {
    const name = Buffer.from(path, 'utf8')
    const data = Buffer.from(text, 'utf8')
    const packed = deflateRawSync(data)
    const common = Buffer.alloc(26)
    common.writeUInt16LE(20, 0)
    common.writeUInt16LE(0x800, 2) // names are UTF-8
    common.writeUInt16LE(8, 4)
    common.writeUInt32LE(0x58210000, 6)
    common.writeUInt32LE(crc(data), 10)
    common.writeUInt32LE(packed.length, 14)
    common.writeUInt32LE(data.length, 18)
    common.writeUInt16LE(name.length, 22)
    const header = Buffer.concat([Buffer.from('PK\x03\x04'), common, name])
    local.push(header, packed)
    const rest = Buffer.alloc(14)
    rest.writeUInt32LE(offset, 10)
    central.push(
      Buffer.from('PK\x01\x02\x14\x00', 'latin1'),
      common,
      rest,
      name
    )
    offset += header.length + packed.length
  }
  const directory = Buffer.concat(central)
  const end = Buffer.alloc(22)
  end.write('PK\x05\x06', 'latin1')
  end.writeUInt16LE(Object.keys(files).length, 8)
  end.writeUInt16LE(Object.keys(files).length, 10)
  end.writeUInt32LE(directory.length, 12)
  end.writeUInt32LE(offset, 16)
  return Buffer.concat([...local, directory, end])
}

async function signIn(page: Page) {
  await page.goto('/accounts/login/')
  await page.locator('input[name=login]').fill(USER)
  await page.locator('input[name=password]').fill(PASSWORD)
  await page.locator('button[type=submit]').first().click()
  await page.waitForURL((url) => !url.pathname.includes('login'))
}

const basic = {
  Authorization: `Basic ${Buffer.from(`${USER}:${PASSWORD}`).toString('base64')}`,
}

async function api(
  request: APIRequestContext,
  path: string,
  data?: object
): Promise<any> {
  const response = data
    ? await request.post(`/api/${path}`, { data, headers: basic })
    : await request.get(`/api/${path}`, { headers: basic })
  expect(response.ok(), `${path}: ${await response.text()}`).toBeTruthy()
  return response.json()
}

// Found by their ids and roles, so the test works in every language.
const dialog = (page: Page) => page.locator('.modal-content')
const row = (page: Page, name: string) =>
  page.locator('.item-row').filter({
    has: page.locator('.item-name', { hasText: new RegExp(`^${name}$`) }),
  })

test('upload a ZIP, choose the path, preview, import, move a file, rename a folder', async ({
  page,
  playwright,
  baseURL,
}) => {
  const request = await playwright.request.newContext({ baseURL })
  const root = await api(request, 'folders/', { name: ROOT, parent: null })
  const old = await api(request, 'folders/', {
    name: 'العقود',
    parent: root.id,
  })

  await signIn(page)
  await page.goto('/folders')
  await expect(page.locator('pngx-folder-tree').first()).toContainText(ROOT)

  // ── Upload ─────────────────────────────────────────────────────────────────
  await page.locator('input[type=file][multiple]').setInputFiles({
    name: 'مشروع.zip',
    mimeType: 'application/zip',
    buffer: zip({
      'المشروع الأول/خطة العمل.txt': `plan ${run}`,
      'المشروع الأول/المراسلات/letter one.txt': `letter ${run}`,
      '__MACOSX/._x.txt': 'junk',
      '../escape.txt': 'unsafe',
    }),
  })
  const confirm = dialog(page).locator('.modal-footer .btn-primary')
  // No destination is chosen at the top level, and without one nothing goes on.
  await expect(confirm).toBeDisabled()

  // ── Classification path ────────────────────────────────────────────────────
  await dialog(page).locator('button:has(i-bs[name=pencil])').click()
  await dialog(page).locator('input[name=path]').fill(`${ROOT} > العقود > 2024`)
  await page.keyboard.press('Enter')
  // "2024" does not exist: it has to be confirmed.
  await expect(dialog(page).locator('.badge.text-bg-warning')).toContainText(
    '2024'
  )
  await expect(confirm).toBeDisabled()
  await dialog(page).locator('.alert-warning .btn-primary').click()
  await expect(dialog(page).locator('[role=status]')).toContainText('2024')
  await confirm.click()

  // ── Preview ────────────────────────────────────────────────────────────────
  const tree = dialog(page).locator('.preview-tree')
  await expect(tree).toContainText('المشروع الأول')
  await expect(tree).toContainText('المراسلات')
  await expect(dialog(page).locator('.issue-table')).toContainText('escape.txt')
  const before = await api(request, `folders/${old.id}/`)
  expect(before.total_folders).toBe(0)

  // ── Commit ─────────────────────────────────────────────────────────────────
  await confirm.click()
  await expect(dialog(page).locator('a[download]')).toBeVisible({
    timeout: 120_000,
  })
  await dialog(page).locator('.modal-footer .btn-primary').click()
  await expect(dialog(page)).toHaveCount(0)
  const after = await api(request, `folders/${old.id}/`)
  expect(after.total_folders).toBe(3)
  expect(after.total_documents).toBe(2)

  // ── Move a file ────────────────────────────────────────────────────────────
  const { segments } = await api(request, 'folders/resolve_path/', {
    path: `${ROOT} > العقود > 2024 > المشروع الأول > المراسلات`,
  })
  const project = segments[3].id
  const letters = segments[4].id
  await page.goto(`/folders/${letters}`)
  const letter = row(page, 'letter one')
  await letter.locator('input[type=checkbox]').check()
  await page.locator('.selection-bar .btn-primary').click()
  await dialog(page).locator('input[type=search]').fill('المشروع الأول')
  // Earlier runs left folders of the same name behind.
  await dialog(page).locator('.hit', { hasText: ROOT }).first().click()
  await expect(dialog(page).locator('dl')).toContainText('المشروع الأول')
  await dialog(page).locator('.modal-footer .btn-primary').click()
  await expect(letter).toHaveCount(0)
  await page.goto(`/folders/${project}`)
  await expect(row(page, 'letter one')).toBeVisible()

  // ── Drag it back, then undo ────────────────────────────────────────────────
  await row(page, 'letter one').dragTo(row(page, 'المراسلات'))
  await expect(row(page, 'letter one')).toHaveCount(0)
  await page.locator('pngx-toast button.btn-outline-secondary').first().click()
  await expect(row(page, 'letter one')).toBeVisible()

  // ── Rename a folder in place ───────────────────────────────────────────────
  await row(page, 'المراسلات').locator('input[type=checkbox]').check()
  await page.keyboard.press('F2')
  await page.locator('#rename-field').fill('الخطابات')
  await page.keyboard.press('Enter')
  await expect(row(page, 'الخطابات')).toBeVisible()
  // Straight from the address, with the whole path above it.
  await page.goto(`/folders/${letters}`)
  for (const name of [ROOT, 'العقود', '2024', 'المشروع الأول', 'الخطابات']) {
    await expect(page.locator('.breadcrumb')).toContainText(name)
  }

  // ── To the trash and back ──────────────────────────────────────────────────
  await page.goto(`/folders/${old.id}`)
  await row(page, '2024').locator('input[type=checkbox]').check()
  await page.keyboard.press('Delete')
  await page.locator('.app-dialog .btn-danger').click()
  await expect(row(page, '2024')).toHaveCount(0)
  await page.goto('/trash')
  const trashed = page.locator('pngx-trashed-folders tr', { hasText: ROOT })
  await trashed.locator('.btn-outline-secondary').click()
  await expect(trashed).toHaveCount(0)
  const restored = await api(request, `folders/${old.id}/`)
  expect(restored.total_documents).toBe(2)
})

test('the tree can be used with the keyboard alone', async ({
  page,
  playwright,
  baseURL,
}) => {
  const request = await playwright.request.newContext({ baseURL })
  const name = `لوحة ${run}`
  const top = await api(request, 'folders/', { name, parent: null })
  await api(request, 'folders/', { name: 'داخل', parent: top.id })
  await signIn(page)
  await page.goto('/folders')
  const tree = page.locator('.folders-tree [role=tree]')
  const line = tree.locator('[role=treeitem]', { hasText: name })
  await expect(line).toHaveAttribute('aria-expanded', 'false')
  await line.focus()
  const rtl = (await page.locator('html').getAttribute('dir')) === 'rtl'
  await page.keyboard.press(rtl ? 'ArrowLeft' : 'ArrowRight')
  await expect(line).toHaveAttribute('aria-expanded', 'true')
  await expect(
    tree.locator('[role=treeitem]', { hasText: 'داخل' }).first()
  ).toBeVisible()
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('Enter')
  await expect(page.locator('.breadcrumb')).toContainText('داخل')
  // Open branches are remembered.
  await page.reload()
  await expect(line).toHaveAttribute('aria-expanded', 'true')
})
