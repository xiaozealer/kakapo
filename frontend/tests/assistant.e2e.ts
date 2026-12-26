import { expect, test, type APIRequestContext, type Page, type Route } from '@playwright/test'
import type { Context, Reply } from '../src/features/assistant/protocol'
import { frames, plan, reply, resetModel, script, tool, type Reading } from './scriptedModel'

const panel = '#assistant-panel'
const prompt = panel + ' textarea'
const launch = '.assistant-trigger:visible'
const own = '/api/books/000000000000/chapters'
const response = (extra: Partial<Reply> = {}): Reply => ({
  title: 'Ready to preview',
  detail: 'No saved changes.',
  turn: 'plan1',
  used: 'rules',
  scope: 'This selection',
  ...extra,
})
type Query = {
  requestId?: string
  message: string
  context: Context
  previous?: string
  historyFrom?: string
  historyOnly?: boolean
  historyTurns?: number | 'full'
}
const ask = async (page: Page, text: string) => {
  await page.locator(prompt).fill(text)
  await page.locator(prompt).press('Enter')
}
const studio = async (page: Page) => {
  await page.goto('/')
  await expect(page.locator('#cast .vopen').first()).toBeAttached()
  await expect(page.locator(launch)).toHaveCount(1)
}
const project = (page: Page, title: string) =>
  page.locator('#projlist .pj-item').filter({ hasText: title }).click()
const confirm = (page: Page) => page.locator(panel + ' .assistant-actions .primary')
const mock = async (page: Page, handler: (query: Query, route: Route) => Promise<void>) => {
  await page.route('**/api/assistant', (route) => handler(route.request().postDataJSON(), route))
}

// Never leave scripted model turns for an unscripted test.
test.afterEach(({ request }) => resetModel(request))
test.beforeEach(async ({ page, request }) => {
  await resetModel(request)
  page.on('pageerror', (err) => {
    throw err
  })
  await page.route('**/api/assistant?lang=*', (r) =>
    r.fulfill({
      json: {
        model: 'Local',
        capabilities: [{ title: 'Studio guide', example: 'What can I do here?', workspace: 'studio' }],
      },
    }),
  )
  await page.route('**/api/assistant/suggestions?**', (r) =>
    r.fulfill({
      json: {
        kind: 'speech',
        suggestions: [{ label: 'More restrained', message: 'Direct a more restrained reading.' }],
      },
    }),
  )
})

