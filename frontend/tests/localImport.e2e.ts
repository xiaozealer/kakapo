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
  await page.route('**/api/models/local/inspect', (route) =>
    route.fulfill({
      json: {
        name: 'test/chat',
        folder,
        status: 'ready',
        task: 'chat',
        runtime_name: 'Torch',
        runtime_ready: true,
        token: 'review',
        missing: [],
        revisions: [],
        bytes: 1024,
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
  await panel.getByRole('button', { name: 'Check folder' }).click()
  await expect(panel.getByText('test/chat', { exact: true })).toBeVisible()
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

test('inspect offline, test an external voice, reconnect and detach without deleting any weights', async ({
  page,
}) => {
  const id = 'local.vits-ljs'
  const folder = 'D:\\Models\\VITS'
  const models = await (await page.request.get('/api/plugins')).json()
  const base = models.plugins.find((p: { id: string }) => p.id === 'openbmb.voxcpm2')
  const calls: string[] = []
  let added = false,
    tested = false
  await page.route('**/api/plugins', (route) => {
    const external = {
      ...base,
      id,
      name: 'My voice',
      task: 'speech',
      source: 'external',
      speech: id,
      runtime: 'kakapo.transformers',
      runs_with: 'kakapo.transformers',
      default: false,
      external: { state: 'ready', tested },
      state: {
        runs_here: true,
        installed: true,
        ready: true,
        environment: { ready: true },
        weights: [{ source: 'external', present: true }],
      },
    }
    return route.fulfill({
      json: { ...models, plugins: added ? [...models.plugins, external] : models.plugins },
    })
  })
  await page.route('**/api/models/local', (route) =>
    route.fulfill({ json: { offline: true, audio: [], chat: [], snapshots: [] } }),
  )
  await page.route('**/api/models/local/**', (route) => {
    const req = route.request(),
      action = req.url().split('/').pop()!
    calls.push(action)
    if (action === 'inspect') {
      const complete = req.postDataJSON().folder === folder
      return route.fulfill({
        json: {
          token: complete ? 't' : null,
          name: 'VITS',
          task: 'speech',
          status: complete ? 'ready' : 'incomplete',
          folder,
          runtime_ready: true,
          runtime_name: 'Transformers',
          languages: [],
          needs_language: false,
          missing: complete ? [] : ['vocab.json'],
          revisions: [],
          bytes: 151000000,
          hardware: { fit: 'fits', fit_label: { en: 'Fits your hardware' } },
        },
      })
    }
    if (action === 'add') {
      expect(req.postDataJSON()).toEqual({ token: 't', name: 'My voice' })
      added = true
      return route.fulfill({ json: { id, job: 'add' } })
    }
    if (action === 'test') tested = true
    if (action === 'locate') expect(req.postDataJSON()).toEqual({ folder: 'E:\\Moved' })
    if (action === id) {
      expect(req.method()).toBe('DELETE')
      added = false
      return route.fulfill({ json: { removed: id, kept: folder } })
    }
    return route.fulfill({ json: { job: action } })
  })
  await page.route('**/api/plugins/jobs/*', (route) =>
    route.fulfill({ json: { state: 'done', result: { id } } }),
  )
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  const sheet = page.locator('#setupsheet')
  await sheet.getByRole('button', { name: 'Add model', exact: true }).click()
  await sheet.getByRole('button', { name: /Use local files/ }).click()
  const panel = sheet.locator('.import-local')
  await panel.getByLabel('Model folder').fill('D:\\Partial')
  await panel.getByRole('button', { name: 'Check folder' }).click()
  await expect(panel.getByText('vocab.json')).toBeVisible()
  await expect(panel.getByRole('button', { name: 'Add to library' })).toHaveCount(0)
  await panel.getByLabel('Model folder').fill(folder)
  await panel.getByRole('button', { name: 'Check folder' }).click()
  await expect(panel.getByText('Fits your hardware')).toBeVisible()
  await panel.getByLabel('Library name').fill('My voice')
  expect(calls).toEqual(['inspect', 'inspect'])
  await panel.getByRole('button', { name: 'Add to library' }).click()
  const row = sheet.locator('[data-plugin="' + id + '"]')
  await expect(row.getByText('Use for narration')).toHaveCount(0)
  await row.getByRole('button', { name: 'Test model' }).click()
  await expect(row.getByRole('button', { name: 'Use for narration' })).toBeVisible()
  await row.getByRole('button', { name: 'Locate folder…' }).click()
  await row.getByLabel('Model folder').fill('E:\\Moved')
  await row.getByRole('button', { name: 'Check and reconnect' }).click()
  await expect(row.getByText('Files checked.')).toBeVisible()
  await row.getByRole('button', { name: 'Remove from Kakapo…' }).click()
  await expect(row.getByText(/original files/)).toBeVisible()
  await row.getByRole('button', { name: 'Remove from Kakapo', exact: true }).click()
  await expect(row).toHaveCount(0)
  expect(calls).toEqual(['inspect', 'inspect', 'add', 'test', 'locate', id])
})
