import { test, expect } from '@playwright/test'

test('My models confirms cache removal and refreshes the on-disk inventory', async ({ page }) => {
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  const sheet = page.locator('#setupsheet')
  await expect(sheet.getByRole('heading', { name: 'My models' })).toBeVisible()
  await expect(sheet.getByRole('button', { name: /Browse & install|Manage downloads/ })).toHaveCount(0)
  await expect(sheet.getByText('Kakapo Director 0.8B', { exact: true })).toHaveCount(0)
  await sheet.getByRole('button', { name: 'Add model', exact: true }).click()
  await expect(
    sheet.locator('[data-plugin="kakapo.director-0.8b"]').getByRole('button', { name: 'Download' }),
  ).toBeVisible()
  await sheet.locator('.overview').getByText('My models').click()
  await sheet.getByRole('button', { name: 'Review files' }).click()
  const storage = sheet.locator('.cleanup')
  await expect(storage.getByRole('button', { name: 'Download', exact: true })).toHaveCount(0)
  const row = storage.locator('.setrow').filter({ hasText: 'old/example' })
  await row.locator('summary').click()
  await expect(row).toContainText('models--old--example')
  await row.getByRole('button', { name: 'Delete cache' }).click()
  await page.locator('#alertno').click()
  await expect(row).toBeVisible()
  await row.getByRole('button', { name: 'Delete cache' }).click()
  await page.locator('#alertyes').click()
  await expect(sheet.getByRole('status').filter({ hasText: 'Removed old/example · 1 MiB' })).toBeVisible()
  await sheet.getByRole('button', { name: 'Refresh local models' }).click()
  await expect(sheet.getByText('old/example')).toHaveCount(0)
  await expect(sheet.getByRole('button', { name: 'Review files' })).toHaveCount(0)
})

test('an assigned model has one uninstall action, warns before deletion and can be downloaded again', async ({
  page,
}) => {
  const id = 'kakapo.director-0.8b'
  const name = 'Kakapo Director 0.8B'
  const row = {
    id: 'inventory-id',
    name,
    kind: 'plugin',
    plugin: id,
    bytes: 2 ** 30,
    paths: ['/models/director'],
    roles: ['director'],
    blocked: '',
  }
  let installed = true
  const inventory = () => ({ rows: installed ? [row] : [], bytes: installed ? row.bytes : 0, previous: [] })
  await page.route('**/api/models/storage', (route) => route.fulfill({ json: inventory() }))
  await page.route('**/api/models/storage/remove', (route) => {
    expect(route.request().postDataJSON()).toEqual({
      id: row.id,
      confirm_roles: true,
      confirm_folder: false,
    })
    installed = false
    return route.fulfill({ json: { ...inventory(), removed_bytes: row.bytes } })
  })
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  const sheet = page.locator('#setupsheet')
  const uninstall = sheet.getByRole('button', { name: 'Uninstall ' + name })
  await expect(uninstall).toHaveCount(1)
  await uninstall.click()
  await expect(page.getByText(/reset affected roles/)).toBeVisible()
  await page.locator('#alertno').click()
  expect(installed).toBe(true)
  await uninstall.click()
  await page.locator('#alertyes').click()
  await expect(uninstall).toHaveCount(0)
  await sheet.getByRole('button', { name: 'Add model', exact: true }).click()
  await expect(
    sheet.locator('[data-plugin="' + id + '"]').getByRole('button', { name: 'Download' }),
  ).toBeVisible()
})
