import { expect, test } from '@playwright/test'

test.beforeEach(async ({ page }) => {
  page.on('pageerror', (e) => {
    throw e
  })
})
test('preserve editor state while searching, generating and changing language', async ({ page }) => {
  await page.goto('/')
  await expect(page.locator('html')).toHaveClass(/studio-vue/)
  await expect(page.locator('#src')).toBeVisible()
  await page.locator('#src').fill('清晨，阳光洒在窗台上。\n“你好，世界！”阿明说。\n他听见窗外有鸟在唱歌。')
  await page.locator('#split').click()
  await expect(page.locator('.ln')).toHaveCount(3)
  const source = await page.locator('#src').elementHandle()
  await expect(page.locator('#chapter-tools')).toContainText('0 of 3 ready')
  const search = page.getByRole('searchbox', { name: 'Find text or speaker' })
  await search.fill('鸟')
  await search.press('Enter')
  await expect(page.locator('#ln2')).toHaveClass(/sel/)
  await expect(search).toBeFocused()
  await page.getByRole('button', { name: 'Next missing' }).click()
  await expect(page.locator('#ln0')).toHaveClass(/sel/)
  const gen = page.locator('#ln0 [data-act="gen"]')
  await expect(gen).toHaveAccessibleName('Generate line 1')
  await gen.click()
  await expect(gen).toHaveAccessibleName('Regenerate line 1')
  await expect(page.locator('#chapter-tools')).toContainText('1 of 3 ready')
  await expect(page.locator('#projlist .ownrow')).not.toHaveCount(0)
  expect(await source.evaluate((el) => el === document.querySelector('#src'))).toBe(true)
  await page.locator('#langsw button[lang="zh-CN"]').click()
  await expect(page.locator('#chapter-tools')).toContainText('已生成')
  await expect(gen).not.toHaveAccessibleName('Regenerate line 1')
  await expect(page.locator('#studio-tools')).toContainText('搜索')
  await page.reload()
  await expect(page.locator('#studio-tools')).toContainText('搜索')
})
test('command palette, project creation, timeline and chapter navigation', async ({ page }) => {
  await page.goto('/next/')
  await expect(page.locator('#studio-tools button')).toBeVisible()
  await expect(page.locator('#projlist .ownrow').first()).toBeVisible()
  await page.keyboard.press('Control+k')
  const input = page.getByRole('combobox', { name: /Find a chapter/ })
  await input.fill('New project')
  await input.press('Enter')
  await page.locator('#newprojname').fill('Field recording')
  await page.locator('#newprojname').press('Enter')
  await expect(page.locator('#projview')).toBeVisible()
  await expect(page.locator('#projlist .pj-item').first()).toContainText('Field recording')
  await page.locator('#projlist .ownrow').first().click()
  await expect(page.locator('#main')).toBeVisible()
  await page.locator('#projlist .pj-item').first().click()
  await expect(page.locator('#projview')).toBeVisible()
})
test('export search, stale filter, sorting, menu, and keyboard dismissal', async ({ page }) => {
  const file = {
    kind: 'book',
    name: 'Walk.mp3',
    id: 'one',
    url: '/example',
    bytes: 24000,
    made: 1,
    title: 'Walk',
    stale: false,
  }
  await page.route('**/api/exports', (route) =>
    route.fulfill({
      json: {
        books: [
          {
            book: { id: 'abc', title: 'The woods' },
            folder: '/books',
            items: [file, { ...file, id: 'two', title: 'Birch', name: 'Birch.mp3', stale: true }],
          },
        ],
        other: [],
      },
    }),
  )
  await page.goto('/next/')
  await expect(page.locator('#studio-tools button')).toBeVisible()
  await page.locator('#tab-exports').click()
  await expect(page.locator('.ex-row')).toHaveCount(2)
  await page.getByLabel('Sort files').selectOption('name')
  await expect(page.locator('.ex-row').first()).toContainText('Birch')
  await page.getByLabel('Only out of date').check()
  await expect(page.locator('.ex-row')).toHaveCount(1)
  await page.locator('#exsearch').fill('Walk')
  await expect(page.locator('#exbody')).toContainText('No matches')
  await page.getByLabel('Only out of date').uncheck()
  await page.locator('.ex-row button[aria-haspopup]').click()
  await expect(page.locator('#exmenu')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.locator('#exmenu')).toBeHidden()
  await expect(page.locator('#exbody')).toContainText('Walk')
})
test('desktop host, dark mode, narrow workspace and voice selection', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark' })
  await page.setViewportSize({ width: 1024, height: 720 })
  await page.addInitScript(() => {
    Object.defineProperty(window, 'webkit', {
      value: {
        messageHandlers: {
          app: {
            postMessage: (m: { do: string }) => {
              if (m.do === 'bars') document.documentElement.classList.add('macapp', 'glass')
            },
          },
        },
      },
    })
  })
  await page.goto('/next/')
  await expect(page.locator('html')).toHaveClass(/macapp/)
  await expect(page.locator('#cast .vopen').first()).toBeVisible()
  await page.locator('#cast .vopen').first().click()
  await expect(page.locator('#refsheet')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.locator('#refsheet')).toBeHidden()
})

