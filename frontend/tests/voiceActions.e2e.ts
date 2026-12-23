import { expect, test, type Page } from '@playwright/test'

const panel = '#assistant-panel'
const palette = 'dialog.palette'
async function choose(page: Page, name: string) {
  await page.keyboard.press('Control+k')
  const sheet = page.locator(palette)
  await sheet.getByRole('combobox').fill(name)
  await sheet.getByRole('option').first().click()
  return sheet
}

test('casting pool preview and undo leave the saved chapter unchanged', async ({ page, request }) => {
  const upload = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'Guest list.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Registration\n\nThe doors are open.\n'),
      },
    },
  })
  await expect(upload).toBeOK()
  const { id } = await upload.json()
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  const load = async () => (await (await request.get(url)).json()).lines
  const assistant = page.locator(panel)
  const pool = () =>
    page.evaluate(() => {
      const key = Object.keys(localStorage).find((k) => k.startsWith('studio.pool.'))
      return key && localStorage.getItem(key) ? JSON.parse(localStorage.getItem(key)!) : null
    })
  try {
    const lines = [{ text: 'The doors are open.', voice: 'NARRATOR', label: 'NARRATOR' }]
    await expect(await request.put(url + '/lines', { data: { lines } })).toBeOK()
    const before = await load()
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    await expect(page.locator('#ln0 .txt')).toContainText('The doors are open.')
    const sheet = await choose(page, 'casting_pool')
    await sheet.getByLabel('Mode *').selectOption('exclude')
    await sheet.getByLabel('Voices', { exact: true }).fill('阿明')
    await sheet.getByRole('button', { name: 'Preview in Studio' }).click()
    const apply = assistant.getByRole('button', { name: 'Apply casting pool' })
    await expect(apply).toBeVisible()
    expect(await pool()).toBeNull()
    await apply.click()
    await expect(assistant).toContainText('Casting pool updated.')
    expect(await pool()).toEqual([])
    await expect(page.locator('#poolall')).not.toBeChecked()
    await assistant.getByRole('button', { name: 'Undo', exact: true }).click()
    await expect(assistant).toContainText('Previous settings restored.')
    expect(await pool()).toBeNull()
    await expect(page.locator('#poolall')).toBeChecked()
    expect(await load()).toEqual(before)
  } finally {
    await request.delete(base)
  }
})

test('online model search opens an editable draft without sending the query', async ({ page }) => {
  const attempts: string[] = []
  await page.route('**/api/hub/search**', (route) => {
    attempts.push(route.request().url())
    return route.abort()
  })
  await page.goto('/')
  await page.locator('#projlist .pj-item').filter({ hasText: 'Music rehearsal' }).click()
  await expect(page.locator('#pjtl [data-cid=c3]')).toBeVisible()
  const sheet = await choose(page, 'online_model_search')
  await sheet.getByLabel('Task *').selectOption('speech')
  await sheet.getByLabel('Query', { exact: true }).fill('publisher/studio-trial')
  await sheet.getByRole('button', { name: 'Preview in Studio' }).click()
  const review = page.locator(panel).getByRole('button', { name: 'Review online search…' })
  await expect(review).toBeVisible()
  await expect(page.locator('#hubsheet')).not.toBeVisible()
  await review.click()
  await expect(page.locator('#hubsheet')).toBeVisible()
  await expect(page.locator('#hubq')).toHaveValue('publisher/studio-trial')
  await expect(page.locator('#hubq')).toBeEditable()
  expect(attempts).toEqual([])
})

test('an approved speech switch refreshes the direction control and undo restores it', async ({
  page,
  request,
}) => {
  // Both choices are stand-in workers from the disposable fixture. Never start
  // a setup, send a transcript, or switch to a model on the user's machine.
  const speech = async () => (await (await request.get('/api/models')).json()).speech.current
  const original = await speech()
  expect(original).toBe('2.0')
  await page.goto('/')
  await page.locator('#projlist .pj-item').filter({ hasText: 'Music rehearsal' }).click()
  await expect(page.locator('#pjtl [data-cid=c3]')).toBeVisible()
  const direction = page.locator('#m-direct')
  const picker = page.locator('#m-speech')
  await expect(direction).toHaveValue('clips')
  const sheet = await choose(page, 'switch_model')
  await sheet.getByLabel('Role *').selectOption('speech')
  await sheet.getByLabel('Model *').fill('openbmb.voxcpm2')
  await sheet.getByLabel('Direction', { exact: true }).selectOption('words')
  await sheet.getByRole('button', { name: 'Preview in Studio' }).click()
  const assistant = page.locator(panel)
  const apply = assistant.getByRole('button', { name: 'Switch model', exact: true })
  await expect(apply).toBeVisible()
  await expect(assistant).toContainText('Direction mode · words')
  expect(await speech()).toEqual(original)
  try {
    await apply.click()
    await expect(picker).toHaveValue('voxcpm2')
    await expect(direction).toHaveValue('words')
    await expect(direction).toBeDisabled()
    expect(await speech()).toEqual('voxcpm2')
    await assistant.getByRole('button', { name: 'Undo', exact: true }).click()
    await expect(picker).toHaveValue(original)
    await expect(direction).toHaveValue('clips')
    await expect(direction).toBeEnabled()
    expect(await speech()).toEqual(original)
  } finally {
    if ((await speech()) === 'voxcpm2')
      await expect(await request.post('/api/model', { data: { speech: original } })).toBeOK()
  }
})
