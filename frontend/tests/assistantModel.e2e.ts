import { test, expect } from '@playwright/test'

test('choose a separate conversation model, recover from a rejected choice and follow the Director again', async ({
  page,
}) => {
  const director = '/models/director'
  const other = '/models/tools'
  let choice = ''
  const choices: string[] = []
  function selection() {
    return {
      follows: !choice,
      current: choice || director,
      options: [director, other].map((id) => ({ id, label: id.split('/').pop(), kind: 'folder' })),
    }
  }
  const response = await page.request.get('/api/models')
  const models = await response.json()
  await page.route('**/api/models', async (route) => {
    await route.fulfill({
      response,
      json: { ...models, llm: { ...models.llm, current: director }, assistant: selection() },
    })
  })
  await page.route('**/api/model', async (route) => {
    const body = route.request().postDataJSON()
    expect(Object.keys(body)).toEqual(['assistant'])
    choices.push(body.assistant)
    if (body.assistant !== other && body.assistant !== '') {
      await route.fulfill({ status: 400, json: { detail: 'Unknown model' } })
      return
    }
    choice = body.assistant
    await route.fulfill({ json: { llm: { current: director }, assistant: selection() } })
  })
  await page.goto('/')
  const openModels = page.locator('#studio-shortcuts').getByText('Models')
  await openModels.click()
  await page.locator('#settings-nav [data-section=ai]').click()
  const picker = page.locator('#setupsheet .assistant-model')
  const select = picker.getByLabel('AI agent')
  const apply = picker.getByRole('button')
  await expect(select).toHaveValue('')
  await select.selectOption(other)
  await expect(select).toHaveValue(other)
  await page.keyboard.press('Escape')
  await openModels.click()
  await page.locator('#settings-nav [data-section=ai]').click()
  await expect(select).toHaveValue(other)
  await select.selectOption('custom')
  await picker.locator('input').fill('/models/unavailable')
  await apply.click()
  await expect(page.locator('#setupsheet').getByRole('alert')).toBeVisible()
  expect(choice).toBe(other)
  await select.selectOption('')
  await expect.poll(() => choice).toBe('')
  await expect(page.locator('#setupsheet').getByRole('alert')).toHaveCount(0)
  expect(choices).toEqual([other, '/models/unavailable', ''])
  await expect(select).toBeEnabled()
  expect(choice).toBe('')
})