test('palette works with a hidden sidebar and no imported voices', async ({ page }) => {
  await page.setViewportSize({ width: 780, height: 680 })
  // Do not inherit chapters created in previous browser runs.
  await page.route('**/api/books/000000000000', (route) => route.fulfill({ json: { chapters: [] } }))
  await page.route('**/api/info', async (route) => {
    const response = await route.fetch()
    await route.fulfill({ response, json: { ...(await response.json()), voices: [], narrator: '' } })
  })
  await page.goto('/next/')
  await expect(page.locator('#studio-start')).toContainText('Add a voice')
  await expect(page.locator('#lines .empty')).not.toBeVisible()
  await expect(page.locator('#sidebar')).not.toBeVisible()
  await page.keyboard.press('Meta+k')
  await expect(page.locator('#commands')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.locator('#commands')).toBeHidden()
})

test('model filters, task groups and search results use live plugin data', async ({ page }) => {
  await page.route('**/api/plugins/disk/maintain', (route) => {
    expect(route.request().method()).toBe('POST')
    return route.fulfill({
      json: { exact: true, shown: 3.2e9, on_disk: 2.9e9, twice: 0, environments: [{}] },
    })
  })
  // Serve the remote download locally. The ready VoxCPM2 row uses the real
  // model selection, narration and audio handlers with the test speech worker.
  const id = 'openbmb.voxcpm2'
  let added = false,
    ready = false,
    polls = 0
  await page.route('**/api/plugins', async (route) => {
    const response = await route.fetch()
    const data = await response.json()
    const model = data.plugins.find((p: { id: string }) => p.id === id)
    if (!added) data.plugins = data.plugins.filter((p: { id: string }) => p.id !== id)
    else {
      model.source = 'installed'
      model.state.installed = model.state.ready = ready
    }
    await route.fulfill({ response, json: data })
  })
  await page.route('**/api/hub/add', (route) => {
    expect(route.request().postDataJSON()).toEqual({ repo: 'test/voice', task: 'speech' })
    added = true
    return route.fulfill({ json: { id } })
  })
  await page.route('**/api/plugins/' + id + '/setup', (route) =>
    route.fulfill({ json: { job: 'download' } }),
  )
  await page.route('**/api/plugins/jobs/download', (route) => {
    if (++polls === 1) return route.fulfill({ status: 503, json: { detail: 'offline' } })
    ready = polls > 2
    return route.fulfill({
      json: {
        job: 'download',
        plugin: id,
        state: ready ? 'done' : 'running',
        stage: 'downloading weights',
        frac: ready ? 1 : 0.6,
      },
    })
  })
  await page.route('**/api/hub/search?*', (route) =>
    route.fulfill({
      json: {
        searchable: true,
        matches: [],
        rows: [
          {
            plugin: id,
            name: 'Example model',
            repo: 'test/voice',
            owner: 'test',
            downloads: 12,
            runs: true,
            licence: 'MIT',
            url: 'https://example.com/',
          },
        ],
      },
    }),
  )
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  const sheet = page.locator('#setupsheet')
  // The library's task groups; the Assistant settings groups share the class.
  await expect(sheet.locator('.setgroup[data-task]').first()).toBeVisible()
  await expect(sheet.locator('.overview')).toContainText('on disk')
  await expect(sheet.locator('.capgroup .setgroup').first()).toBeVisible()
  await expect(sheet.getByRole('button', { name: 'Share Them' })).toHaveCount(0)
  const search = sheet.getByRole('searchbox', { name: /Filter this library/ })
  await search.fill('indextts')
  await expect(sheet.locator('[data-plugin="indexteam.indextts2"]')).toBeVisible()
  await search.fill('not-a-real-model')
  await expect(sheet.getByText('No matching models')).toBeVisible()
  await search.clear()

  await expect(sheet.locator('.setrow .act').getByText('Download')).toHaveCount(0)
  await page.locator('#setupsheet').getByRole('button', { name: 'Add model', exact: true }).click()
  await page.locator('#hubbtn').click()
  await expect(page.locator('#hublist')).toContainText('Example model')
  const task = page.locator('#hubform select')
  await expect(task).toHaveValue('speech')
  let finishListening!: () => void
  const delayed = new Promise<void>((resolve) => {
    finishListening = resolve
  })
  await page.route('**/api/hub/search?task=listening*', async (route) => {
    await delayed
    await route.fulfill({ json: { searchable: true, matches: [], rows: [] } })
  })
  const listeningRequest = page.waitForRequest('**/api/hub/search?task=listening*')
  await task.selectOption('listening')
  await listeningRequest
  await task.selectOption('speech')
  await expect(page.locator('#hublist')).toContainText('Example model')
  finishListening()
  await page.locator('#hublist').getByRole('button', { name: 'Download' }).click()
  const result = page.locator(`#hublist [data-plugin="${id}"]`)
  await expect(result).toContainText('Reconnecting')
  await expect(result.getByRole('progressbar')).toBeVisible()
  await expect(result.getByRole('button', { name: 'Use for narration' })).toBeVisible()
  await result.getByRole('button', { name: 'Use for narration' }).click()
  await result.getByText('Try a line').click()
  const previewText = result.getByRole('textbox', { name: 'Text' })
  await previewText.fill('fail preview')
  await result.getByRole('button', { name: 'Generate' }).click()
  await expect(result.getByRole('alert')).toContainText('Could not make it')
  await previewText.fill('A line for the model preview.')
  await result.getByRole('button', { name: 'Generate' }).click()
  await expect(result.locator('audio')).toHaveAttribute('src', /audio\?path=/)
  await expect
    .poll(() => result.locator('audio').evaluate((a: HTMLAudioElement) => a.duration))
    .toBeGreaterThan(0)
  await page.unroute('**/api/hub/search?*')
  await page.locator('#hubq').fill('https://huggingface.co/IndexTeam/IndexTTS-2')
  await page.locator('#hubgo').click()
  await expect(page.locator('#hublist')).not.toContainText('Example model')
  await expect(page.locator('#hubsheet [data-plugin="indexteam.indextts2"]')).toBeVisible()
  await expect(page.locator('#hubsheet [data-plugin="openbmb.voxcpm2"]')).toHaveCount(0)
  await page.locator('#hubdone').click()
  await page.locator('#setupdone').click()
  await page.locator('#studio-shortcuts').getByText('Models').click()
  await page.locator('#settings-nav [data-section=library]').click()
  await sheet
    .locator('[data-plugin="indexteam.indextts2"]')
    .getByRole('button', { name: 'Use for narration' })
    .click()
  await expect(sheet.locator('[data-plugin="indexteam.indextts2"]')).toContainText('In use')
})

