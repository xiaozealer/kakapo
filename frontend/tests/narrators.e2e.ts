import { expect, test, type Page } from '@playwright/test'

const option = (over: object) => ({
  about: { en: 'Speaks in a cloned voice.', zh: '用克隆的声音朗读。' },
  way: 'download',
  ready: false,
  setting_up: false,
  measured: false,
  fit: 'fits',
  fit_label: { en: 'Should fit', zh: '应该放得下' },
  makes_voices: false,
  licence: { name: 'Apache-2.0', url: 'https://example.com/licence', commercial_use: 'yes', note: null },
  ...over,
})
const light = option({
  plugin: 'test.light',
  speech: 'light',
  name: 'Light',
  download_mb: 2300,
  memory_gb: 4,
})
const tight = option({
  plugin: 'openbmb.voxcpm2',
  speech: 'voxcpm2',
  name: 'VoxCPM2',
  download_mb: 4960,
  memory_gb: 8,
  fit: 'tight',
  fit_label: { en: 'Tight on memory', zh: '内存紧张' },
})
const large = option({
  plugin: 'test.large',
  speech: 'large',
  name: 'Large',
  download_mb: 22730,
  memory_gb: 27,
  measured: true,
  fit: 'too_large',
  fit_label: { en: 'Exceeds memory budget', zh: '超出内存预算' },
})
const server = option({
  plugin: 'fishaudio.drama3',
  speech: 'drama3',
  name: 'Fish Audio Drama 3',
  way: 'server',
  download_mb: 0,
  memory_gb: null,
  fit: null,
  fit_label: { en: 'Depends on server', zh: '取决于服务' },
})

// A computer where nothing narrates yet. Nothing reaches a real set-up or the engine.
async function firstRun(
  page: Page,
  { options = [light, tight, large, server], zh = false, connected = false } = {},
) {
  if (zh) await page.addInitScript(() => localStorage.setItem('studio.lang', 'zh'))
  const calls = { setups: [] as unknown[], switches: [] as unknown[], searches: 0 }
  const refuse = { detail: '' }
  const models = await (await page.request.get('/api/models')).json()
  models.speech.options = models.speech.options.map((o: { id: string }) => ({
    ...o,
    available: connected && o.id === 'drama3',
    server: o.id === 'drama3',
  }))
  if (connected && !models.speech.options.some((o: { id: string }) => o.id === 'drama3'))
    models.speech.options.push({ id: 'drama3', label: 'Fish Audio Drama 3', available: true, server: true })
  await page.route('**/api/models', (route) => route.fulfill({ json: models }))
  await page.route('**/api/narrators', (route) =>
    route.fulfill({
      json: { memory: { where: 'mac', name: '', total_gb: 10, room_gb: 7 }, current: 'voxcpm2', options },
    }),
  )
  await page.route('**/api/model', (route) => {
    calls.switches.push(route.request().postDataJSON())
    if (refuse.detail) return route.fulfill({ status: 503, json: { detail: refuse.detail } })
    return route.fulfill({ json: models })
  })
  await page.route('**/api/plugins/*/setup', (route) => {
    calls.setups.push([
      new URL(route.request().url()).pathname.split('/')[3],
      route.request().postDataJSON(),
    ])
    return route.fulfill({ json: { job: 'j1' } })
  })
  await page.route('**/api/plugins/jobs/j1', (route) =>
    route.fulfill({
      json: { job: 'j1', plugin: 'openbmb.voxcpm2', state: 'running', frac: 0.1, stage: 'starting' },
    }),
  )
  await page.route('**/api/hub/search**', (route) => {
    calls.searches++
    return route.fulfill({ json: { rows: [], matches: null } })
  })
  await page.goto('/')
  return { calls, refuse, dialog: page.locator('dialog.narrator-setup') }
}

test('the first run compares narrators, with nothing chosen and each fit in words', async ({ page }) => {
  const { calls, dialog } = await firstRun(page)
  await expect(dialog).toBeVisible()
  await expect(dialog).toContainText('This Mac has 10 GB of memory, about 7 GB for models.')
  const rows = dialog.getByRole('radio')
  await expect(rows).toHaveCount(4)
  for (let i = 0; i < 4; i++) await expect(rows.nth(i)).not.toBeChecked()
  await expect(dialog.locator('.fit')).toHaveText([
    'Should fit',
    'Tight on memory',
    'Exceeds memory budget',
    'Depends on server',
  ])
  // The label is part of the option's own name, for a screen reader.
  await expect(dialog.getByRole('radio', { name: /Large.*Exceeds memory budget/s })).toBeVisible()
  await expect(dialog.locator('[data-narrator="test.large"]')).toContainText('22.7 GB download')
  await expect(dialog.locator('[data-narrator="fishaudio.drama3"]')).not.toContainText(' GB')
  await expect(dialog.locator('.sh-foot .primary')).toBeDisabled()
  expect(calls.setups).toEqual([])
})