test('pick independent roles in Models and check a Hugging Face revision before installing', async ({
  page,
}) => {
  const rows = ['Cast', 'Planner', 'Listener'].map((label) => ({
    id: '/models/' + label,
    label,
    kind: 'folder',
    audio: label === 'Listener',
  }))
  const response = await page.request.get('/api/models')
  const original = await response.json()
  const chosen = { llm: rows[0].id, assistant: '', reviewer: '' }
  const repo = 'example/test-instruct'
  const revision = 'c'.repeat(40)
  let downloads = 0
  let reportedBytes = false
  function models() {
    function role(key: keyof typeof chosen) {
      return { current: chosen[key] || chosen.llm, follows: !chosen[key], options: rows }
    }
    return { ...original, llm: role('llm'), assistant: role('assistant'), reviewer: role('reviewer') }
  }
  await page.route('**/api/models', (route) => route.fulfill({ json: models() }))
  await page.route('**/api/model', (route) => {
    Object.assign(chosen, route.request().postDataJSON())
    return route.fulfill({ json: models() })
  })
  await page.route('**/api/chat-hub/**', (route) => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/search')) return route.fulfill({ json: [repo] })
    if (path.endsWith('/inspect'))
      return route.fulfill({
        json: { repo, revision, size: 1200000000, runtime: 'mlx', licence: 'mit', chat: true },
      })
    if (path.endsWith('/download')) {
      expect(route.request().postDataJSON()).toEqual({ repo, revision })
      downloads++
      rows.push({ id: '/models/New', label: 'New', kind: 'folder', audio: false })
      return route.fulfill({
        json: { state: 'running', phase: 'validate', repo, size: 1200000000, downloaded: 600000000 },
      })
    }
    if (downloads && !reportedBytes) {
      reportedBytes = true
      return route.fulfill({
        json: { state: 'running', phase: 'download', repo, size: 1200000000, downloaded: 600000000 },
      })
    }
    return route.fulfill({ json: { state: downloads ? 'done' : 'idle', repo, folder: '/models/New' } })
  })
  await page.goto('/')
  await page.locator('#activitybtn').click()
  const pop = page.locator('#modelpop')
  await pop.getByLabel('AI agent').selectOption(rows[1].id)
  await expect.poll(() => chosen.assistant).toBe(rows[1].id)
  await pop.getByLabel('Reviewer', { exact: true }).selectOption(rows[2].id)
  await expect(pop.getByText('Reviews evidence and listens to audio.')).toBeVisible()
  await expect(pop.locator('#m-llm')).toHaveValue(rows[0].id)
  await page.locator('#setupbtn').click()
  await expect(page.locator('#assistant-model')).toHaveValue(rows[1].id)
  await expect(page.locator('#reviewer-model')).toHaveValue(rows[2].id)
  await page.locator('#setupsheet').getByRole('button', { name: 'Add model', exact: true }).click()
  await page.locator('.overview').getByText('Search Hugging Face').click()
  const hub = page.locator('.chat-hub')
  await expect(hub.getByRole('searchbox')).toBeVisible()
  await page.locator('#settings-nav [data-section=ai]').click()
  await page.locator('#llm-model').selectOption('online')
  await expect(hub.getByRole('combobox')).toHaveValue('llm')
  await expect(hub.getByRole('searchbox')).toBeFocused()
  await hub.getByRole('searchbox').fill(repo)
  await hub.getByRole('button', { name: 'Search' }).click()
  await expect(hub.getByText(/1.20 GB/)).toBeVisible()
  await expect(hub.getByRole('combobox', { name: /Runtime for/ })).toHaveCount(0)
  expect(downloads).toBe(0)
  await hub.getByRole('button', { name: 'Download', exact: true }).click()
  const validation = hub.getByRole('progressbar', { name: 'Checking configuration and reply format' })
  await expect(validation).toBeVisible()
  await expect(validation).not.toHaveAttribute('value')
  await expect(hub.getByRole('progressbar', { name: 'Downloading' })).toHaveAttribute('value', '0.5')
  await expect(hub.getByText(/600 MB \/ 1.20 GB/)).toBeVisible()
  const use = hub.getByRole('button', { name: 'Use as Director' })
  await expect(use).toBeVisible()
  expect(chosen.llm).toBe(rows[0].id)
  await use.click()
  await expect(hub.getByText('In use')).toBeVisible()
  await expect(page.locator('#llm-model')).toHaveValue('/models/New')
  await page.locator('#settings-nav [data-section=library]').click()
  await expect(page.locator('[data-folder="/models/New"] .assignment')).toHaveText(['Director'])
  await expect.poll(() => chosen.llm).toBe('/models/New')
  expect(chosen).toEqual({ llm: '/models/New', assistant: rows[1].id, reviewer: rows[2].id })
})

test('search examples inspect each result and audio searches keep the typed query', async ({ page }) => {
  await page.route('**/api/chat-hub/search?*', (route) =>
    route.fulfill({ json: ['example/chat', 'example/base', 'example/unsupported', 'example/more'] }),
  )
  await page.route('**/api/chat-hub/inspect?*', (route) => {
    const repo = new URL(route.request().url()).searchParams.get('repo')
    if (repo === 'example/unsupported')
      return route.fulfill({ status: 400, json: { detail: 'Unsupported format' } })
    return route.fulfill({
      json: {
        repo,
        revision: 'a'.repeat(40),
        size: 500000000,
        chat: repo !== 'example/base',
        runtime: 'mlx',
        licence: 'mit',
      },
    })
  })
  await page.route('**/api/hub/search?*', (route) =>
    route.fulfill({ json: { searchable: true, rows: [], matches: [] } }),
  )
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  await page.locator('#setupsheet').getByRole('button', { name: 'Add model', exact: true }).click()
  await page.locator('.overview').getByText('Search Hugging Face').click()
  const hub = page.locator('.chat-hub')
  await hub.getByRole('button', { name: 'Qwen3' }).click()
  await expect(hub.getByText(/No chat template/)).toBeVisible()
  await expect(hub.getByText('Unsupported format')).toBeVisible()
  await expect(hub.getByRole('button', { name: 'Download', exact: true })).toHaveCount(2)
  const only = hub.getByRole('checkbox', { name: 'Compatible only' })
  await only.check()
  await expect(hub.getByText('Unsupported format')).toHaveCount(0)
  await expect(hub.getByRole('button', { name: 'Download', exact: true })).toHaveCount(2)
  await only.uncheck()
  await expect(hub.getByText('Unsupported format')).toBeVisible()
  await hub.getByRole('button', { name: 'Show more results' }).click()
  await expect(hub.getByText('example/more')).toBeVisible()
  await hub.getByRole('searchbox').fill('voice sample')
  await expect(hub.locator('.result')).toHaveCount(0)
  await hub.getByRole('combobox').selectOption('speech')
  const request = page.waitForRequest('**/api/hub/search?task=speech&q=voice%20sample')
  await hub.getByRole('button', { name: 'Search' }).click()
  await request
  await expect(page.locator('#hubq')).toHaveValue('voice sample')
})