test('the library groups models by capability, with one row per model and its sizes', async ({ page }) => {
  // Pin one idle alternative. Drama 3 is recommended on large Macs.
  await page.route('**/api/plugins', async (route) => {
    const response = await route.fetch()
    const data = await response.json()
    const drama = data.plugins.find((p: { id: string }) => p.id === 'fishaudio.drama3')
    drama.default = false
    drama.in_use = false
    drama.state = { runs_here: true, installed: false, ready: false }
    await route.fulfill({ response, json: data })
  })
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  const sheet = page.locator('#setupsheet')
  await page.locator('#setupsheet').getByRole('button', { name: 'Add model', exact: true }).click()
  const groups = sheet.locator('.capgroup')
  await expect(groups.first()).toBeVisible()
  // five groups, in order; a plugin with an operation the studio does not know would add Other models last
  const order = await groups.evaluateAll((els) => els.map((el) => (el as HTMLElement).dataset.capability))
  expect(order.filter((id) => id !== 'other')).toEqual([
    'language',
    'speech',
    'listening',
    'editing',
    'generation',
  ])
  await expect(sheet.locator('.cap-title').first()).toHaveText(/^Language · \d+$/)
  // the task groups keep their ids and deep links inside their capability
  for (const [cap, task] of [
    ['language', 'llm'],
    ['language', 'translate'],
    ['speech', 'designing'],
    ['listening', 'listening'],
    ['editing', 'cleaning'],
    ['generation', 'sfx'],
  ])
    await expect(
      sheet.locator(`.capgroup[data-capability="${cap}"] .setgroup[data-task="${task}"]`),
    ).toHaveCount(1)

  // Director 0.8B and 2B are one model with a size choice; the one to start with is shown
  const size = sheet.getByRole('combobox', { name: 'Size of Kakapo Director' })
  await expect(size.locator('option')).toHaveText(['0.8B', '2B'])
  await expect(sheet.locator('[data-plugin="kakapo.director-0.8b"]')).toBeVisible()
  await expect(sheet.locator('[data-plugin="kakapo.director-2b"]')).toHaveCount(0)
  await size.selectOption('kakapo.director-2b')
  await expect(sheet.locator('[data-plugin="kakapo.director-2b"]')).toBeVisible()
  await expect(sheet.locator('[data-plugin="kakapo.director-0.8b"]')).toHaveCount(0)
  await expect(
    sheet.locator('[data-plugin="kakapo.director-2b"]').getByRole('listitem').first(),
  ).toHaveText('Chat')

  // Installed models never appear in discovery.
  await expect(sheet.locator('[data-plugin="indexteam.indextts2"]')).toHaveCount(0)
  // Breeze's scored voice design and VoxCPM2's starter voices are told apart; both run with mlx-audio
  const filter = sheet.getByRole('searchbox', { name: /Filter this library/ })
  await filter.fill('scored takes')
  const breeze = sheet.locator('[data-plugin="breezeblue.breeze-tts2"]')
  await expect(breeze.locator('.badge[data-op="design_voice"]')).toHaveText('Voice design · scored takes')
  await expect(breeze.locator('.badge[data-op="speak"]')).toHaveText('Speech when named')
  await expect(sheet.locator('[data-plugin]')).toHaveCount(1)
  await filter.fill('voiceprints')
  await expect(sheet.locator('[data-plugin="funasr.paraformer-zh"]')).toBeVisible()
  await filter.clear()

  // With downloaded models excluded, an idle alternative can now be the first choice.
  const speech = sheet.locator('.setgroup[data-task="speech"]')
  await expect(speech.locator('[data-plugin="indexteam.indextts2"]')).toHaveCount(0)
  // A link also clears a filter that would hide its target.
  await filter.fill('voiceprints')
  await page.evaluate(() =>
    (window as unknown as { openSetup: (...a: unknown[]) => Promise<void> }).openSetup(
      undefined,
      'library',
      'fishaudio.drama3',
    ),
  )
  await expect(speech.locator('[data-plugin="fishaudio.drama3"]')).toBeFocused()
  await size.selectOption('kakapo.director-0.8b')
  await page.evaluate(() =>
    (window as unknown as { openSetup: (...a: unknown[]) => Promise<void> }).openSetup(
      undefined,
      'library',
      'kakapo.director-2b',
    ),
  )
  await expect(sheet.locator('[data-plugin="kakapo.director-2b"]')).toBeFocused()
})