test('assistant plugin search opens the marketplace only after a click and keeps the query local', async ({ page }) => {
  const requests: unknown[] = []
  await page.route('**/api/plugins/marketplace', async (route) => {
    requests.push(route.request().postDataJSON())
    await route.fulfill({ json: { plugins: [] } })
  })
  await mock(page, (_, route) =>
    route.fulfill({
      json: response({
        action: 'list_plugins',
        links: [{ target: 'marketplace', label: 'Search marketplace (online)', query: 'ambience' }],
      }),
    }),
  )
  await studio(page)
  await page.keyboard.press('Control+j')
  await ask(page, 'Find plugins for ambience')
  const search = page.getByRole('button', { name: 'Search marketplace (online)' })
  await expect(search).toBeVisible()
  expect(requests).toEqual([])
  await search.click()
  await expect(page.locator('#setupsheet')).toHaveAttribute('data-section', 'plugins')
  await expect(page.getByRole('searchbox', { name: 'Search plugins' })).toHaveValue('ambience')
  await expect(page.getByRole('button', { name: 'Marketplace', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await expect.poll(() => requests).toEqual([{}])
})

test('assistant setup opens the suggested model without starting a download', async ({ page }) => {
  const plugin = 'openmoss.moss-soundeffect-2'
  const writes: string[] = []
  page.on('request', (r) => {
    const path = new URL(r.url()).pathname
    if (r.method() === 'POST' && path.startsWith('/api/plugins/') && path !== '/api/plugins/disk/maintain')
      writes.push(path)
  })
  await mock(page, async (_, r) => {
    await r.fulfill({
      json: response({
        action: 'setup',
        links: [{ target: 'models', label: 'Set up this model', plugin }],
      }),
    })
  })
  await studio(page)
  await page.keyboard.press('Control+j')
  await ask(page, 'Design the scene')
  await page.getByRole('button', { name: 'Set up this model' }).click()
  const row = page.locator(`#setupsheet [data-plugin="${plugin}"]`)
  await expect(row).toBeFocused()
  await expect(row).toBeInViewport()
  await page.keyboard.press('Escape')
  await expect(page.locator(panel)).toContainText('Design the scene')
  expect(writes).toEqual([])
})

test('choose a local renderer for the existing plan without another chat request or setup', async ({ page }) => {
  let prompts = 0
  await mock(page, async (_, route) => {
    prompts++
    await route.fulfill({ json: response({
      turn: 'draft', canAdvance: true, setupPlugin: 'other.worker',
      modelAlternatives: [{ name: 'Local Foley', label: 'Try Local Foley' }],
    }) })
  })
  await page.route('**/api/assistant/advance', async (r) => {
    expect(r.request().postDataJSON()).toMatchObject({ turn: 'draft', model: 'Local Foley' })
    await r.fulfill({ json: response({ title: 'Same timeline', confirm: 'Render preview', token: 'new' }) })
  })
  await studio(page)
  await page.keyboard.press('Control+j')
  await ask(page, 'Create a soundscape')
  await page.getByRole('button', { name: 'Try Local Foley' }).click()
  await expect(page.locator(panel)).toContainText('Same timeline')
  await expect(page.getByRole('button', { name: 'Render preview' })).toBeVisible()
  expect(prompts).toBe(1)
})

for (const outcome of ['done', 'background', 'failed', 'cancelled', 'new question']) {
  test(`assistant setup resumes only its own successful job · ${outcome}`, async ({ page }) => {
    const plugin = 'kimberleyjensen.mel-band-roformer' // it has a build for the Mac and for Linux, where CI runs
    const job = 'setup-test'
    const row = page.locator(`#setupsheet [data-plugin="${plugin}"]`)
    let ready = false,
      requests = 0,
      advances = 0,
      approvals = 0,
      release = false
    await mock(page, async (_, r) => {
      requests++
      return r.fulfill({
        json: response(
          requests === 1
            ? {
                title: 'Needs setup',
                turn: 'waiting',
                setupPlugin: plugin,
                canAdvance: true,
                links: [{ target: 'models', label: 'Review setup', plugin }],
              }
            : { title: 'Different request' },
        ),
      })
    })
    await page.route('**/api/assistant/advance', async (route) => {
      advances++
      expect(route.request().postDataJSON().turn).toBe('waiting')
      return route.fulfill({
        json: response({ title: 'Original cues', confirm: 'Render preview', token: 'new-approval' }),
      })
    })
    await page.route('**/api/assistant/confirm', (r) => {
      approvals++
      return r.abort()
    })
    await page.route('**/api/plugins', async (route) => {
      const res = await route.fetch()
      const data = await res.json()
      const target = data.plugins.find((p: { id: string }) => p.id === plugin)
      target.state.ready = target.state.installed = ready
      await route.fulfill({ response: res, json: data })
    })
    await page.route('**/api/plugins/*/setup', (r) => r.fulfill({ json: { job } }))
    await page.route('**/api/plugins/jobs/setup-test/cancel', (r) => r.fulfill({ json: {} }))
    await page.route('**/api/plugins/jobs/setup-test', async (r) => {
      if (!release) return r.fulfill({ json: { job, plugin, state: 'running', frac: 0.4 } })
      // Simulate completion winning a race with Stop.
      ready = outcome !== 'failed'
      return r.fulfill({ json: { job, plugin, state: ready ? 'done' : 'failed', frac: 1 } })
    })
    await studio(page)
    await page.keyboard.press('Control+j')
    await ask(page, 'Prepare my scene')
    await page.getByRole('button', { name: 'Review setup' }).click()
    await row.getByRole('button', { name: /Download|Set Up/ }).click()
    const stop = row.getByRole('button', { name: 'Stop' })
    await expect(stop).toBeVisible()
    if (outcome === 'cancelled') await stop.click()
    if (outcome === 'background' || outcome === 'new question') await page.keyboard.press('Escape')
    if (outcome === 'new question') {
      await ask(page, 'Do something else')
      await expect(page.locator(panel)).toContainText('Different request')
    }
    const finished = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/plugins')
    release = true
    await finished
    if (outcome === 'done' || outcome === 'background') {
      await expect(page.locator('#setupsheet')).not.toBeVisible()
      await expect(page.locator(panel)).toContainText('Original cues')
      await expect(confirm(page)).toHaveText('Render preview')
      expect(advances).toBe(1)
    } else {
      if (outcome !== 'new question') await expect(stop).not.toBeVisible()
      expect(advances).toBe(0)
    }
    expect(approvals).toBe(0)
    expect(requests).toBe(outcome === 'new question' ? 2 : 1)
  })
}

test('native and keyboard launch, IME, modal priority, scoped replies, language and exports', async ({
  page,
  request,
}) => {
  const { added } = await (await request.post(own)).json()
  const base = own + '/' + added
  const lines = [
    { text: 'A knot of blue ribbon.', voice: 'NARRATOR' },
    { text: 'Do you remember?', voice: '阿明' },
  ]
  const queries: Query[] = []
  await mock(page, async (q, r) => {
    queries.push(q)
    await r.fulfill({ json: response({ turn: 'id-' + queries.length, title: 'Answer ' + queries.length }) })
  })
  try {
    expect(
      (await request.put(base + '/lines', { data: { text: 'An ordinary note.', lines } })).ok(),
    ).toBeTruthy()
    await studio(page)
    await page.locator('.ownrow[data-n="' + added + '"]').click()
    await expect(page.locator(launch)).toHaveText('AI Kakapo')
    await expect(page.locator(launch)).toHaveAccessibleName('AI Kakapo')
    await page.locator('#ln1').focus()
    await page.keyboard.press('Control+j')
    await expect(page.locator(prompt)).toBeFocused()
    await page.locator(prompt).fill('First')
    await page.locator(prompt).dispatchEvent('keydown', { key: 'Enter', isComposing: true })
    await page.keyboard.press('Shift+Enter')
    expect(queries).toHaveLength(0)
    await page.keyboard.press('Enter')
    await expect(page.locator(panel)).toContainText('Answer 1')
    expect(queries[0].context).toEqual({
      lang: 'en',
      workspace: 'script',
      book: '000000000000',
      chapter: added,
      line: 2,
      enhance: 'auto',
      dirty: false,
    })
    expect(JSON.stringify(queries)).not.toContain('ribbon')
    await ask(page, 'What about the pacing?')
    await expect(page.locator(panel)).toContainText('Answer 2')
    expect(queries[1].previous).toBe('id-1')
    const chip = page.locator('.assistant-attachment')
    await expect(chip).toContainText('Line 2')
    await chip.getByRole('button', { name: 'Remove selection' }).click()
    await expect(chip).toHaveCount(0)
    await ask(page, 'Check the chapter.')
    await expect(page.locator(panel)).toContainText('Answer 3')
    expect(queries[2].previous).toBeUndefined()
    expect(queries[2].historyFrom).toBe('id-2')
    expect(queries[2].context.line).toBeUndefined()
    expect(queries[2].context.enhance).toBe('chapter')
    await page.locator('#ln1 .txt').click()
    await expect(chip).toContainText('Line 2')
    await page.getByLabel('Clear context').click()
    await ask(page, 'What is installed?')
    await expect(page.locator(panel)).toContainText('Answer 4')
    expect(queries[3].context).toEqual({ workspace: 'studio', lang: 'en', dirty: false })
    await page.locator(panel + ' select:not(.assistant-mode)').selectOption('voice:阿明')
    await ask(page, 'Check this voice.')
    await expect(page.locator(panel)).toContainText('Answer 5')
    expect(queries[4].context).toEqual({ workspace: 'voices', voice: '阿明', lang: 'en', dirty: false })
    await page.locator(panel + ' select:not(.assistant-mode)').selectOption('auto')
    await page.keyboard.press('Meta+j')
    await expect(page.locator(panel)).toHaveCount(0)
    await expect(page.locator('#ln1')).toBeFocused()
    await page.keyboard.press('?')
    await expect(page.locator('#keys')).toContainText('AI Kakapo')
    await page.keyboard.press('Control+j')
    await expect(page.locator(panel)).toHaveCount(0)
    await page.keyboard.press('Escape')
    await page.locator('#langsw [lang=zh-CN]').click()
    await page.locator('#tab-exports').click()
    await page.evaluate(() => window.dispatchEvent(new Event('studio:assistant')))
    await expect(page.getByRole('complementary', { name: 'AI Kakapo' })).toBeVisible()
    await ask(page, '导出了什么？')
    await expect(page.locator(panel)).toContainText('Answer 6')
    expect(queries[5].context).toEqual({ workspace: 'exports', lang: 'zh', dirty: false })
  } finally {
    await request.delete(base)
  }
})

test('open conversation follows the story in Mandarin and keeps playback separate from selecting a line', async ({
  page,
  request,
}) => {
  const { added } = await (await request.post(own)).json()
  const base = own + '/' + added
  const lines = ['列车在隧道前停了。', '你听见了吗？'].map((text, index) => ({
    text,
    voice: 'NARRATOR',
    res: { path: 'assistant-dialogue-' + index + '.wav', dur: 3 + index },
  }))
  const queries: Query[] = []
  const answer = '先留一拍空白。\n\n让铁轨的余音慢慢消失。<em>静默</em>'
  await mock(page, async (query, route) => {
    queries.push(query)
    const replies: Partial<Reply>[] = [
      {
        action: 'discussion',
        used: 'model',
        model: 'Local Director',
        detail: answer,
        links: [{ target: 'inspector', label: 'Open inspector' }],
      },
      { action: 'clarify', model: 'Unavailable', detail: '需要在什么地方加入声音？' },
      {
        action: 'book-sound',
        scope: '第 1 句',
        detail: '远处的风铃声',
        token: 'apply1',
        confirm: '应用音效',
      },
      {
        action: 'book-sound',
        scope: '第 2 句',
        used: 'model',
        intro: '先听听风铃和对白放在一起的效果。',
        detail: '轻柔的风铃声',
        details: ['声道检查通过'],
        warning: '分享前请核对许可。',
        audio: [{ label: '试听混音', url: '/audio?path=audition.wav' }],
        token: 'apply2',
        confirm: '应用音效',
      },
      { action: 'advice', detail: '让风铃声更轻一些。' },
    ]
    await route.fulfill({
      json: response({ turn: 'cn-' + queries.length, ...replies[queries.length - 1] }),
    })
  })
  try {
    await expect(
      await request.put(base + '/lines', { data: { text: lines.map((l) => l.text).join('\n'), lines } }),
    ).toBeOK()
    await studio(page)
    await page.locator('.ownrow[data-n="' + added + '"]').click()
    await expect(page.locator('#ln1')).toContainText(lines[1].text)
    await page.locator('#langsw [lang=zh-CN]').click()
    await page.locator(launch).click()
    const box = page.locator(panel)
    const input = page.locator(prompt)
    const target = box.getByLabel('AI Kakapo 上下文')
    await expect(target.locator('option:checked')).toContainText('自动 ·')
    await expect(box.getByRole('spinbutton')).toHaveCount(0)
    await box.locator('.assistant-ideas button').first().click()
    await expect(input).not.toHaveValue('')
    await expect(input).toBeFocused()
    expect(queries).toHaveLength(0)
    await ask(page, '结尾怎么处理才有悬念？')
    await expect(box).toContainText('Local Director')
    await expect(box.locator('.assistant-prose')).toHaveText(answer, { useInnerText: true })
    await expect(box.locator('.assistant-prose em')).toHaveCount(0)
    await expect(box.locator('.assistant-turn h3, .assistant-actions button')).toHaveCount(0)
    expect(queries[0].context).toEqual({
      book: '000000000000',
      chapter: added,
      workspace: 'script',
      lang: 'zh',
      enhance: 'auto',
      playheadLine: 1,
      dirty: false,
    })
    const writes: string[] = []
    page.on('request', (request) => {
      if (request.method() === 'PUT' && request.url().endsWith(base + '/lines')) writes.push(request.url())
    })
    await page.locator('#playall').click()
    await expect(page.locator('#ln1')).toHaveAttribute('aria-selected', 'true', { timeout: 10000 })
    await page.locator('#playall').click()
    await ask(page, '那就在这里放一点风铃声吧。')
    await expect(box).toContainText('需要在什么地方加入声音？')
    await expect(box).not.toContainText('Unavailable')
    expect(writes).toEqual([])
    expect(queries[1].previous).toBe('cn-1')
    expect(queries[1].context).toEqual({ ...queries[0].context, playheadLine: 2 })
    await ask(page, '列车停下的时候。')
    await expect(confirm(page)).toBeVisible()
    expect(queries[2].previous).toBe('cn-2')
    // Selecting the already highlighted line makes it a new, explicit target.
    await page.locator('#ln1 .txt').click()
    await expect(confirm(page)).toHaveCount(0)
    await ask(page, '只在这一句加风铃声。')
    await expect(confirm(page)).toBeVisible()
    await expect(box.getByText('音效与检查')).toBeVisible()
    await expect(box.getByText('声道检查通过')).toBeHidden()
    await expect(box.getByText('分享前请核对许可。')).toBeVisible()
    await expect(box.getByText('先听听风铃和对白放在一起的效果。')).toBeVisible()
    expect(queries[3].previous).toBeUndefined()
    expect(queries[3].historyFrom).toBe('cn-3')
    expect(queries[3].context).toMatchObject({ enhance: 'auto', line: 2 })
    expect(queries[3].context.playheadLine).toBeUndefined()
    await ask(page, '再轻一点。')
    await expect(box).toContainText('让风铃声更轻一些。')
    expect(queries[4].previous).toBe('cn-4')
    expect(queries[4].context).toEqual(queries[3].context)
    await expect(confirm(page)).toHaveCount(0)
  } finally {
    await request.delete(base)
  }
})

test('regular chat carries only text across a clip change and stops at new chat or another project', async ({
  page,
}) => {
  const sent: Query[] = []
  await mock(page, async (query, route) => {
    sent.push(query)
    const id = 'example-turn-' + sent.length
    await route.fulfill({
      json: response({ title: id, turn: id, confirm: 'Apply', token: 'private-' + id }),
    })
  })
  await studio(page)
  await project(page, 'Music rehearsal')
  const select = (id: string) => page.locator('#pjtl [data-cid=' + id + ']').click()
  await select('c2')
  await page.locator(launch).click()
  await ask(page, 'Pan this to the left.')
  await expect(confirm(page)).toBeVisible()
  await select('c3')
  await expect(confirm(page)).toHaveCount(0)
  await ask(page, '这段也一样。')
  await expect(page.locator(panel)).toContainText('example-turn-2')
  expect(sent[1]).toMatchObject({ historyFrom: 'example-turn-1', context: { clip: 'c3' } })
  expect(sent[1].previous).toBeUndefined()
  expect(JSON.stringify(sent[1])).not.toContain('private-')
  await page.getByRole('button', { name: 'New chat' }).click()
  await select('c1')
  await ask(page, 'How does this sound?')
  await expect(page.locator(panel)).toContainText('example-turn-3')
  expect(sent[2].historyFrom).toBeUndefined()
  expect(sent[2].previous).toBeUndefined()
  await project(page, 'Transcript practice')
  await page.locator('#pjtl [data-cid=c1]').click()
  await ask(page, '请检查这个片段。')
  await expect(page.locator(panel)).toContainText('example-turn-4')
  expect(sent[3].historyFrom).toBeUndefined()
  expect(sent[3].previous).toBeUndefined()
})

test('clip suggestions follow the visible selection, discard delayed replies and leave manual controls usable', async ({
  page,
}) => {
  let release!: () => void
  const wait = new Promise<void>((r) => (release = r))
  const queries: Query[] = []
  let received = false
  await page.route('**/api/assistant/suggestions?**', async (route) => {
    const clip = new URL(route.request().url()).searchParams.get('clip')
    if (clip === 'c2') {
      received = true
      await wait
    }
    const choices =
      clip === 'c3'
        ? ['Lower by 3 dB', 'Fade out', 'Pan left', 'Pan right', 'Loop to fill', 'Distant seagulls']
        : ['Duck music']
    await route.fulfill({
      json: {
        kind: 'ambience',
        suggestions: choices.map((label) => ({ label, message: label + ' here.' })),
      },
    })
  })
  await mock(page, async (q, r) => {
    queries.push(q)
    await r.fulfill({
      json: response({ scope: 'Rain · 8 seconds', token: 'p', confirm: 'Apply this preview' }),
    })
  })
  await studio(page)
  await project(page, 'Music rehearsal')
  const clip = page.locator('#pjtl .pj-clip')
  await clip.nth(1).click()
  await expect.poll(() => received).toBe(true)
  await clip.nth(2).click()
  const box = page.locator('#assistant-context')
  await expect(box).toContainText('Distant seagulls')
  release()
  await expect(box).not.toContainText('Duck music')
  await expect(page.getByText('Improve', { exact: true })).toHaveCount(0)
  await expect(page.locator('#pjc-name')).toHaveValue('Rain')
  await expect(page.locator('#pjc-gain')).toBeVisible()
  await expect(page.locator('#pjc-pan')).toBeVisible()
  await expect(page.locator('#projview .toolbar #pjask')).toHaveCount(0)
  await expect(box.getByRole('textbox', { name: 'Ask about this clip' })).toBeVisible()
  await box.getByText('Lower by 3 dB').click()
  await expect(confirm(page)).toBeVisible()
  expect(queries[0].context).toMatchObject({ clip: 'c3', workspace: 'timeline', direct: true })
  expect(queries[0].message).toBe('Lower by 3 dB here.')
  await expect(page.locator(panel)).toContainText('Rain · 8 seconds')
  await clip.nth(1).click()
  await expect(confirm(page)).toHaveCount(0)
  await expect(page.locator(panel)).toContainText('Selection changed')
  await page.locator(panel).getByRole('button', { name: 'Duck music' }).click()
  await expect(confirm(page)).toBeVisible()
  expect(queries[1].context).toMatchObject({ clip: 'c2', direct: true })
  expect(queries[1].historyFrom).toBeUndefined()
  expect(queries[1].previous).toBeUndefined()
  await page.locator(panel + ' textarea').press('Escape')
  const compact = box.getByRole('textbox', { name: 'Ask about this clip' })
  await compact.fill('Check this clip')
  await compact.press('Enter')
  await expect(confirm(page)).toBeVisible()
  expect(queries[2].context.clip).toBe('c2')
  expect(queries[2].context.direct).toBeUndefined()
  expect(queries[2].previous).toBeUndefined()
  await project(page, 'Transcript practice')
  await expect(confirm(page)).toHaveCount(0)
})

test('an inspector suggestion starts from the selected layer even after previewing a different one', async ({
  page,
  request,
}) => {
  // Use the real preview handler and the synthetic Rain, Piano and dialogue tracks.
  await page.unroute('**/api/assistant/suggestions?**')
  const queries: Query[] = []
  page.on('request', (r) => {
    if (r.url().endsWith('/api/assistant') && r.method() === 'POST') queries.push(r.postDataJSON())
  })
  await studio(page)
  await project(page, 'Music rehearsal')
  await page.locator('#pjtl [data-cid=c3]').click()
  await page.locator(launch).click()
  // The model names the Piano track while Rain stays selected.
  await script(request, [plan({ op: 'timeline_track', track: 'Piano', gain_change_db: -3 })])
  await ask(page, 'Lower c2 by 3 dB.')
  const turns = page.locator(panel + ' .assistant-turn')
  await expect(turns.last()).toContainText('Piano')
  await expect(confirm(page)).toBeVisible()
  expect(queries[0].context.clip).toBe('c3')
  expect(queries[0].context.direct).toBeUndefined()
  await page.locator(prompt).press('Escape')
  await expect(page.locator('#pjc-name')).toHaveValue('Rain')
  // A suggestion is a message bound to the clicked clip. Only that clip's edits are offered.
  await script(request, [plan({ op: 'timeline_clip', gain_change_db: -3 })])
  await page.locator('#assistant-context').getByRole('button', { name: 'Lower 3 dB' }).click()
  await expect(turns).toHaveCount(2)
  await expect(turns.last()).toContainText('Rain')
  await expect(turns.last()).not.toContainText('Piano')
  await expect(turns.last().locator('audio')).toHaveCount(2)
  expect(queries[1].context).toMatchObject({ clip: 'c3', direct: true })
  expect(queries[1].previous).toBeUndefined()
  const offered = (await frames(request)).frames[1]
  expect(offered.selection).toMatchObject({ direct: true })
  expect(Object.keys(offered.tools.plan.operations!)).not.toContain('timeline_track')
  // With a preview pending, the follow-up offers the selected output's level control.
  await script(request, [plan({ op: 'mix', gain_db: -3 })])
  await ask(page, 'A little quieter.')
  await expect(turns).toHaveCount(3)
  await expect(turns.last()).toContainText('gain_db=-3')
  await expect(turns.last()).toContainText('Rain')
  await expect(confirm(page)).toBeVisible()
  // The model sees the pending preview as the frame's draft: not applied, still listening.
  expect((await frames(request)).frames[2].draft).toMatchObject({ action: 'timeline_clip', pending: true, audition: true })
  expect(queries[2].context).toEqual(queries[1].context)
  expect(queries[2].previous).toBeTruthy()
  await page.locator(prompt).press('Escape')
  // Rain is an effects layer (its track's kind; names are never read as roles), so its chips are effects edits.
  await script(request, [plan({ op: 'timeline_clip', start_s: 0.5 })])
  await page.locator('#assistant-context').getByRole('button', { name: 'Move later' }).click()
  await expect(turns).toHaveCount(4)
  await expect(turns.last()).toContainText('Rain')
  await expect(turns.last()).not.toContainText('Piano')
  expect(queries[3].context).toEqual(queries[1].context)
  expect(queries[3].previous).toBeUndefined()
})

test('a sidebar suggestion keeps the visible waveform range and an unsent draft', async ({ page }) => {
  await page.unroute('**/api/assistant/suggestions?**')
  const queries: Query[] = []
  await mock(page, async (q, r) => {
    queries.push(q)
    await r.fulfill({ json: response({ token: 'change', confirm: 'Apply' }) })
  })
  await studio(page)
  await project(page, 'Music rehearsal')
  const clip = page.locator('#pjtl [data-cid=c3]')
  const { x, y, width } = (await clip.boundingBox())!
  await page.keyboard.down('Shift')
  await page.mouse.move(x + width * 0.25, y + 30)
  await page.mouse.down()
  await page.mouse.move(x + width * 0.5, y + 30, { steps: 4 })
  await page.mouse.up()
  await page.keyboard.up('Shift')
  await expect(clip.locator('.wave-span')).toBeVisible()
  await page.locator(launch).click()
  const mute = page.locator(panel).getByRole('button', { name: 'Mute', exact: true })
  await expect(mute).toBeVisible()
  const draft = (await mute.getAttribute('title'))!
  await page.locator(prompt).fill(draft)
  await mute.click()
  await expect(confirm(page)).toBeVisible()
  await expect(page.locator(prompt)).toHaveValue(draft)
  expect(queries[0].context).toMatchObject({ clip: 'c3', direct: true })
  expect(queries[0].context.rangeStart).toBeCloseTo(2, 1)
  expect(queries[0].context.rangeEnd).toBeCloseTo(4, 1)
  await page.locator(panel).getByRole('button', { name: 'Use whole clip' }).click()
  await expect(confirm(page)).toHaveCount(0)
})

test('approvals show the actual clip and range, plus every collateral edit', async ({ page }) => {
  const many: Reply['subjects'] = Array.from({ length: 8 }, (_, i) => ({
    kind: 'track',
    id: 't' + (i + 1),
    label: i === 7 ? 'Foley' : 'Bed',
    controls:
      i === 7
        ? [
            { field: 'solo', from: false, to: true },
            { field: 'mute', from: true, to: false },
          ]
        : undefined,
    change: i === 0 ? 'removed' : 'reordered',
    from_position: i + 1,
    position: i || undefined,
    chapter: 2,
  }))
  await mock(page, async (q, route) =>
    route.fulfill({
      json: response({
        turn: q.message,
        token: q.message,
        confirm: 'Apply',
        scope: 'Other clip',
        subjects:
          q.message === 'Mix'
            ? many
            : [
                {
                  kind: 'clip',
                  id: 'c3',
                  label: 'Rain <L>',
                  change: 'updated',
                  start_s: 0,
                  end_s: 1.25,
                  controls: [
                    { field: 'gain_db', from: 0, to: -3 },
                    { field: 'pan', from: 0, to: 0.00001 },
                  ],
                },
              ],
      }),
    }),
  )
  await studio(page)
  await page.locator(launch).click()
  await ask(page, 'Solo')
  const scope = page.locator(panel + ' .edit-scope').last()
  await expect(scope).toContainText('Clip · Rain <L> (c3) · 0–1.25 s')
  await expect(scope).toContainText('Level 0 → -3 dB · Pan 0 → 0.00001')
  await expect(page.locator(panel + ' .assistant-turn')).not.toContainText('Other clip')
  await ask(page, 'Mix')
  await expect(scope.locator('summary')).toContainText('8 affected · 1 removed')
  await scope.locator('summary').click()
  await expect(scope).toContainText('Ch. 2 · Track · Bed (t1)')
  await expect(scope).toContainText('#2 → #1')
  await scope.getByRole('button', { name: 'Next' }).click()
  await expect(scope).toContainText('Foley (t8)')
  await expect(scope).toContainText('Solo Off → On · Mute On → Off')
  await expect(confirm(page).last()).toHaveText('Apply')
})

test('create with two explicit approvals, poll, follow a new clip and undo', async ({ page, request }) => {
  const projects: { name: string; id: string }[] = await (await request.get('/api/projects')).json()
  const id = projects.find((p) => p.name === 'Music rehearsal')!.id
  const accepted: string[] = []
  const questions: Query[] = []
  await mock(page, async (q, r) => {
    questions.push(q)
    await r.fulfill({
      json:
        questions.length === 1
          ? response({ confirm: 'Create project', token: 'create' })
          : response({ turn: 'p4', undo: 'saved', title: 'New layer' }),
    })
  })
  await page.route('**/api/assistant/confirm', async (route) => {
    const token = route.request().postDataJSON().token
    accepted.push(token)
    await route.fulfill({
      json:
        token === 'create'
          ? response({ turn: 'p2', refresh: 'project', project: id, token: 'add', confirm: 'Add layer' })
          : response({ turn: undefined, job: 'layer1' }),
    })
  })
  await page.route('**/api/assistant/jobs/layer1', (r) =>
    r.fulfill({
      json: response({
        turn: 'p3',
        refresh: 'project',
        project: id,
        clip: 'c2',
        title: 'Piano added',
        undo: 'undo-layer',
      }),
    }),
  )
  await page.route('**/api/assistant/undo', async (r) => {
    accepted.push(r.request().postDataJSON().token)
    await r.fulfill({ json: response({ turn: 'p5', title: 'Restored', refresh: 'project' }) })
  })
  await studio(page)
  await page.locator(launch).click()
  await ask(page, 'Start a project.')
  await expect(confirm(page)).toHaveText('Create project')
  expect(accepted).toHaveLength(0)
  await confirm(page).click()
  await expect(page.locator('#pjname')).toHaveValue('Music rehearsal')
  await expect(confirm(page)).toHaveText('Add layer')
  expect(accepted).toEqual(['create'])
  await confirm(page).click()
  await expect(page.locator(panel)).toContainText('Piano added')
  await expect(page.locator(panel + ' select:not(.assistant-mode)')).toContainText('Piano')
  await ask(page, 'Make it quieter.')
  await expect(page.locator(panel)).toContainText('New layer')
  expect(questions[1].context).toMatchObject({ project: id, clip: 'c2', workspace: 'timeline' })
  expect(questions[1].previous).toBe('p3')
  await page.locator(panel).getByRole('button', { name: 'Undo' }).click()
  await expect(page.locator(panel)).toContainText('Restored')
  expect(accepted).toEqual(['create', 'add', 'saved'])
})

test('a failed autosave blocks changes and a later edit invalidates a preview', async ({
  page,
  request,
}) => {
  const { added } = await (await request.post(own)).json()
  const base = own + '/' + added
  let saved = false
  await page.route('**' + base + '/lines', (r) =>
    saved ? r.continue() : r.fulfill({ status: 409, json: { detail: 'Save failed' } }),
  )
  const requests: Query[] = []
  await mock(page, async (q, r) => {
    requests.push(q)
    await r.fulfill({ json: response({ token: 'a', confirm: 'Approve' }) })
  })
  try {
    await studio(page)
    await page.locator('.ownrow[data-n="' + added + '"]').click()
    await expect(page.locator('.ownrow[data-n="' + added + '"]')).toHaveAttribute('aria-current', 'page')
    await page.locator('#src').fill('Do not lose this line.')
    await page.locator(launch).click()
    await ask(page, 'Edit the opening.')
    await expect(page.locator(panel)).toContainText('Ready to preview')
    expect(requests[0].context.dirty).toBe(true)
    await expect(confirm(page)).toHaveCount(0)
    saved = true
    await ask(page, 'Try the opening again.')
    await expect(confirm(page)).toBeVisible()
    expect(requests[1].context.dirty).toBe(false)
    await page.locator('#src').fill('The preferred draft.')
    await expect(confirm(page)).toHaveCount(0)
    await expect(page.locator('#src')).toHaveValue('The preferred draft.')
    await page.getByRole('button', { name: 'Conversation memory' }).click()
    const memory = page.getByRole('combobox', { name: 'Previous exchanges' })
    await expect(memory).toHaveValue('8')
    await memory.selectOption('16')
    await page.locator('#setupdone').click()
    await ask(page, 'Use the revised text for the same task.')
    await expect(confirm(page)).toBeVisible()
    expect(requests[2]).toMatchObject({ previous: 'plan1', historyOnly: true, historyTurns: 16 })
    await page.getByRole('button', { name: 'New chat' }).click()
    await ask(page, 'What is here?')
    await expect(confirm(page)).toBeVisible()
    expect(requests[3].previous).toBeUndefined()
    await page.reload()
    await page.locator(launch).click()
    await page.getByRole('button', { name: 'Conversation memory' }).click()
    await expect(memory).toHaveValue('16')
    await memory.selectOption('full')
    await page.locator('#setupdone').click()
    await ask(page, 'Check the selection again.')
    await expect.poll(() => requests.at(-1)?.historyTurns).toBe('full')
  } finally {
    await request.delete(base)
  }
})

async function coastline(request: APIRequestContext) {
  const { id } = await (
    await request.post('/api/books', {
      multipart: {
        file: {
          name: 'coastline.md',
          mimeType: 'text/markdown',
          buffer: Buffer.from('# The beach\n\nWe saw the shore.\n'),
        },
      },
    })
  ).json()
  return id as string
}

test('A chapter is the default for auditions, adjustments, apply and undo', async ({ page, request }) => {
  const id = await coastline(request)
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  const saved = async () => (await (await request.get(url)).json()).lines
  try {
    const lines = ['The wind picked up.', 'Can you hear it?', 'We went inside.'].map((text, i) => ({
      text,
      voice: i === 1 ? '阿明' : 'NARRATOR',
      res: { path: 'chapter-' + i + '.wav', dur: 3 + i },
    }))
    await expect(await request.put(url + '/lines', { data: { lines } })).toBeOK()
    const original = await saved()
    await page.addInitScript(() => localStorage.setItem('studio.strip', '1'))
    await studio(page)
    await page.locator('[data-bid="' + id + '"]').click()
    await expect(page.locator('#ln2')).toContainText(lines[2].text)
    await page.locator(launch).click()
    const clips = page.locator('#abbody [data-cid]')
    // Playback highlights the first line but does not narrow this edit.
    const preview = async (message: string, call: Parameters<typeof tool>, span = 'lines 1–3') => {
      await script(request, [tool(...call)])
      const result = page.waitForResponse(
        (r) => r.url().endsWith('/api/assistant') && r.request().method() === 'POST',
      )
      await ask(page, message)
      const reply: Reply = await (await result).json()
      await expect(confirm(page)).toBeVisible()
      expect(reply.detail).toContain(span)
      expect(reply.audio).toHaveLength(3)
      await expect(clips).toHaveCount(0)
      const mix = await request.get(reply.audio![1].url)
      await expect(mix).toBeOK()
      return mix.body()
    }
    const breeze = { description: 'A gentle breeze outdoors', role: 'ambience', source: 'wind' }
    const first = await preview('Add some breeze sound', ['sound', breeze])
    // The model sees the chapter as the default scope, not the playhead line.
    expect((await frames(request)).frames[0].selection).toMatchObject({
      default_scope: 'chapter',
      playheadLine: 1,
    })
    const box = page.locator(panel)
    const notes = box.getByText('Sound and checks', { exact: true })
    const checks = box.locator('.assistant-checks ul')
    await expect(checks).toBeHidden()
    await expect(box.locator('.assistant-chat').getByText('Add some breeze sound', { exact: true })).toBeInViewport({ ratio: 1 })
    await expect(confirm(page)).toBeInViewport({ ratio: 1 })
    await notes.click()
    await expect(checks).toBeVisible()
    await notes.click()
    await expect(checks).toBeHidden()
    await box.getByRole('button', { name: 'Play · Preview mix' }).click()
    await box.getByRole('button', { name: 'Pause · Preview mix' }).click()
    const quieter = await preview('再轻一点', ['level', { delta_db: -3 }])
    expect(quieter.equals(first)).toBe(false)
    const narrow = await preview('只用在第1至2行', ['sound', { ...breeze, passage: [1, 2] }], 'lines 1–2')
    expect(narrow.length).toBeLessThan(quieter.length)
    // A typed call re-scopes with a fresh sound on the chapter default. The
    // same relative level call then reproduces the quieter audition exactly.
    const wider = await preview('Actually, the whole chapter', ['sound', breeze])
    expect(wider.equals(first)).toBe(true)
    const again = await preview('再轻一点', ['level', { delta_db: -3 }])
    expect(again.equals(quieter)).toBe(true)
    await confirm(page).click()
    const undo = box.getByRole('button', { name: 'Undo' })
    await expect(undo).toBeVisible()
    await expect(clips).toHaveCount(1)
    expect(await saved()).toEqual(original)
    await undo.click()
    await expect(clips).toHaveCount(0)
    expect(await saved()).toEqual(original)
  } finally {
    await request.delete(base)
  }
})

test('a backing clip stays on its timeline and Enhance uses the story with optional range overrides', async ({
  page,
  request,
}) => {
  const id = await coastline(request)
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  try {
    const lines = ['We saw the shore.', 'Is that our boat?', 'The horizon was clear.'].map((text, i) => ({
      text,
      voice: 'NARRATOR',
      res: { path: 'wave-' + i + '.wav', dur: 3 + i },
    }))
    await expect(await request.put(url + '/lines', { data: { lines } })).toBeOK()
    const extras = await (
      await request.post(url + '/extras', { data: { music: 'Music', sounds: 'Sounds' } })
    ).json()
    const track = extras.tracks.find((t: { kind: string }) => t.kind === 'effects').id
    const audio = await request.get('/audio?path=audition.wav')
    await expect(audio).toBeOK()
    const { clip } = await (
      await request.post('/api/projects/' + extras.id + '/import', {
        multipart: {
          track,
          start_s: '0',
          file: { name: 'coast.wav', mimeType: 'audio/wav', buffer: await audio.body() },
        },
      })
    ).json()
    const requests: Query[] = []
    const suggestionRequests: URL[] = []
    page.on('request', (r) => {
      if (r.url().includes('/api/assistant/suggestions?')) suggestionRequests.push(new URL(r.url()))
    })
    await mock(page, async (q, r) => {
      requests.push(q)
      await r.fulfill({
        json: response({ title: 'Layer ' + requests.length, token: 'approve', confirm: 'Make change' }),
      })
    })
    await page.route('**/api/assistant/confirm', async (route) => {
      if (requests.at(-1)?.context.enhance) {
        const imported = await request.post('/api/projects/' + extras.id + '/import', {
          multipart: {
            track,
            start_s: '1',
            file: { name: 'waves.wav', mimeType: 'audio/wav', buffer: await audio.body() },
          },
        })
        expect(imported.ok()).toBeTruthy()
        await route.fulfill({
          json: response({ turn: 'score', title: 'Enhancement applied', refresh: 'book', undo: 'undo' }),
        })
        return
      }
      await request.patch('/api/projects/' + extras.id + '/clips/' + clip.id, { data: { gain_db: -3 } })
      await route.fulfill({
        json: response({
          turn: 'done',
          title: 'Layer saved',
          refresh: 'project',
          project: extras.id,
          clip: clip.id,
          undo: 'undo',
        }),
      })
    })
    await page.addInitScript(() => localStorage.setItem('studio.strip', '1'))
    await studio(page)
    await page.locator('[data-bid="' + id + '"]').click()
    await expect(page.locator('#ln1')).toContainText('Is that our boat?')
    await page.locator('#ln1 .txt').click()
    await expect(page.locator('#chapter-tools [data-workspace=timeline]')).toHaveCount(0)
    await page.locator('#abbody [data-cid="' + clip.id + '"]').click()
    await expect
      .poll(() =>
        suggestionRequests.some(
          (u) => u.searchParams.get('project') === extras.id && u.searchParams.get('clip') === clip.id,
        ),
      )
      .toBeTruthy()
    await page.locator(launch).click()
    const chip = page.locator('.assistant-attachment')
    await expect(chip).toContainText('coast')
    await chip.getByRole('button').click()
    await expect(chip).toHaveCount(0)
    await expect(page.locator(panel + ' select:not(.assistant-mode) option:checked')).toContainText('Whole chapter')
    // The first click moved the playhead to the clip's center. Pick the clip by its handle to avoid scrubbing.
    await page.locator('#abbody [data-cid="' + clip.id + '"] .pj-handle').click()
    await expect(chip).toContainText('coast')
    await ask(page, 'Lower this layer.')
    await expect(confirm(page)).toBeVisible()
    expect(requests[0].context).toMatchObject({ workspace: 'timeline', project: extras.id, clip: clip.id })
    expect(requests[0].context.book).toBeUndefined()
    await confirm(page).click()
    await expect(page.locator(panel).getByRole('button', { name: 'Undo' })).toBeVisible()
    await expect(page.locator('#pjc-gain')).toHaveValue('-3')
    await expect(page.locator('#projview')).toBeHidden()
    await expect(page.locator('#abbody')).toBeVisible()
    await page.getByRole('button', { name: 'Enhance with AI' }).click()
    const box = page.locator(panel)
    const send = box.getByRole('button', { name: 'Send message' })
    const target = box.getByLabel('AI Kakapo context')
    await expect(target.locator('option:checked')).toContainText('Auto ·')
    await expect(box.getByRole('spinbutton')).toHaveCount(0)
    await expect(send).toBeDisabled()
    await expect(box).toContainText('Layer 2')
    const chapter = {
      workspace: 'script',
      lang: 'en',
      dirty: false,
      book: id,
      chapter: 1,
    }
    expect(requests[1].message).toContain('Make it cinematic')
    expect(requests[1]).toMatchObject({ intent: 'score' })
    expect(requests[1].context).toEqual({ ...chapter, enhance: 'auto', playheadLine: 2 })
    expect(requests[1].previous).toBeUndefined()
    await target.selectOption('scene')
    await expect(confirm(page)).toHaveCount(0)
    await page.locator(prompt).fill('Let the waves come closer here.')
    await box.getByLabel('From line').fill('2')
    await box.getByLabel('To line').fill('4')
    await expect(send).toBeDisabled()
    await box.getByLabel('To line').fill('3')
    await send.click()
    await expect(box).toContainText('Layer 3')
    expect(requests[2].context).toEqual({
      ...chapter,
      enhance: 'scene',
      startLine: 2,
      endLine: 3,
    })
    expect(requests[2].previous).toBeUndefined()
    await target.selectOption('book')
    await expect(box.getByRole('spinbutton')).toHaveCount(0)
    await ask(page, 'Enhance the entire book.')
    await expect(box).toContainText('Layer 4')
    expect(requests[3].context).toEqual({ ...chapter, enhance: 'book' })
    expect(requests[3].previous).toBeUndefined()
    // The script paths stay unchanged on a backing-only edit.
    const clips = page.locator('#abbody [data-cid]')
    const count = await clips.count()
    await confirm(page).click()
    await expect(box).toContainText('Enhancement applied')
    await expect(clips).toHaveCount(count + 1)
    expect(requests[3].message).toBe('Enhance the entire book.')
    await ask(page, '  Use music sparingly.  ')
    await expect(box).toContainText('Layer 5')
    expect(requests[4].message).toBe('Use music sparingly.')
    expect(requests[4].previous).toBe('score')
    expect(requests[4].context).toEqual(requests[3].context)
    // An inspector suggestion after closing Enhance is a fresh line edit.
    await box.getByRole('button', { name: 'Close AI Kakapo' }).click()
    await page.locator('#ln1 .txt').click()
    await page.locator('#assistant-context').getByRole('button', { name: 'More restrained' }).click()
    await expect(box).toContainText('Layer 6')
    expect(requests[5].context).toEqual({
      workspace: 'script',
      book: id,
      chapter: 1,
      line: 2,
      direct: true,
      dirty: false,
      lang: 'en',
    })
    expect(requests[5].previous).toBeUndefined()
    await box.getByRole('button', { name: 'Close AI Kakapo' }).click()
    const inspector = page.getByLabel('Ask about this line')
    await inspector.fill('把这句话的语速加快10%')
    await inspector.press('Enter')
    await expect(box).toContainText('Layer 7')
    expect(requests[6].context).toEqual(requests[5].context)
    expect(requests[6].previous).toBeUndefined()
    expect(requests[6].message).toBe('把这句话的语速加快10%')
    await expect(page.locator(prompt)).toHaveValue('')
  } finally {
    await request.delete(base)
  }
})

test('composer stops planning by request id, preserves the draft and ignores late replies', async ({
  page,
}) => {
  let release!: () => void
  const gate = new Promise<void>((r) => (release = r))
  const questions: Query[] = []
  const stopped: string[] = []
  await mock(page, async (q, r) => {
    questions.push(q)
    if (questions.length > 2) return r.fulfill({ json: response({ title: 'New answer' }) })
    await gate
    await r.fulfill({ json: response({ title: 'Unexpected late answer' }) })
  })
  await page.route('**/api/assistant/stop', async (r) => {
    stopped.push(r.request().postDataJSON().requestId)
    await r.fulfill({ json: { stopped: true } })
  })
  await studio(page)
  await page.locator(launch).click()
  const composer = page.locator(panel + ' .assistant-composer')
  const stop = composer.getByRole('button', { name: 'Stop request' })
  const field = page.locator(prompt)
  const original = 'Could you review this?'
  try {
    await ask(page, original)
    await expect(composer.getByRole('status')).toHaveText('Planning')
    await expect(composer).toContainText('Local')
    await expect(composer.getByRole('timer')).toHaveText(/^0:0[1-9]$/)
    await expect(composer.getByRole('button', { name: 'Send message' })).toHaveCount(0)
    await stop.click()
    await expect(page.locator(panel + ' .assistant-note')).toHaveText('Stopped')
    await expect(field).toHaveValue(original)
    expect(questions[0].requestId).toMatch(/^[a-z0-9_-]{12,100}$/i)
    await expect.poll(() => stopped).toEqual([questions[0].requestId])
    await field.press('Enter')
    await expect(stop).toBeVisible()
    const followup = 'Try something else.'
    await field.fill(followup)
    await field.press('Enter')
    await expect.poll(() => questions.length).toBe(2)
    expect(questions[1].requestId).not.toBe(questions[0].requestId)
    await stop.click()
    await expect.poll(() => stopped[1]).toBe(questions[1].requestId)
    await expect(field).toHaveValue(followup)
    await field.press('Enter')
    await expect(page.locator(panel)).toContainText('New answer')
    expect(questions[2].message).toBe(followup)
  } finally {
    release()
  }
  await expect(composer.getByRole('timer')).toHaveCount(0)
  await expect(page.locator(panel)).not.toContainText('Unexpected late answer')
})

test('applying an approved edit keeps status visible and does not offer a false stop', async ({ page }) => {
  await mock(page, async (_, r) =>
    r.fulfill({ json: response({ job: 'apply', cancelable: false, turn: undefined }) }),
  )
  await page.route('**/api/assistant/jobs/apply', (r) =>
    r.fulfill({ json: response({ title: 'Applied successfully' }) }),
  )
  await studio(page)
  await page.locator(launch).click()
  await ask(page, 'Apply the change')
  const composer = page.locator(panel + ' .assistant-composer')
  await expect(composer.getByRole('status')).toHaveText('Applying')
  await expect(composer.getByRole('button', { name: 'Cannot stop this step' })).toBeDisabled()
  await page.locator(prompt).fill('Next question')
  await expect(page.locator(panel)).toContainText('Applied successfully')
  await expect(page.locator(prompt)).toHaveValue('Next question')
  await expect(composer.getByRole('button', { name: 'Send message' })).toBeEnabled()
})

test('local previews play one at a time, jobs cancel without replay, retries preserve the draft', async ({
  page,
}) => {
  const remote: string[] = []
  page.on('request', (r) => {
    if (!r.url().startsWith('http://127.0.0.1')) remote.push(r.url())
  })
  let attempt = 0
  await mock(page, async (_, r) => {
    attempt++
    if (attempt === 1) return r.fulfill({ status: 409, json: { detail: 'That take was moved.' } })
    if (attempt === 2)
      return r.fulfill({
        json: response({
          turn: 'audio',
          used: 'model',
          model: 'Local director',
          intro: 'Listen for the pause after <first>.\n\nThe second take holds it longer.',
          warning: 'Limited to this clip.',
          audio: [
            { url: '/audio?path=audition.wav', label: 'Original' },
            { url: '/audio?path=wave-1.wav', label: 'Repair' },
            { url: 'https://invalid.example.test/private', label: 'External' },
          ],
        }),
      })
    await r.fulfill({ json: response({ turn: undefined, job: 'preview', cancelable: true }) })
  })
  let release!: () => void
  let pending = false,
    cancelled = 0
  const gate = new Promise<void>((r) => (release = r))
  await page.route('**/api/assistant/jobs/preview', async (r) => {
    if (cancelled) return r.fulfill({ json: response({ title: 'Cancelled' }) })
    pending = true
    await gate
    await r.fulfill({
      json: response({ title: 'Unexpected late result', token: 'bad', confirm: 'Continue' }),
    })
  })
  await page.route('**/api/assistant/jobs/preview/cancel', async (r) => {
    cancelled++
    await r.fulfill({ json: response({ turn: undefined, job: 'preview', cancelable: true }) })
  })
  await studio(page)
  await page.locator(launch).click()
  const box = page.locator(panel)
  await ask(page, 'Play the two takes')
  await expect(box.getByRole('alert')).toContainText('That take was moved.')
  await expect(page.locator(prompt)).toHaveValue('Play the two takes')
  await page.locator(prompt).press('Enter')
  await expect(box).toContainText('Limited to this clip.')
  await expect(box).toContainText('Local director')
  await expect(box.locator('.assistant-byline + .assistant-prose')).toContainText('after <first>.')
  await expect(box.locator('.assistant-prose + h3')).toHaveText('Ready to preview')
  await expect(box).toContainText('No saved changes.')
  await expect(box.locator('audio')).toHaveCount(2)
  await box.getByRole('button', { name: 'Play · Original' }).click()
  await expect(box.getByRole('button', { name: 'Pause · Original' })).toBeVisible()
  await box.getByRole('button', { name: 'Play · Repair' }).click()
  await expect(box.getByRole('button', { name: 'Play · Original' })).toBeVisible()
  expect(remote).toHaveLength(0)
  await ask(page, 'Run the next preview.')
  await expect.poll(() => pending).toBe(true)
  const composer = box.locator('.assistant-composer')
  await expect(composer.getByRole('status')).toHaveText('Rendering preview')
  await composer.getByRole('button', { name: 'Cancel job' }).click()
  await expect(composer.getByRole('status')).toHaveText('Stopping')
  await expect(composer.getByRole('button', { name: 'Stopping' })).toBeDisabled()
  release()
  await expect(box).toContainText('Cancelled')
  await expect(box).not.toContainText('Unexpected late result')
  expect(attempt).toBe(3)
  expect(cancelled).toBe(1)
})

test('compact Mac layout keeps launchers usable across Review, exports and narrow screens', async ({
  page,
}) => {
  await page.setViewportSize({ width: 815, height: 603 })
  await page.emulateMedia({ colorScheme: 'dark' })
  await studio(page)
  await page.locator('html').evaluate((el) => el.classList.add('macapp', 'glass'))
  const queries: Query[] = []
  await mock(page, async (q, r) => {
    queries.push(q)
    await r.fulfill({ json: response({ title: 'Review context' }) })
  })
  await page.locator('#sidebtn').click()
  await project(page, 'Radio rehearsal')
  await page.locator('#project-workspace [data-workspace=review]').click()
  await expect(page.locator('[data-recording-review] [data-passage]').first()).toBeVisible()
  await page.locator(launch).click()
  await ask(page, 'Check the current guest.')
  await expect(page.locator(panel)).toContainText('Review context')
  expect(queries[0].context.workspace).toBe('review')
  expect(queries[0].context.clip).toBeTruthy()
  await page.keyboard.press('Escape')
  await page.locator('#sidebtn4').click()
  await page.locator('#tab-exports').click()
  await page.setViewportSize({ width: 390, height: 630 })
  await expect(page.locator(launch)).toBeInViewport({ ratio: 1 })
  await page.locator(launch).click()
  await expect(page.locator(prompt)).toBeFocused()
  await expect(page.locator(panel).getByRole('button', { name: 'Close AI Kakapo' })).toBeInViewport({
    ratio: 1,
  })
  expect(await page.locator(panel).evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true)
  await page.keyboard.press('Escape')
  await expect(page.locator(launch)).toBeFocused()
})

test('Exports offers the saved library without borrowing the previous book or timeline', async ({
  page,
  request,
}) => {
  await page.unroute('**/api/assistant?lang=*')
  await studio(page)
  await page.locator('#tab-exports').click()
  await page.keyboard.press('Control+j')
  const sidebar = page.locator(panel)
  await expect(sidebar).toContainText('Show recent exports')
  await sidebar.getByRole('button', { name: 'More examples' }).click()
  await expect(sidebar).not.toContainText('Export this chapter')
  await expect(sidebar).not.toContainText('Export this project')
  await expect(sidebar).not.toContainText('Review this chapter')
  await sidebar.getByRole('button', { name: /Show recent exports/ }).click()
  await expect(page.locator(prompt)).toHaveValue('Show recent exports')
  await script(request, [plan({ op: 'list_exports' }), reply('These are your saved exports.')])
  const waiting = page.waitForResponse(
    (r) => r.url().endsWith('/api/assistant') && r.request().method() === 'POST',
  )
  await page.locator(prompt).press('Enter')
  const response = await waiting
  const result = await response.json()
  expect(response.request().postDataJSON().context).toMatchObject({ workspace: 'exports' })
  // The model is offered the export library, never a chapter or timeline edit.
  const [offered] = (await frames(request)).frames
  expect(offered).toMatchObject({ workspace: 'exports', user: 'Show recent exports' })
  expect(offered.selection).not.toHaveProperty('book')
  expect(offered.selection).not.toHaveProperty('project')
  const operations = Object.keys(offered.tools.plan.operations!)
  expect(operations).toContain('list_exports')
  for (const op of ['timeline_clip', 'score', 'export', 'export_chapter'])
    expect(operations).not.toContain(op)
  expect(result).toMatchObject({ action: 'list_exports', title: 'Saved exports' })
  expect(result.token).toBeUndefined()
  await expect(sidebar).toContainText('These are your saved exports.')
  await expect(confirm(page)).toHaveCount(0)
})

test('a side question is chat only and returning to the audition never confirms an edit', async ({
  page,
}) => {
  const seen: string[] = []
  const preview = response({
    action: 'book-ambience',
    used: 'model',
    model: 'New local model',
    detail: 'A distant ventilation fan',
    audio: [{ label: 'Solo', url: '/audio?path=demo.wav' }],
    confirm: 'Apply layer',
    token: 'first',
  })
  await mock(page, async (q, r) => {
    seen.push(q.message)
    await r.fulfill({
      json: q.previous
        ? response({
            used: 'model',
            action: 'discussion',
            turn: 'side',
            detail: 'Keep the sound quiet.',
            checked: ['Chapter 7 · lines 3, 4'],
            resume: 'preview',
          })
        : preview,
    })
  })
  await page.route('**/api/assistant/resume', async (r) => {
    const restore = r.request().postDataJSON()
    expect(restore.turn).toBe('side')
    expect(restore.context.lang).toBe('en')
    seen.push('return')
    await r.fulfill({ json: { ...preview, token: 'fresh', turn: 'second' } })
  })
  await page.route('**/api/assistant/confirm', async (r) => {
    seen.push(r.request().postDataJSON().token)
    await r.fulfill({ json: response({ turn: 'done', detail: 'Audition accepted' }) })
  })
  await studio(page)
  await page.locator(launch).click()
  await ask(page, 'Make this sound like an office')
  await expect(confirm(page)).toBeVisible()
  await ask(page, 'Any mixing advice?')
  const box = page.locator(panel)
  await expect(box.getByText('Chat only')).toBeVisible()
  await expect(confirm(page)).toHaveCount(0)
  const evidence = box.getByText('Chapter 7 · lines 3, 4')
  await expect(evidence).toBeVisible()
  await box.getByText('Checked locally').click()
  await expect(evidence).toBeHidden()
  await box.getByRole('button', { name: 'Back to preview' }).click()
  await expect(confirm(page)).toBeVisible()
  expect(seen).toEqual(['Make this sound like an office', 'Any mixing advice?', 'return'])
  await confirm(page).click()
  await expect(box.getByText('Audition accepted')).toBeVisible()
  expect(seen.at(-1)).toBe('fresh')
})

test('try as edit reuses only the original words and scope without confirming or losing a draft', async ({
  page,
}) => {
  const seen: (Query & { intent?: string })[] = []
  await mock(page, async (query, route) => {
    seen.push(query)
    await route.fulfill({
      json: response(
        seen.length === 1
          ? {
              action: 'discussion',
              used: 'model',
              model: 'Local model',
              canPlan: true,
              detail: 'You could bring the wind down. The dialogue could stay exactly as it is.',
            }
          : {
              action: 'book-sound-edit',
              used: 'model',
              title: 'Changed level',
              detail: 'Wind −2 dB',
              token: 'new',
              confirm: 'Apply layer',
              turn: 'edit2',
            },
      ),
    })
  })
  let commits = 0
  await page.route('**/api/assistant/confirm', (r) => {
    commits++
    return r.abort()
  })
  await studio(page)
  await page.locator(launch).click()
  await ask(page, 'Please give it more space.')
  const box = page.locator(panel)
  await expect(box.getByText('Chat only')).toBeVisible()
  await page.locator(prompt).fill('Keep this unsent draft')
  await box.getByRole('button', { name: 'Try as an edit' }).click()
  await expect(confirm(page)).toHaveText('Apply layer')
  expect(seen).toHaveLength(2)
  expect(seen[1].message).toBe(seen[0].message)
  expect(seen[1].previous).toBe('plan1')
  expect(seen[1].intent).toBe('preview')
  expect(seen[1].context.workspace).toEqual(seen[0].context.workspace)
  await expect(page.locator(prompt)).toHaveValue('Keep this unsent draft')
  expect(commits).toBe(0)
})

test('separate previews need distinct approvals and dismissal keeps the previous undo', async ({
  page,
}) => {
  const calls: string[] = []
  await mock(page, async (_, route) => {
    await route.fulfill({
      json: response({ token: 'first', confirm: 'Apply level', canReviseStep: true, remaining: ['Adjust the pan'] }),
    })
  })
  await page.route('**/api/assistant/confirm', async (route) => {
    calls.push(route.request().postDataJSON().token)
    await route.fulfill({
      json: response({
        title: 'Level applied',
        turn: 'receipt',
        remaining: ['Adjust the pan'],
        canAdvance: true,
        undo: 'revert',
      }),
    })
  })
  await page.route('**/api/assistant/advance', async (route) => {
    expect(route.request().postDataJSON()).toMatchObject({
      turn: 'receipt',
      context: { workspace: 'timeline', clip: 'c2' },
    })
    calls.push('advance')
    await route.fulfill({
      json: response({ turn: 'second', token: 'second', confirm: 'Apply pan', undo: 'revert' }),
    })
  })
  await page.route('**/api/assistant/undo', async (route) => {
    calls.push(route.request().postDataJSON().token)
    await route.fulfill({ json: response({ title: 'Level restored', turn: 'restored' }) })
  })
  await studio(page)
  await project(page, 'Music rehearsal')
  await page.locator('#pjtl [data-cid=c2]').click()
  await page.locator(launch).click()
  await ask(page, 'Set the level then pan right')
  await expect(page.locator('.assistant-next')).toContainText('Adjust the pan')
  await expect(page.locator('.assistant-next')).toContainText('Describe it in chat')
  const next = page.getByRole('button', { name: 'Preview next step' })
  await expect(next).toHaveCount(0)
  await confirm(page).click()
  await expect(next).toBeVisible()
  expect(calls).toEqual(['first'])
  await next.click()
  await expect(confirm(page)).toHaveText('Apply pan')
  await page.locator(panel).getByRole('button', { name: 'Dismiss', exact: true }).click()
  await expect(page.locator(panel)).toContainText('Preview dismissed')
  await page.locator(panel).getByRole('button', { name: 'Undo', exact: true }).click()
  await expect(page.locator(panel)).toContainText('Level restored')
  expect(calls).toEqual(['first', 'advance', 'revert'])
})

test('Enhance previews a partial chapter without reattaching the dismissed line', async ({
  page,
  request,
}) => {
  const id = await coastline(request)
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  try {
    const lines = ['The cabin was quiet.', 'Who was there?', 'The lights went out.'].map((text, i) => ({
      text,
      voice: 'NARRATOR',
      res: i === 2 ? null : { path: 'chapter-mix-' + i + '.wav', dur: 3 + i },
    }))
    await expect(await request.put(url + '/lines', { data: { lines } })).toBeOK()
    await studio(page)
    await page.locator('[data-bid="' + id + '"]').click()
    await page.locator('#ln1 .txt').click()
    await page.locator(launch).click()
    const box = page.locator(panel)
    await expect(box.locator('.assistant-attachment')).toContainText('Line 2')
    await box.getByRole('button', { name: 'Remove selection' }).click()
    await page.locator(prompt).fill('An unsent note')
    await page.locator('#chapter-tools .enhance-chapter').click()
    await expect(box).toContainText('Chapter 1 · lines 1–2')
    await expect(box).toContainText('Unrecorded lines')
    await expect(page.locator(prompt)).toHaveValue('An unsent note')
    await expect(confirm(page)).toHaveText('Render preview')
    await confirm(page).click()
    await expect(box.locator('.assistant-audio audio')).toHaveCount(3)
    await expect(confirm(page)).toHaveText('Apply to timeline')
    await confirm(page).click()
    await box.getByRole('button', { name: 'Undo' }).click()
    await expect(box.locator('.assistant-turn').last()).toContainText('Previous mix restored')
    await expect(box.locator('.assistant-pending')).toHaveCount(0)
    const chapter = await (await request.get(url)).json()
    expect(chapter.lines.map((l: { text: string }) => l.text)).toEqual(lines.map((l) => l.text))
    expect(chapter.lines[2].res).toBeFalsy()
  } finally {
    await request.delete(base)
  }
})

test('assistant offers only live editor controls and leaves navigation to the user', async ({ page }) => {
  let command = 'show_keyboard_shortcuts'
  await mock(page, async (query, route) => {
    const { controls, controlLabels } = route.request().postDataJSON()
    expect(Object.keys(controlLabels)).toEqual(controls)
    expect(controlLabels.show_keyboard_shortcuts).toMatch(/shortcuts/i)
    expect(controls).toContain('show_keyboard_shortcuts')
    expect(controls).not.toContain('delete_project')
    if (query.context.project && command === 'zoom_in') expect(controls).toContain('zoom_in')
    if (command === 'delete_project') expect(controls).not.toContain('zoom_in')
    await route.fulfill({ json: response({ action: 'control', command }) })
  })
  await studio(page)
  await project(page, 'Transcript practice')
  await expect(page.locator('#pjzin')).toBeVisible()
  await page.keyboard.press('Control+j')
  await ask(page, 'Show keyboard shortcuts')
  await expect(confirm(page)).toBeVisible()
  await expect(page.locator('dialog[open]')).toHaveCount(0)
  await confirm(page).click()
  await expect(page.locator('dialog[open]')).toHaveCount(1)
  await page.keyboard.press('Escape')
  command = 'zoom_in'
  await ask(page, '放大时间线')
  await expect(confirm(page)).toHaveText(/zoom in/i)
  await page.locator('#pjzin').evaluate((el: HTMLButtonElement) => {
    el.disabled = true
  })
  await confirm(page).click()
  await expect(page.locator(panel)).toContainText('That control changed')
  command = 'delete_project'
  await ask(page, 'Show me an unavailable control')
  await expect(page.locator(panel + ' .assistant-error')).toBeVisible()
  await expect(confirm(page)).toHaveCount(0)
})

/** The Director's scene reading for the Add Audio chapter: which sound each narration line makes, then its recheck. */
const cue = (sound: string, quote: string, count = 1) => ({
  sound, air: 'normal', quote, count, side: 'center', motion: 'still', variant: 'default',
})
const foleyReading: Reading[] = [
  {
    field: 'cues',
    answer: {
      location: 'room',
      cues: { 1: cue('bell', 'The bell rang twice', 2), 2: cue('none', ''), 3: cue('door', '门突然打开了') },
    },
  },
  { field: 'events', answer: { events: { 1: 'bell', 3: 'door' } } },
]

async function foleyChapter(request: APIRequestContext) {
  const id = await coastline(request)
  const url = '/api/books/' + id + '/chapters/1'
  const lines = ['The bell rang twice.', 'Nobody moved.', '门突然打开了。'].map((text, i) => ({
    text,
    label: 'NARRATOR',
    voice: 'NARRATOR',
    res: { path: 'chapter-foley-' + i + '.wav', dur: i === 1 ? 52 : 3 + i },
  }))
  await expect(await request.put(url + '/lines', { data: { lines } })).toBeOK()
  const extras = await request.post(url + '/extras', { data: { music: 'Score', sounds: 'Sounds' } })
  await expect(extras).toBeOK()
  const project = await extras.json()
  const tracks = async () => (await (await request.get('/api/projects/' + project.id)).json()).tracks
  return { id, tracks }
}

async function chapterEffects(page: Page, id: string) {
  await studio(page)
  await page.locator('[data-bid="' + id + '"]').click()
  await page.locator('#ln1 .txt').click()
  if (!(await page.locator('#abbody').isVisible())) await page.locator('#abbtn').click()
  await page.locator('#abadd').click()
  const sent = page.waitForRequest((r) => r.url().endsWith('/api/actions/preview'))
  await page.getByRole('menuitem', { name: 'Sound effects for entire chapter…' }).click()
  return (await sent).postDataJSON()
}

test('without a chat model, chapter effects find no cues and change nothing', async ({ page, request }) => {
  const { id, tracks } = await foleyChapter(request)
  try {
    const before = await tracks()
    expect((await chapterEffects(page, id)).steps).toEqual([{ op: 'score', layers: ['effects'] }])
    const box = page.locator(panel)
    await confirm(page).click()
    // Studio reads no sound from the words: nothing to apply, and the preview is not reported as an edit.
    await expect(box).toContainText('No sound cues found')
    await expect(box.getByRole('button', { name: 'Apply to timeline' })).toHaveCount(0)
    expect(await tracks()).toEqual(before)
  } finally {
    await request.delete('/api/books/' + id)
  }
})

test("Add Audio scores the Director's effects for the chapter and reuses the empty Sounds track", async ({
  page,
  request,
}) => {
  const { id, tracks } = await foleyChapter(request)
  const base = '/api/books/' + id
  try {
    const before = await tracks()
    await script(request, [], foleyReading)
    await studio(page)
    await page.locator('[data-bid="' + id + '"]').click()
    await page.locator('#ln1 .txt').click()
    if (!(await page.locator('#abbody').isVisible())) await page.locator('#abbtn').click()
    await page.locator('#abadd').click()
    const sent = page.waitForRequest((r) => r.url().endsWith('/api/actions/preview'))
    await page.getByRole('menuitem', { name: 'Sound effects for entire chapter…' }).click()
    // Typed arguments, as the Actions form sends them. No prose for anything to interpret.
    const body = (await sent).postDataJSON()
    expect(body.steps).toEqual([{ op: 'score', layers: ['effects'] }])
    expect(body.message).toBeUndefined()
    const box = page.locator(panel)
    await expect(box).toContainText('Chapter 1 · lines 1–3')
    await expect(confirm(page)).toHaveText('Render preview')
    await confirm(page).click()
    await expect(box.locator('.assistant-audio audio')).toHaveCount(3)
    await expect(confirm(page)).toHaveText('Apply to timeline')
    const menu = box.locator('.audition-browser')
    await expect(menu).toContainText('2 changes')
    const choose = menu.getByRole('combobox', { name: 'Jump to cue' })
    const changes = menu.getByRole('group', { name: 'Proposed changes' })
    await expect(changes.getByRole('button')).toHaveCount(2)
    await expect(choose.locator('option').nth(2)).toContainText('Bell · 2/2')
    await expect(choose.locator('option').nth(3)).toContainText('Door')
    const full = menu.getByRole('button', { name: /Full chapter/ })
    await expect(full).toBeVisible()
    await full.click()
    await expect(full).toHaveCount(0)
    const audio = box.locator('.assistant-audio audio')
    await expect
      .poll(() =>
        audio.evaluateAll(
          (els: HTMLAudioElement[]) => els.length === 3 && els.every((a) => a.duration > 55),
        ),
      )
      .toBe(true)
    await choose.selectOption('2')
    await expect
      .poll(() =>
        audio.evaluateAll((els: HTMLAudioElement[]) => els.every((a) => a.currentTime > 50 && a.paused)),
      )
      .toBe(true)
    await box.getByRole('button', { name: 'Play · Preview mix' }).click()
    await expect
      .poll(() => audio.nth(1).evaluate((el: HTMLAudioElement) => !el.paused && el.currentTime > 50))
      .toBe(true)
    await menu.getByRole('button', { name: 'Previous cue' }).click()
    await expect
      .poll(() =>
        audio.evaluateAll((els: HTMLAudioElement[]) => els.every((a) => a.currentTime < 5 && a.paused)),
      )
      .toBe(true)
    await menu.getByRole('button', { name: 'Next cue' }).click()
    await expect(choose).toHaveValue('2')
    await changes.getByRole('button', { name: /Bell/ }).click()
    await expect(choose).toHaveValue('0')
    expect(await tracks()).toEqual(before)
    await confirm(page).click()
    await expect(box.getByRole('button', { name: 'Undo' })).toBeVisible()
    const after = await tracks()
    expect(after.map((t: { id: string }) => t.id)).toEqual(before.map((t: { id: string }) => t.id))
    expect(after.find((t: { name: string }) => t.name === 'Sounds').clips).toHaveLength(2)
    await box.getByRole('button', { name: 'Undo' }).click()
    await expect(box.locator('.assistant-turn').last()).toContainText('Previous mix restored')
    expect(await tracks()).toEqual(before)
  } finally {
    await request.delete(base)
  }
})

test('the change list follows individual strikes across pages and keeps every edit in scope', async ({
  page,
}) => {
  const cues = Array.from({ length: 9 }, (_, i) => ({
    at: i + 1,
    label: 'Effect ' + i,
    change: 'Effect ' + i,
    group: i,
  }))
  await mock(page, async (_, route) => {
    await route.fulfill({
      json: response({
        action: 'book-score',
        token: 'pending',
        confirm: 'Apply to timeline',
        audio: [{ label: 'Preview mix', url: '/audio?path=audition.wav' }],
        auditions: {
          kind: 'mix',
          selected: 0,
          items: [
            {
              chapter: 1,
              duration: 12,
              changes: 9,
              cues: [...cues, { at: 10, label: 'Strike 2', group: 7 }],
            },
          ],
        },
      }),
    })
  })
  await studio(page)
  await page.locator(launch).click()
  await ask(page, 'Score this chapter')
  const menu = page.locator(panel + ' .audition-browser')
  await expect(menu).toContainText('9 changes')
  await expect(menu).toContainText('1–6 / 9')
  const rows = menu.getByRole('group', { name: 'Proposed changes' })
  await expect(rows.getByRole('button')).toHaveCount(6)
  await menu.getByRole('button', { name: 'Next', exact: true }).click()
  await expect(menu).toContainText('7–9 / 9')
  await rows.getByRole('button', { name: /Effect 8/ }).click()
  const selector = menu.getByRole('combobox', { name: 'Jump to cue' })
  await expect(selector).toHaveValue('8')
  await selector.selectOption('0')
  await expect(rows.locator('[aria-current]')).toContainText('Effect 0')
  await selector.selectOption('9')
  await expect(rows.locator('[aria-current]')).toContainText('Effect 7')
  await expect(menu).toContainText('7–9 / 9')
  await expect(menu).toContainText('Apply includes all proposed changes.')
  await expect(confirm(page)).toHaveText('Apply to timeline')
})

test('switching the pace audition preserves the entire chapter approval and undo', async ({
  page,
  request,
}) => {
  const id = await coastline(request)
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  const saved = async () => (await (await request.get(url)).json()).lines
  try {
    const lines = ['They waited for the lights.', '是谁？', 'There was no reply.'].map((text, i) => ({
      text,
      voice: i === 1 ? '阿明' : 'NARRATOR',
      label: i === 1 ? '阿明' : 'NARRATOR',
      res: { path: 'studio/cache/sp_pace-preview-' + i + '.wav', dur: 3 + i },
    }))
    await expect(await request.put(url + '/lines', { data: { lines } })).toBeOK()
    const original = await saved()
    await studio(page)
    await page.locator('[data-bid="' + id + '"]').click()
    await expect(page.locator('#ln2')).toContainText(lines[2].text)
    await page.locator(launch).click()
    await script(request, [plan({ op: 'pace', direction: 'faster', percent: 10, speakers: ['narrator'] })])
    await ask(page, 'Make the narrator in this chapter 10% faster.')
    const box = page.locator(panel)
    await expect(confirm(page)).toHaveText('Apply pace')
    const menu = box.locator('.audition-browser')
    await expect(menu).toContainText('Recorded line 1 of 2')
    await expect(menu.locator('option')).toHaveCount(2)
    await menu.getByRole('button', { name: 'Next line' }).click()
    await expect(menu).toContainText('Recorded line 2 of 2')
    await expect(menu.locator('option:checked')).toContainText('Line 3')
    const players = box.locator('.assistant-audio audio')
    await expect(players.nth(0)).toHaveAttribute('src', /pace-preview-2.wav/)
    const heard = await players
      .nth(1)
      .evaluate((el: HTMLAudioElement) => new URL(el.src).searchParams.get('path'))
    expect(await saved()).toEqual(original)
    await confirm(page).click()
    const undo = box.getByRole('button', { name: 'Undo' })
    await expect(undo).toBeVisible()
    const applied = await saved()
    expect(applied[0].res.path).not.toBe(original[0].res.path)
    expect(applied[1]).toEqual(original[1])
    expect(applied[2].res.path).toEqual(heard)
    await undo.click()
    await expect.poll(saved).toEqual(original)
  } finally {
    await request.delete(base)
  }
})

test('long read-only reports have every finding and recording without preloading all the files', async ({
  page,
}) => {
  const details = Array.from({ length: 35 }, (_, i) => 'Line ' + (i + 1) + ' · noisy')
  await mock(page, async (_, route) => {
    await route.fulfill({
      json: response({
        action: 'book-review',
        title: '35 lines flagged',
        details,
        audio: details.map((label, i) => ({ label, url: '/audio?path=audition.wav&n=' + i })),
      }),
    })
  })
  await studio(page)
  await page.locator(launch).click()
  await ask(page, 'Review this chapter')
  const box = page.locator(panel)
  const recordings = box.getByRole('combobox', { name: 'Choose recording' })
  await expect(recordings.locator('option')).toHaveCount(35)
  await expect(box.locator('audio')).toHaveCount(1)
  await recordings.selectOption('34')
  await expect(box.locator('audio')).toHaveAttribute('src', /n=34$/)
  await expect(box.getByRole('button', { name: 'Next recording' })).toBeDisabled()
  await box.getByRole('button', { name: 'Previous recording' }).click()
  await expect(recordings).toHaveValue('33')
  const pages = box.locator('.assistant-checks')
  await expect(pages).toContainText('1–8 / 35')
  for (let i = 0; i < 4; i++) await pages.getByRole('button', { name: 'Next', exact: true }).click()
  await expect(pages).toContainText('33–35 / 35')
  await expect(pages).toContainText('Line 35 · noisy')
  await expect(confirm(page)).toHaveCount(0)
})