test('a model with several compatible runtimes can be downloaded with another one, and its setup shown', async ({
  page,
}) => {
  const repo = 'example/vision-chat'
  const revision = 'd'.repeat(40)
  const sent: object[] = []
  let state = 'idle'
  await page.route('**/api/chat-hub/**', (route) => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/search'))
      return route.fulfill({ json: [repo, 'example/text-only', 'example/installed'] })
    if (path.endsWith('/inspect')) {
      const asked = new URL(route.request().url()).searchParams.get('repo')
      const runtimes = asked === 'example/text-only' ? {} : { runtimes: ['mlx-vlm', 'mlx-lm'] }
      const installed =
        asked === 'example/installed' ? { installed: true, folder: '/models/installed' } : {}
      return route.fulfill({
        json: {
          repo: asked,
          revision,
          size: 900000000,
          runtime: 'mlx-vlm',
          licence: 'mit',
          chat: true,
          ...runtimes,
          ...installed,
        },
      })
    }
    if (path.endsWith('/download')) {
      sent.push(route.request().postDataJSON())
      state = 'running'
      return route.fulfill({ json: { state, repo, size: 900000000, downloaded: 0 } })
    }
    // once the weights are in, the chosen runtime is set up
    return route.fulfill({
      json: sent.length ? { state, repo, phase: 'setup', runtime: 'mlx-lm' } : { state, repo },
    })
  })
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  await page.locator('#setupsheet').getByRole('button', { name: 'Add model', exact: true }).click()
  await page.locator('.overview').getByText('Search Hugging Face').click()
  const hub = page.locator('.chat-hub')
  await hub.getByRole('searchbox').fill('vision')
  await hub.getByRole('button', { name: 'Search' }).click()
  const runtime = hub.getByRole('combobox', { name: 'Runtime for ' + repo })
  await expect(runtime).toHaveValue('mlx-vlm')
  await expect(runtime.locator('option')).toHaveText(['MLX-VLM (recommended)', 'MLX-LM'])
  await expect(hub.getByRole('combobox', { name: 'Runtime for example/text-only' })).toHaveCount(0)
  await expect(hub.getByRole('combobox', { name: 'Runtime for example/installed' })).toHaveCount(0)
  // single-runtime and installed rows are checked like the others: no checking line is left behind
  await expect(hub.locator('.result')).toHaveCount(3)
  await expect(hub.getByText('Checking compatibility…')).toHaveCount(0)
  await expect(hub.locator('.result').filter({ hasText: 'example/installed' })).toContainText('Installed')
  await runtime.selectOption('mlx-lm')
  await expect(hub.locator('.result').first()).toContainText('MLX-LM')
  await hub.locator('.result').first().getByRole('button', { name: 'Download', exact: true }).click()
  await expect.poll(() => sent).toEqual([{ repo, revision, runtime: 'mlx-lm' }])
  await expect(runtime).toBeDisabled() // the busy guard holds while the download runs
  await expect(hub.locator('.transfer')).toContainText('Setting up MLX-LM · ' + repo)
})