test('chapter strip, recording edits and draft settings keep the selected take', async ({ page }) => {
  // A saved chapter may already have revealed the strip. Start closed so
  // the first click always exercises opening it, including on a repeat run.
  await page.addInitScript(() => localStorage.setItem('studio.strip', '0'))
  await page.route('**/api/edit/info', async (route) => {
    const response = await route.fetch()
    await route.fulfill({ response, json: { ...(await response.json()), available: true } })
  })
  await page.goto('/')
  await expect(page.locator('html')).toHaveClass(/studio-vue/)
  await page.locator('#src').fill('山谷里起了薄雾。\n“出发吧！”阿明说。\n船靠岸了。')
  await page.locator('#split').click()
  await expect(page.locator('#ln0 .txt')).toContainText('山谷')
  await expect(page.locator('#abbtn')).toHaveAttribute('aria-expanded', 'false')
  await page.locator('#abbtn').click()
  await expect(page.locator('#abbtn')).toHaveAttribute('aria-expanded', 'true')
  await expect(page.locator('#abbody .ab-ln').first()).toBeVisible()
  await page.locator('#abzin').click()
  await expect(page.locator('#abfit')).toBeEnabled()
  await page.locator('#abfit').click()
  await page.locator('#abbtn').click()
  await expect(page.locator('#abbtn')).toHaveAttribute('aria-expanded', 'false')
  await page.locator('#ln0 [data-act="edit"]').click()
  const body = page.locator('#edbody')
  await expect(body.locator('#edscript')).toContainText('山谷')
  await body.getByText('Select the whole line').click()
  await body.locator('.ed-tools .k-rate').click()
  await body.locator('.ed-form .chip').first().click()
  await body.getByText('Add Edit', { exact: true }).click()
  await expect(body.locator('.ed-op')).toHaveCount(1)
  await body.getByText('Code', { exact: true }).click()
  await expect(body.locator('.ed-code')).toHaveValue(/rate/)
  await body.getByText('Visual', { exact: true }).click()
  await expect(body.locator('.ed-op')).toHaveCount(1)
  await body.locator('summary').filter({ hasText: 'Settings' }).click()
  await body.locator('.ed-grid').getByRole('button', { name: /Draft/ }).click()
  await expect(body.locator('#edsteps')).toHaveValue('10')
  await body.locator('summary').filter({ hasText: 'Settings' }).click()
  await expect(body.locator('.ed-op')).toHaveCount(1)
  await page.locator('#edclose').click()
  await expect(page.locator('#editsheet')).toBeHidden()
})

