import { test, expect } from '@playwright/test'

test('use a cached chat folder in place and verify an audio folder only after explicit selection', async ({
  page,
}) => {
  const folder = '/mnt/c/Models/my-chat'
  const audioPath = '/mnt/c/Models/my-voice'
  const id = 'openbmb.voxcpm2'
  const original = await (await page.request.get('/api/models')).json()
  const assignments: unknown[] = []
  const setups: unknown[] = []
  await page.route('**/api/models/local', (route) =>
    route.fulfill({
      json: {
        chat: [{ repo: 'test/chat', folder, runtime: 'torch' }],
        audio: [{ id, name: 'VoxCPM2', repo: 'openbmb/VoxCPM2', paths: [] }],
      },
    }),
  )
  await page.route('**/api/chat-hub/local', (route) => {
    expect(route.request().postDataJSON()).toEqual({ folder })
    return route.fulfill({ json: { folder, runtime: 'torch' } })
  })
  await page.route('**/api/model', (route) => {
    assignments.push(route.request().postDataJSON())
    return route.fulfill({ json: original })
  })
  await page.route('**/api/plugins/' + id + '/setup', (route) => {
    setups.push(route.request().postDataJSON())
    return route.fulfill({ status: 409, json: { detail: 'Setup already running' } })
  })
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  const sheet = page.locator('#setupsheet')
  await sheet.getByRole('button', { name: 'Add model', exact: true }).click()
  await sheet.getByRole('button', { name: 'Use local files' }).click()
  const panel = sheet.locator('.import-local')
  await panel.getByLabel('Found in Hugging Face cache').selectOption(folder)
  expect(assignments).toEqual([])
  await panel.getByRole('button', { name: 'Use this folder' }).click()
  await expect(panel.getByRole('status')).toHaveText('Using this folder.')
  expect(assignments).toEqual([{ assistant: folder }])
  await panel.getByLabel('Use files for').selectOption(id)
  const input = panel.getByLabel('Model folder')
  await expect(input).toHaveValue('')
  await input.fill(audioPath)
  await expect(panel).toContainText('contacts Hugging Face')
  expect(setups).toEqual([])
  await panel.getByRole('button', { name: 'Verify and copy' }).click()
  await expect.poll(() => setups).toEqual([{ folder: audioPath }])
})