test('local language models share the library filter and saved roles without a plugin', async ({
  page,
}) => {
  const result = await (await page.request.get('/api/models')).json()
  const folder = '/models/chat/'
  const rows = [
    { label: 'Gemma 4 E2B', weight_bytes: 3550670554, loaded: true, runtime: 'mlx-vlm' },
    { label: 'Director 4B', weight_bytes: 4700000000, audio: true },
    { label: 'Unplugged', weight_bytes: null },
  ].map((row) => ({ ...row, kind: 'folder', id: folder + (row.label === 'Director 4B' ? 'MOSS 4B' : row.label) }))
  const selected = { assistant: rows[0].id, llm: rows[1].id, reviewer: '' }
  function models() {
    const role = (key: keyof typeof selected) => ({
      current: selected[key] || selected.llm,
      follows: !selected[key],
      options: rows,
    })
    return { ...result, assistant: role('assistant'), llm: role('llm'), reviewer: role('reviewer') }
  }
  await page.route('**/api/models', (route) => route.fulfill({ json: models() }))
  await page.route('**/api/model', (route) => {
    Object.assign(selected, route.request().postDataJSON())
    return route.fulfill({ json: models() })
  })
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  const sheet = page.locator('#setupsheet')
  const local = sheet.getByRole('region', { name: 'Local language models' })
  const gemma = local.locator('[data-folder]').filter({ hasText: 'Gemma 4 E2B' })
  await expect(gemma.locator('.assignment')).toHaveText(['AI agent'])
  await expect(gemma).toContainText('3.55 GB of weights')
  await expect(gemma).toContainText('Loaded in memory')
  await expect(gemma).toContainText('Runs with MLX-VLM')
  let requests = 0
  await page.route('**/api/models/test', (route) => {
    expect(route.request().postDataJSON()).toEqual({ path: rows[0].id })
    return route.fulfill({ json: { tools: ++requests === 2 } })
  })
  const check = gemma.getByRole('button', { name: 'Test model' })
  await expect(gemma).toContainText('No tools will run')
  await check.click()
  await expect(gemma.getByRole('status')).toContainText('Reply verified')
  await check.click()
  await expect(gemma.getByRole('status')).toContainText('valid tool call')
  await expect(gemma.locator('.assignment')).toHaveText(['AI agent'])
  await expect(local.getByRole('button', { name: 'Test model' })).toHaveCount(2)
  await expect(local.locator('[data-folder]').filter({ hasText: 'Director 4B' })).not.toContainText('Runs with')
  await gemma.locator('summary').click()
  await expect(gemma.getByText(rows[0].id, { exact: true })).toBeVisible()
  await expect(local.getByRole('combobox')).toHaveCount(0)
  await expect(
    local.locator('[data-folder]').filter({ hasText: 'Unplugged' }).getByRole('button', { name: 'Manage roles in AI models' }),
  ).toHaveCount(0)
  await expect(local.locator('[data-folder]')).toHaveCount(3)
  const filter = sheet.getByRole('searchbox', { name: /Filter this library/ })
  await filter.fill('gemma-4-e2b')
  await expect(local.locator('[data-folder]')).toHaveCount(1)
  await expect(sheet.getByText('No matching models')).toHaveCount(0)
  await gemma.getByRole('button', { name: 'Manage roles in AI models' }).click()
  await expect(page.locator('#assistant-model')).toBeFocused()
  await page.locator('#reviewer-model').selectOption(rows[0].id)
  await expect(page.locator('#reviewer-model')).toHaveValue(rows[0].id)
  await page.locator('#settings-nav [data-section=library]').click()
  await expect(gemma.locator('.assignment')).toHaveText(['AI agent', 'Reviewer'])
  await page.locator('#settings-nav [data-section=ai]').click()
  await page.locator('#reviewer-model').selectOption('')
  await page.locator('#settings-nav [data-section=library]').click()
  await expect(gemma.locator('.assignment')).toHaveText(['AI agent'])
  await filter.fill('reviewer')
  await expect(local.getByText('Director 4B', { exact: true })).toBeVisible()
  await filter.clear()
  rows.push({
    label: 'New folder',
    id: folder + 'New folder',
    weight_bytes: 3000000000,
    audio: false,
    kind: 'folder',
  })
  await sheet.getByRole('button', { name: 'Refresh local models' }).click()
  await expect(local.getByText('New folder', { exact: true })).toBeVisible()
  expect(selected).toEqual({ assistant: rows[0].id, llm: rows[1].id, reviewer: '' })
})