test('import a WAV into the timeline and update the real track', async ({ page }) => {
  await page.goto('/')
  await expect(page.locator('#studio-tools button')).toBeVisible()
  await expect(page.locator('#projlist .ownrow').first()).toBeVisible()
  await page.keyboard.press('Control+k')
  const input = page.getByRole('combobox', { name: /Find a chapter/ })
  await input.fill('New project')
  await input.press('Enter')
  await page.locator('#newprojname').fill('Studio mix')
  await page.locator('#newprojname').press('Enter')
  const wav = Buffer.alloc(32044)
  wav.write('RIFF')
  wav.writeUInt32LE(wav.length - 8, 4)
  wav.write('WAVEfmt ', 8)
  wav.writeUInt32LE(16, 16)
  wav.writeUInt16LE(1, 20)
  wav.writeUInt16LE(1, 22)
  wav.writeUInt32LE(16000, 24)
  wav.writeUInt32LE(32000, 28)
  wav.writeUInt16LE(2, 32)
  wav.writeUInt16LE(16, 34)
  wav.write('data', 36)
  wav.writeUInt32LE(wav.length - 44, 40)
  await page
    .locator('#pjtl input[type=file]')
    .setInputFiles({ name: 'tone.wav', mimeType: 'audio/wav', buffer: wav })
  const timeline = page.locator('#pjtl')
  await expect(timeline.locator('.pj-clip').first()).toBeVisible()
  const track = timeline.locator('.pj-row').first()
  const name = track.locator('.pj-tname')
  await name.fill('Overture')
  await name.press('Enter')
  await expect(name).toHaveValue('Overture')
  const mute = track.locator('.pj-ms').first()
  await mute.click()
  await expect(mute).toHaveAttribute('aria-pressed', 'true')
  const level = track.locator('.track-level input')
  await level.fill('-0.5')
  await level.press('Enter')
  await expect(level).toHaveValue('-0.5')
  await page.locator('#pjzin').click()
  await expect(level).toHaveValue('-0.5')
  await expect(track.locator('canvas')).toBeVisible()
  await expect(name).toHaveValue('Overture')
})