test('only the chosen model is downloaded, after its licence is accepted', async ({ page }) => {
  const { calls, dialog } = await firstRun(page)
  await dialog.getByRole('radio', { name: /Light/ }).check()
  await dialog.getByRole('checkbox').check()
  await dialog.getByRole('radio', { name: /VoxCPM2/ }).check()
  const go = dialog.getByRole('button', { name: 'Download and use' })
  await expect(dialog.getByRole('checkbox')).not.toBeChecked() // another model, another licence
  await expect(go).toBeDisabled()
  await dialog.getByRole('checkbox').check()
  await go.click()
  await expect(dialog).toHaveCount(0)
  await expect(page.locator('#setupsheet')).toBeVisible()
  await expect.poll(() => calls.setups).toEqual([['openbmb.voxcpm2', { narrate: true }]])
})

test('skipping downloads nothing and is not asked again on the next visit', async ({ page }) => {
  const { calls, dialog } = await firstRun(page)
  await dialog.getByRole('button', { name: 'Not now' }).click()
  await expect(dialog).toHaveCount(0)
  const asked = page.waitForResponse('**/api/models')
  await page.reload()
  await asked
  await page.locator('#studio-shortcuts').getByText('Models').click()
  await expect(dialog).toHaveCount(0)
  // It stays within reach.
  await page.locator('#setupsheet').getByRole('button', { name: 'Add model', exact: true }).click()
  await page.locator('#setupsheet').getByRole('button', { name: 'Choose a narrator' }).click()
  await expect(dialog).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  expect(calls.setups).toEqual([])
  expect(calls.switches).toEqual([])
})

test('a connected server is offered, never taken, and a stopped one changes nothing', async ({ page }) => {
  const { calls, refuse, dialog } = await firstRun(page, {
    options: [{ ...server, ready: true }, light],
    connected: true,
  })
  await expect(dialog).toBeVisible()
  expect(calls.switches).toEqual([])
  refuse.detail = 'Start the local server on port 8021.'
  await dialog.getByRole('radio', { name: /Drama 3/ }).check()
  await expect(dialog.getByRole('checkbox')).toHaveCount(0)
  await dialog.getByRole('button', { name: 'Use for narration' }).click()
  await expect(dialog.getByRole('alert')).toContainText('Your narrator was not changed.')
  refuse.detail = ''
  await dialog.getByRole('button', { name: 'Use for narration' }).click()
  await expect(dialog).toHaveCount(0)
  expect(calls.switches).toEqual([{ speech: 'drama3' }, { speech: 'drama3' }])
  expect(calls.setups).toEqual([])
})

test('a server still to set up leads to its row, and the search starts with compatible models', async ({
  page,
}) => {
  const { calls, dialog } = await firstRun(page)
  await dialog.getByRole('radio', { name: /Drama 3/ }).check()
  await dialog.getByRole('button', { name: 'Connect…' }).click()
  const sheet = page.locator('#setupsheet')
  await expect(sheet.locator('[data-plugin="fishaudio.drama3"]')).toBeVisible()
  await sheet.getByRole('button', { name: 'Choose a narrator' }).click()
  await dialog.getByRole('button', { name: 'Find other compatible speech models' }).click()
  const search = page.locator('#hubsheet')
  await expect(search).toBeVisible()
  await expect(search.getByLabel('Compatible only')).toBeChecked()
  await expect.poll(() => calls.searches).toBeGreaterThan(0)
  expect(calls.setups).toEqual([])
})

test('the chooser is in Chinese and fits a narrow window', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 700 })
  const { dialog } = await firstRun(page, { zh: true })
  await expect(dialog.getByRole('heading', { name: '选择旁白模型' })).toBeVisible()
  await expect(dialog.locator('.fit')).toHaveText(['应该放得下', '内存紧张', '超出内存预算', '取决于服务'])
  await dialog.getByRole('radio', { name: /VoxCPM2/ }).check()
  await expect(dialog.getByRole('button', { name: '下载并使用' })).toBeDisabled()
  await expect(dialog.getByRole('button', { name: '暂不' })).toBeInViewport()
  expect(await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true)
})

test('opening local files from the narrator chooser does not select or download anything', async ({
  page,
}) => {
  const { calls, dialog } = await firstRun(page)
  await dialog.getByRole('button', { name: /Already downloaded/ }).click()
  await expect(dialog).toHaveCount(0)
  await expect(page.locator('#setupsheet .import-local').getByLabel('Model folder')).toBeVisible()
  expect(calls.setups).toEqual([])
  expect(calls.switches).toEqual([])
  expect(calls.searches).toBe(0)
})