test('repair an installed model runtime without a weight download or role change', async ({ page }) => {
  const models = await (await page.request.get('/api/models')).json()
  const model = {
    id: '/models/Local',
    label: 'Local',
    runtime: 'mlx-vlm',
    needs_setup: true,
    weight_bytes: 123,
  }
  const calls: string[] = []
  await page.route('**/api/models', (route) =>
    route.fulfill({
      json: {
        ...models,
        llm: { ...models.llm, options: [model] },
      },
    }),
  )
  await page.route('**/api/chat-hub/**', (route) => {
    const req = route.request()
    const repo = 'example/local'
    if (req.url().includes('/search?')) return route.fulfill({ json: [repo] })
    if (req.url().includes('/inspect?'))
      return route.fulfill({
        json: {
          repo,
          revision: 'a'.repeat(40),
          runtime: model.runtime,
          installed: true,
          folder: model.id,
          chat: true,
          size: model.weight_bytes,
        },
      })
    if (req.method() === 'POST') {
      calls.push(new URL(req.url()).pathname)
      expect(req.postDataJSON()).toEqual({ runtime: 'mlx-vlm' })
      model.needs_setup = false
    }
    return route.fulfill({ json: { state: model.needs_setup ? 'idle' : 'done' } })
  })
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  const row = page.locator('[data-folder="/models/Local"]')
  await expect(row.getByRole('button', { name: 'Set up MLX-VLM' })).toBeEnabled()
  await page.locator('#setupsheet').getByRole('button', { name: 'Add model', exact: true }).click()
  await page.locator('.overview').getByText('Search Hugging Face').click()
  const hub = page.locator('.chat-hub')
  await hub.getByRole('searchbox').fill('example/local')
  await hub.getByRole('button', { name: 'Search' }).click()
  await expect(hub.getByRole('button', { name: 'Use as AI agent' })).toHaveCount(0)
  await hub.getByRole('button', { name: 'Set up MLX-VLM' }).click()
  await expect(hub.getByRole('button', { name: 'Use as AI agent' })).toBeEnabled()
  await page.locator('#settings-nav [data-section=library]').click()
  await expect(row.getByRole('button', { name: 'Manage roles in AI models' })).toBeEnabled()
  expect(calls).toEqual(['/api/chat-hub/setup'])
})

test('the Director’s local model translates only once the library’s Language group opts in', async ({
  page,
}) => {
  const result = await (await page.request.get('/api/models')).json()
  const options = [
    { id: '/models/chat/MOSS 4B', label: 'Director 4B', weight_bytes: 4700000000, kind: 'folder' },
  ]
  let local = false
  const sent: unknown[] = []
  const models = () => ({
    ...result,
    llm: { current: options[0].id, options },
    reviewer: { current: options[0].id, follows: true, options },
    assistant: { current: options[0].id, follows: true, options },
    translation: { local },
  })
  await page.route('**/api/models', (route) => route.fulfill({ json: models() }))
  await page.route('**/api/model', (route) => {
    const body = route.request().postDataJSON()
    sent.push(body)
    local = body.local_translation
    return route.fulfill({ json: models() })
  })
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  const language = page.locator('#setupsheet .capgroup[data-capability="language"]')
  const toggle = page.getByRole('checkbox', { name: /Translate with the Director’s local model/ })
  const moss = language.locator('[data-folder="/models/chat/MOSS 4B"]')
  await expect(moss.getByRole('listitem')).toHaveText(['Chat'])
  await page.locator('#settings-nav [data-section=ai]').click()
  await expect(toggle).not.toBeChecked()
  await toggle.check()
  await expect.poll(() => sent).toEqual([{ local_translation: true }])
  await page.locator('#settings-nav [data-section=library]').click()
  const filter = page.getByRole('searchbox', { name: /Filter this library/ })
  await filter.fill('Translation')
  await expect(moss.getByRole('listitem')).toHaveText(['Chat', 'Translation'])
  await filter.clear()
  await page.locator('#settings-nav [data-section=ai]').click()
  await toggle.uncheck()
  await expect.poll(() => sent).toEqual([{ local_translation: true }, { local_translation: false }])
  await page.locator('#settings-nav [data-section=library]').click()
  await expect(moss.getByRole('listitem')).toHaveText(['Chat'])
})