test('bookmarks and saved interface preferences open the same Studio', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('studio.ui', 'classic')
    localStorage.setItem('studio.strip', '1')
  })
  for (const path of ['/', '/next/']) {
    await page.goto(path)
    await expect(page.locator('#studio-tools button')).toBeVisible()
    await expect(page.locator('#abbtn')).toHaveAttribute('aria-expanded', 'true')
    await expect(page.locator('#projlist .ownrow').first()).toBeVisible()
    await expect(page.locator('#try-studio')).toHaveCount(0)
    await expect(page.getByText('Classic view')).toHaveCount(0)
  }
})
test('a late suggestion cannot replace edits on a reopened line', async ({ page }) => {
  await page.route('**/api/edit/info', async (route) => {
    const response = await route.fetch()
    await route.fulfill({ response, json: { ...(await response.json()), available: true } })
  })
  let release!: () => void
  const pending = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route('**/api/edit/plan', async (route) => {
    await pending
    await route.fulfill({
      json: { summary: 'Old suggestion', ops: [{ kind: 'delete', start: 0, end: 1 }] },
    })
  })
  await page.goto('/')
  await page.locator('#src').fill('我们出发吧。')
  await page.locator('#split').click()
  await expect(page.locator('#ln0 .txt')).toContainText('我们出发')
  const edit = page.locator('#ln0 [data-act="edit"]')
  await edit.click()
  const body = page.locator('#edbody')
  await body.locator('[data-fid="note"]').fill('Remove the first word')
  const request = page.waitForRequest('**/api/edit/plan')
  await body.getByText('Suggest Edits').click()
  await request
  await page.locator('#edclose').click()
  await edit.click()
  await body.locator('[data-fid="note"]').fill('Keep this draft')
  const response = page.waitForResponse('**/api/edit/plan')
  release()
  await (await response).finished()
  await body.getByText('Select the whole line').click()
  await expect(body.locator('[data-fid="note"]')).toHaveValue('Keep this draft')
  await expect(body.locator('.ed-op')).toHaveCount(0)
  await expect(body).not.toContainText('Old suggestion')
})

test('unsaved edits stop chapter changes and opening a stale timeline', async ({ page }) => {
  // Start with the strip closed, even if an earlier test saved a recording.
  await page.addInitScript(() => localStorage.setItem('studio.strip', '0'))
  await page.goto('/')
  await expect(page.locator('#src')).toBeVisible()
  let writes = 0
  await page.route('**/api/books/*/chapters/*/lines', async (route) => {
    writes++
    await route.fulfill({ status: 409, json: { detail: 'Test save conflict' } })
  })
  await page.locator('#src').fill('清晨，船靠岸了。\n“这里是哪里？”小明问。')
  await page.locator('#split').click()
  await expect(page.locator('.ln')).toHaveCount(3)
  await page.locator('#projlist .create').first().click()
  await expect(page.locator('#toast')).toContainText('Test save conflict')
  await expect(page.locator('.ln')).toHaveCount(3)
  expect(writes).toBeGreaterThan(0)
  await page.locator('#chmore').click()
  await page.locator('#ch-timeline').click()
  await expect(page.locator('#toast')).toContainText('Test save conflict')
  await expect(page.locator('#projview')).toBeHidden()
  await page.unroute('**/api/books/*/chapters/*/lines')
  await page.locator('#abbtn').click()
  const clips = page.locator('#abbody .ab-ln.est')
  await expect(clips).toHaveCount(3)
  await clips.nth(1).click()
  await expect(clips.nth(1)).toHaveAttribute('aria-pressed', 'true')
  await expect(page.locator('#ln1')).toHaveClass(/sel/)
  await page.locator('#chmore').click()
  await page.locator('#ch-timeline').click()
  const locked = page.locator('#pjtl .pj-row.locked')
  await expect(locked.locator('.pj-clip')).toHaveCount(3)
  await expect(locked.locator('.pj-tname')).not.toBeEditable()
  await expect(locked.locator('.pj-edge, .pj-grip, .pj-tdel, .pj-ms')).toHaveCount(0)
})

test('book generation and chapter navigation wait for accepted edits', async ({ page, request }) => {
  const book = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'sample.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Chapter 1\n\nIt begins.\n\n# Chapter 2\n\nIt ends.\n'),
      },
    },
  })
  expect(book.ok()).toBe(true)
  const { id } = await book.json()
  const base = '/api/books/' + id
  try {
    for (const [i, text] of ['It begins.', 'It ends.'].entries()) {
      const save = await request.put(base + '/chapters/' + (i + 1) + '/lines', {
        data: { lines: [{ text, voice: 'NARRATOR', label: 'NARRATOR' }] },
      })
      expect(save.ok()).toBe(true)
    }
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    const line = page.locator('#ln0 .txt')
    await expect(line).toHaveText('It begins.')
    let runs = 0
    await page.route('**/api/books/run', async (route) => {
      runs++
      await route.fulfill({ json: { state: 'idle' } })
    })
    const saveUrl = '**' + base + '/chapters/1/lines'
    await page.route(saveUrl, (route) =>
      route.fulfill({ status: 409, json: { detail: 'Book save rejected' } }),
    )
    const automatic = page.waitForResponse(
      (r) => r.url().endsWith(base + '/chapters/1/lines') && r.status() === 409,
    )
    await line.fill('A new beginning.')
    await automatic
    await page
      .locator('#bh-steps')
      .getByRole('button', { name: /^Generate/ })
      .click()
    await expect(page.locator('#toast')).toContainText('Book save rejected')
    expect(runs).toBe(0)
    await page.unroute(saveUrl)
    await page.locator('#bh-next').click()
    await expect(line).toHaveText('It ends.')
    await page.locator('#bh-prev').click()
    await expect(line).toHaveText('A new beginning.')
    expect(runs).toBe(0)
    await page.locator('#projlist .create').filter({ hasText: 'Chapters' }).click()
    await page.locator('#bk-list .bkrow').first().getByRole('button', { name: /Join/ }).click()
    await page.locator('#alertyes').click()
    await expect(page.locator('#bk-list .bkrow')).toHaveCount(1)
    await page.locator('#bk-done').click()
    await expect(page.locator('#bh-text')).toContainText('It ends.')
    await expect(page.locator('#bh-next')).toBeDisabled()
    await expect(page.locator('.ln')).toHaveCount(0)
  } finally {
    await request.delete(base)
  }
})

test('review the saved take and remember a performance note', async ({ page, request }) => {
  const upload = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'listen.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Chapter 1\n\nFollow the river.\n'),
      },
    },
  })
  expect(upload.ok()).toBe(true)
  const { id } = await upload.json()
  const base = '/api/books/' + id
  try {
    const url = base + '/chapters/1'
    const save = await request.put(url + '/lines', {
      data: { lines: [{ text: 'Follow the river.', voice: 'NARRATOR', label: 'NARRATOR' }] },
    })
    expect(save.ok()).toBe(true)
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    await page.locator('#ln0 [data-act="gen"]').click()
    const review = page.getByRole('button', { name: 'Review take' })
    await review.click({ timeout: 7000 })
    const modal = page.locator('dialog[open]').filter({ has: page.locator('audio') })
    await expect(modal).toContainText('Local checks')
    await modal.getByRole('button', { name: 'Close' }).click()
    const notes = page.getByRole('button', { name: 'Direction notes' })
    await notes.click()
    const text = page.locator('dialog[open] textarea')
    await text.fill('Keep a sense of wonder.')
    await page.locator('dialog[open]').getByRole('button', { name: 'Save' }).click()
    await expect(page.locator('#toast')).toContainText('Direction notes updated')
    await notes.click()
    await expect(text).toHaveValue('Keep a sense of wonder.')
  } finally {
    await request.delete(base)
  }
})

test('Hub distinguishes unavailable builds, empty results and search failures', async ({ page }) => {
  const repo = 'GiantAILab/YingMusic-SVC'
  const unknown = {
    repo,
    name: 'YingMusic-SVC',
    owner: 'GiantAILab',
    url: 'https://huggingface.co/' + repo,
    plugin: 'hf.giantailab-yingmusic-svc',
    runs: false,
    downloads: 300,
    formats: ['.ckpt', '.pt'],
    why: { en: 'No packaged build for this task.' },
    capabilities: { tasks: [{ state: 'unsupported' }] },
  }
  await page.route('**/api/hub/search?*', (route) => {
    const q = new URL(route.request().url()).searchParams.get('q')
    if (q === 'offline') return route.fulfill({ status: 502, json: { detail: 'offline' } })
    return route.fulfill({
      json: { matches: [], searchable: true, rows: q && q !== 'empty' ? [unknown] : [] },
    })
  })
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  await page.locator('#setupsheet').getByRole('button', { name: 'Add model', exact: true }).click()
  await page.locator('#hubbtn').click()
  const sheet = page.locator('#hubsheet')
  const task = sheet.locator('#hubform select')
  await expect(task.locator('option[value=editing]')).toHaveCount(1)
  await task.selectOption('convert')
  const search = async (q: string) => {
    await sheet.locator('#hubq').fill(q)
    await sheet.locator('#hubgo').click()
  }
  await search(repo)
  await expect(sheet.getByRole('link', { name: 'YingMusic-SVC' })).toHaveAttribute('href', unknown.url)
  await expect(sheet).toContainText('No compatible build')
  await expect(sheet).toContainText('.ckpt, .pt')
  await expect(sheet.getByRole('button', { name: 'Download' })).toHaveCount(0)
  await sheet.getByRole('checkbox', { name: 'Compatible only' }).check()
  await expect(sheet).toContainText('No compatible builds in these results.')
  await expect(sheet.getByRole('link', { name: 'YingMusic-SVC' })).toHaveCount(0)
  await sheet.getByRole('button', { name: 'Show all results' }).click()
  await expect(sheet.getByRole('link', { name: 'YingMusic-SVC' })).toBeVisible()
  await search('empty')
  await expect(sheet.locator('#hubstatus')).toContainText('No Hub results')
  await search('offline')
  await expect(sheet.locator('#hubstatus')).toContainText('Search failed')
  await expect(sheet.locator('#hubstatus')).not.toContainText('No Hub results')
})
