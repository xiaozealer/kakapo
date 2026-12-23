import { expect, test, type Page, type APIRequestContext, type Locator } from '@playwright/test'
import type { Context } from '../src/features/assistant/protocol'

const prompt = '#edit-with-ai'
const panel = '#assistant-panel'
const answer = { turn: 'turn1', title: 'Selected passage', scope: 'One clip', detail: '', used: 'rules' }
type Query = { context: Context; message: string; previous?: string }
async function projects(request: APIRequestContext) {
  const rows: { id: string; name: string }[] = await (await request.get('/api/projects')).json()
  return (name: string) => rows.find((r) => r.name === name)!.id
}
async function clickEdit(page: Page, target: Locator) {
  await target.click({ button: 'right' })
  await page.locator('#pjctx [data-do=assistant]').click()
  await expect(page.locator(prompt + ' textarea')).toBeFocused()
}
async function send(page: Page, message: string, selector = prompt) {
  const input = page.locator(selector + ' textarea')
  await input.fill(message)
  await input.press('Enter')
}
async function finder(page: Page, project: string) {
  await page.evaluate(
    (project) => window.dispatchEvent(new CustomEvent('studio:openProject', { detail: { project } })),
    project,
  )
}
test.beforeEach(async ({ page }) => {
  page.on('pageerror', (e) => {
    throw e
  })
})
test('a right-click on another clip binds that clip, supports before and after, approval, undo, and Ctrl-click', async ({
  page,
}) => {
  // Exercise the same Mac fallback on Linux CI where Control-click otherwise means a left click.
  await page.addInitScript(() => Object.defineProperty(navigator, 'platform', { value: 'MacIntel' }))
  const requests: Query[] = []
  const writes: string[] = []
  await page.route('**/api/assistant', (r) => {
    requests.push(r.request().postDataJSON())
    return r.fulfill({
      json: {
        ...answer,
        token: 'pending',
        confirm: 'Use edit',
        audio: [
          { label: 'Before', url: '/audio?path=workbench-0.wav' },
          { label: 'After', url: '/audio?path=workbench-1.wav' },
        ],
      },
    })
  })
  await page.route('**/api/assistant/confirm', (r) => {
    writes.push(r.request().postDataJSON().token)
    return r.fulfill({
      json: {
        ...answer,
        title: 'Saved edit',
        turn: 'turn2',
        undo: 'revert',
        refresh: 'project',
        clip: 'c2',
      },
    })
  })
  await page.route('**/api/assistant/undo', (r) => {
    writes.push(r.request().postDataJSON().token)
    return r.fulfill({
      json: { ...answer, title: 'Restored audio', turn: 'turn3', refresh: 'project', clip: 'c2' },
    })
  })
  await page.goto('/')
  await page.locator('.pj-item').filter({ hasText: 'Music rehearsal' }).click()
  const first = page.locator('#pjtl [data-cid=c1]')
  const second = page.locator('#pjtl [data-cid=c2]')
  await first.click()
  await second.click({ button: 'right' })
  await expect(page.locator('#pjctx [data-do=del]')).toBeVisible()
  await page.locator('#pjctx [data-do=assistant]').click()
  const box = page.locator(prompt)
  await expect(box).toContainText('Piano')
  await expect(box.getByRole('button', { name: 'Whole clip' })).toHaveAttribute('aria-pressed', 'true')
  await send(page, 'Fade it out.')
  const desk = page.locator(panel)
  await expect(desk.locator('audio')).toHaveCount(2)
  expect(requests[0].context).toMatchObject({ clip: 'c2', workspace: 'timeline', direct: true })
  expect(requests[0].context.rangeStart).toBeUndefined()
  expect(requests[0].context.rangeEnd).toBeUndefined()
  expect(writes).toEqual([])
  await desk.getByRole('button', { name: 'Use edit' }).click()
  await desk.getByRole('button', { name: 'Undo' }).click()
  await expect(desk).toContainText('Restored audio')
  expect(writes).toEqual(['pending', 'revert'])
  await first.click({ modifiers: ['Control'] })
  await page.locator('#pjctx [data-do=assistant]').click()
  await expect(box).toContainText('The last question')
  await send(page, 'Brighten this voice.')
  await expect.poll(() => requests.length).toBe(2)
  expect(requests[1].context.clip).toEqual('c1')
  expect(requests[1].previous).toBeUndefined()
})
test('reverse Shift-drag uses only visible clip-relative time and never sends a range after deselection', async ({
  page,
  request,
}) => {
  const project = (await projects(request))('Music rehearsal')
  await page.route('**/api/assistant/suggestions?**', (route) => {
    const selected = new URL(route.request().url()).searchParams.has('rangeStart')
    return route.fulfill({
      json: {
        suggestions: selected
          ? [{ label: 'Mute', message: 'Mute the selection.' }]
          : [{ label: 'Loop', message: 'Loop to end.' }],
      },
    })
  })
  await page.route('**/api/projects/' + project + '?all=1', async (route) => {
    const response = await route.fetch()
    const json = await response.json()
    Object.assign(json.clips.c2, { start_s: 3, dur_s: 4, trim: { start_s: 2, end_s: 6 } })
    await route.fulfill({ response, json })
  })
  const requests: Query[] = []
  await page.route('**/api/assistant', (r) => {
    requests.push(r.request().postDataJSON())
    return r.fulfill({ json: { ...answer, token: 't', confirm: 'Approve' } })
  })
  await page.route('**/api/assistant/confirm', (r) =>
    r.fulfill({
      json: {
        ...answer,
        turn: 'turn2',
        title: 'Changed range',
        refresh: 'project',
        project,
        clip: 'c2',
        undo: 'restore',
      },
    }),
  )
  await page.goto('/')
  await page.locator('.pj-item').filter({ hasText: 'Music rehearsal' }).click()
  const clip = page.locator('#pjtl [data-cid=c2]')
  await expect(clip.locator('canvas')).toHaveAttribute('data-from', '2')
  const { x, y, width } = (await clip.boundingBox())!
  await page.keyboard.down('Shift')
  await page.mouse.move(x + width * 0.75, y + 30)
  await page.mouse.down()
  await page.mouse.move(x + width * 0.25, y + 30, { steps: 5 })
  await page.mouse.up()
  await page.keyboard.up('Shift')
  await expect(clip.locator('.wave-span')).toBeVisible()
  const chips = page.locator('.assistant-compact .assistant-suggestions button')
  await expect(page.locator('.assistant-compact .assistant-span')).toContainText('Use whole clip')
  await expect(chips).toHaveText(['Mute'])
  await expect(chips).toHaveAttribute('title', 'Mute the selection.')
  await clip.click({ button: 'right' })
  const menu = page.locator('#pjctx')
  await expect(menu.locator('[data-do=assistant]')).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('ArrowRight')
  await expect(menu.locator('[data-do=back]')).toBeFocused()
  await page.keyboard.press('ArrowLeft')
  await expect(menu.locator('[data-do=tools]')).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(menu).toBeHidden()
  await expect(clip.locator('.wave-span')).toBeVisible()
  await expect(chips).toHaveText(['Mute'])
  await clickEdit(page, clip)
  const form = page.locator(prompt)
  const bounds = form.getByRole('spinbutton')
  expect(Number(await bounds.first().inputValue())).toBeCloseTo(1, 1)
  expect(Number(await bounds.last().inputValue())).toBeCloseTo(3, 1)
  await bounds.first().fill('3.9')
  await form.locator('textarea').fill('Lower the level.')
  await expect(form.locator('button:not([type])')).toBeDisabled()
  await bounds.first().fill('0.625')
  await bounds.last().fill('0.63')
  await expect(form.getByRole('alert')).toContainText('10 ms')
  await expect(form.locator('button:not([type])')).toBeDisabled()
  await bounds.last().fill('3.125')
  await send(page, 'Lower the level.')
  const desk = page.locator(panel)
  await expect(desk).toContainText('0.625–3.125 s')
  await expect.poll(() => requests.length).toBe(1)
  expect(requests[0].context).toMatchObject({
    clip: 'c2',
    project,
    rangeStart: 0.625,
    rangeEnd: 3.125,
    direct: true,
  })
  await desk.getByRole('button', { name: 'Approve' }).click()
  await expect(desk.getByRole('button', { name: 'Undo' })).toBeVisible()
  await send(page, 'A little quieter.', panel)
  await expect.poll(() => requests.length).toBe(2)
  expect(requests[1].previous).toBe('turn2')
  expect(requests[1].context).toMatchObject({ clip: 'c2', rangeStart: 0.625, rangeEnd: 3.125 })
  expect(requests[1].context.direct).toBe(true)
  await desk.getByRole('button', { name: 'Use whole clip' }).click()
  await expect(clip.locator('.wave-span')).toHaveCount(0)
  await expect(desk.getByRole('button', { name: 'Approve' })).toHaveCount(0)
  await send(page, 'Check this one.', panel)
  await expect.poll(() => requests.length).toBe(3)
  expect(requests[2].previous).toBeUndefined()
  expect(requests[2].context.rangeStart).toBeUndefined()
  expect(requests[2].context.direct).toBeUndefined()
  expect(requests[2].context.rangeEnd).toBeUndefined()
})
test('script and timeline line menus address a one-based chapter line after selecting a layer', async ({
  page,
  request,
}) => {
  const { id } = await (
    await request.post('/api/books', {
      multipart: {
        file: {
          name: 'Assistant-menu.md',
          mimeType: 'text/markdown',
          buffer: Buffer.from('# A sudden visitor\n\nA bell rings.'),
        },
      },
    })
  ).json()
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  try {
    const lines = ['A bell rings.', 'Let me get that.', 'Do you know who it is?'].map((text, i) => ({
      text,
      voice: 'NARRATOR',
      res: { path: 'chapter-' + i + '.wav', dur: 3 + i },
    }))
    await expect(await request.put(url + '/lines', { data: { lines } })).toBeOK()
    const extra = await (
      await request.post(url + '/extras', { data: { music: 'Score', sounds: 'Room' } })
    ).json()
    const track = extra.tracks.find((t: { kind: string }) => t.kind === 'effects').id
    const file = await request.get('/audio?path=audition.wav')
    const { clip } = await (
      await request.post('/api/projects/' + extra.id + '/import', {
        multipart: {
          track,
          start_s: '0',
          file: { name: 'Doorway.wav', mimeType: 'audio/wav', buffer: await file.body() },
        },
      })
    ).json()
    const sent: Query[] = []
    await page.route('**/api/assistant', (r) => {
      sent.push(r.request().postDataJSON())
      return r.fulfill({ json: { ...answer, title: 'Answer ' + sent.length } })
    })
    await page.addInitScript(() => localStorage.setItem('studio.strip', '1'))
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    const layer = page.locator('#abbody [data-cid="' + clip.id + '"]')
    await layer.click()
    await clickEdit(page, page.locator('#ln1 .txt'))
    await expect(page.locator(prompt)).toContainText('Line 2')
    await send(page, 'Read the second line slower.')
    await expect(page.locator(panel)).toContainText('Answer 1')
    expect(sent[0].context).toMatchObject({ book: id, chapter: 1, line: 2, direct: true })
    expect(sent[0].context.project).toBeUndefined()
    await send(page, 'Make line 3 10% slower.', panel)
    await expect(page.locator(panel)).toContainText('Answer 2')
    expect(sent[1].context).toMatchObject({ book: id, chapter: 1, line: 2, direct: true })
    expect(sent[1].previous).toBe('turn1')
    await page.locator(panel + ' textarea').press('Escape')
    await layer.click()
    await page.locator('#abbody [data-line="2"]').click({ button: 'right' })
    const menu = page.locator('#pjctx')
    await expect(menu.locator('.mhint')).toHaveCount(0)
    await expect(menu).toContainText('Line 3')
    await menu.getByRole('menuitem', { name: 'Add Audio' }).click()
    await expect(menu.locator('[data-do=file]').first()).toBeVisible()
    await menu.getByRole('menuitem', { name: 'Back to line' }).click()
    await menu.locator('[data-do=assistant]').click()
    await send(page, 'Try a different tone.')
    await expect(page.locator(panel)).toContainText('Answer 3')
    expect(sent[2].context).toMatchObject({ book: id, chapter: 1, line: 3, direct: true })
    expect(sent[2].context.clip).toBeUndefined()
    expect(sent[2].previous).toBeUndefined()
    await page.locator(panel + ' textarea').press('Escape')
    await clickEdit(page, layer)
    await send(page, 'Fade out.')
    await expect(page.locator(panel)).toContainText('Answer 4')
    expect(sent[3].context).toMatchObject({ project: extra.id, clip: clip.id, direct: true })
    expect(sent[3].context.book).toBeUndefined()
    await page.evaluate(() => window.dispatchEvent(new Event('studio:enhance')))
    await expect(page.locator(panel)).toContainText('Answer 5')
    expect(sent[4]).toMatchObject({ intent: 'score' })
    expect(sent[4].context).toMatchObject({ book: id, chapter: 1, enhance: 'auto' })
    expect(sent[4].context.direct).toBeUndefined()
    expect(sent[4].previous).toBeUndefined()
    await send(page, 'Use music sparingly.', panel)
    await expect(page.locator(panel)).toContainText('Answer 6')
    expect(sent[5]).toMatchObject({
      message: 'Use music sparingly.',
      previous: 'turn1',
      context: { book: id, chapter: 1 },
    })
    expect(sent[4].context.project).toBeUndefined()
    expect(sent[4].context.clip).toBeUndefined()
  } finally {
    await request.delete(base)
  }
})
test('Finder waits for startup, then respects an open dialog, project draft, and unsaved chapter', async ({
  page,
  request,
}) => {
  const project = await projects(request)
  const music = project('Music rehearsal'),
    other = project('Transcript practice')
  let release!: () => void
  const gate = new Promise<void>((ready) => (release = ready))
  await page.route(
    '**/api/info',
    async (route) => {
      await gate
      await route.continue()
    },
    { times: 1 },
  )
  await page.goto('/')
  await finder(page, music)
  await expect(page.locator('#projview')).toBeHidden()
  release()
  await expect(page.locator('#pjname')).toHaveValue('Music rehearsal')
  await page.evaluate(() => document.querySelector<HTMLDialogElement>('#keys')!.showModal())
  await finder(page, other)
  await expect(page.locator('#toast')).toContainText('Close the current dialog')
  await expect(page.locator('#keys')).toBeVisible()
  await page.keyboard.press('Escape')
  await page.locator('#pjtl [data-cid=c2]').click()
  const draft = page.getByRole('textbox', { name: 'Ask about this clip' })
  await draft.fill('Inspect this piano.')
  await finder(page, other)
  await expect(page.locator('#toast')).toContainText('Finish saving')
  await expect(draft).toHaveValue('Inspect this piano.')
  await expect(page.locator('#pjname')).toHaveValue('Music rehearsal')
  await draft.clear()
  await finder(page, other)
  await expect(page.locator('#pjname')).toHaveValue('Transcript practice')
  const chapters = '/api/books/000000000000/chapters'
  const { added } = await (await request.post(chapters)).json()
  const url = chapters + '/' + added
  let rejectWrite!: () => void
  const pendingWrite = new Promise<void>((resolve) => (rejectWrite = resolve))
  try {
    await page.route('**' + url + '/lines', async (route) => {
      if (route.request().method() !== 'PUT') return route.continue()
      await pendingWrite
      await route.fulfill({ status: 409, json: { detail: 'Save failed' } })
    })
    await page.reload()
    const row = page.locator('.ownrow[data-n="' + added + '"]')
    await row.click()
    await expect(row).toHaveAttribute('aria-current', 'page')
    const saving = page.waitForRequest((r) => r.method() === 'PUT' && r.url().endsWith(url + '/lines'))
    await page.locator('#src').fill('I am still editing this.')
    await page.locator('#src').blur()
    // Finder must leave the draft in place both during autosave and after a failure.
    // Hold the response so the two status messages cannot overwrite each other.
    await saving
    await finder(page, music)
    await expect(page.locator('#toast')).toContainText('Finish saving')
    await expect(page.locator('#projview')).toBeHidden()
    rejectWrite()
    await expect(page.locator('#toast')).toContainText('Could not save the chapter: Save failed')
    await finder(page, music)
    await expect(page.locator('#toast')).toContainText('Finish saving')
    await expect(page.locator('#projview')).toBeHidden()
    await expect(page.locator('#src')).toHaveValue('I am still editing this.')
  } finally {
    rejectWrite()
    await request.delete(url)
  }
})
// Both disposable projects have a c1. Give each clip its own speech text and
// control the autosave responses without invoking a speech worker.
async function speechClips(page: Page, request: APIRequestContext, save: (n: number) => Promise<boolean>) {
  const project = await projects(request)
  const music = project('Music rehearsal')
  const other = project('Transcript practice')
  const texts = new Map([
    [music, 'Original line'],
    [other, 'Different project'],
  ])
  const writes: string[] = []
  const runs: string[] = []
  for (const id of texts.keys()) {
    const path = '/api/projects/' + id
    await page.route(
      (url) => url.pathname === path,
      async (route) => {
        const json = await (await route.fetch()).json()
        json.clips.c1.kind = 'speech'
        json.clips.c1.payload = { text: texts.get(id) }
        await route.fulfill({ json })
      },
    )
    await page.route('**' + path + '/clips/c1', async (route) => {
      const text = route.request().postDataJSON().payload.text
      writes.push(text)
      if (!(await save(writes.length)))
        return route.fulfill({ status: 409, json: { detail: 'Storage unavailable' } })
      texts.set(id, text)
      await route.fulfill({ json: { payload: { text } } })
    })
    await page.route('**' + path + '/run', async (route) => {
      runs.push(id)
      await route.fulfill({ json: {} })
    })
  }
  await page.goto('/')
  const select = async (id: string) => {
    await page.locator('#projlist [data-pid="' + id + '"]').click()
    await page.locator('#pjtl [data-cid=c1]').click()
  }
  await select(music)
  const field = page.locator('#pjc-text')
  await expect(field).toHaveValue('Original line')
  return { field, music, other, select, writes, runs, texts }
}

test('failed speech autosave survives project switches and blocks Finder and assistant approval until retry', async ({
  page,
  request,
}) => {
  const { field, music, other, select, writes, texts } = await speechClips(
    page,
    request,
    async (n) => n > 1,
  )
  const queries: Query[] = []
  await page.route('**/api/assistant', (route) => {
    queries.push(route.request().postDataJSON())
    return route.fulfill({ json: { ...answer, token: 'preview', confirm: 'Approve' } })
  })
  const approve = page.getByRole('button', { name: 'Approve' })
  await page.keyboard.press('Control+j')
  await send(page, 'Lower this clip by 3 dB.', panel)
  await expect(approve).toBeVisible()
  await page.keyboard.press('Escape')
  await field.fill('这句还没有保存。')
  const retry = page.getByRole('button', { name: 'Try Again', exact: true })
  await expect(retry).toBeVisible()
  await expect(field).toBeFocused()
  await expect(page.locator('#pjc-gen')).toBeDisabled()
  await finder(page, other)
  await expect(page.locator('#toast')).toContainText('unsaved text')
  await expect(field).toHaveValue('这句还没有保存。')
  await page.keyboard.press('Control+j')
  await expect(approve).toHaveCount(0)
  await send(page, 'Review this clip.', panel)
  await expect(page.locator(panel + ' .assistant-turn h3')).toHaveCount(2)
  expect(queries[1].context.dirty).toBe(true)
  expect(queries[1].previous).toBeUndefined()
  await expect(approve).toHaveCount(0)
  await page.keyboard.press('Escape')
  await select(other)
  await expect(field).toHaveValue('Different project')
  await expect(retry).toBeHidden()
  await select(music)
  await expect(field).toHaveValue('这句还没有保存。')
  await page.locator('#pjtl [data-cid=c1]').press('Delete')
  await expect(field).toHaveValue('这句还没有保存。')
  await retry.press('Enter')
  await expect.poll(() => texts.get(music)).toBe('这句还没有保存。')
  await expect(page.locator('#pjc-gen')).toBeEnabled()
  await finder(page, other)
  await expect(page.locator('#pjname')).toHaveValue('Transcript practice')
  expect(texts.get(other)).toBe('Different project')
  // Drain any project refresh started by Finder before Playwright disposes the response.
  await page.unrouteAll({ behavior: 'wait' })
  expect(writes).toEqual(['这句还没有保存。', '这句还没有保存。'])
})

test('generation waits for the latest speech text and a failed edit can be discarded', async ({
  page,
  request,
}) => {
  let release!: () => void
  const gate = new Promise<void>((ready) => (release = ready))
  const { field, other, writes, runs } = await speechClips(page, request, async (n) => {
    if (n === 1) await gate
    return n === 1
  })
  await field.fill('Saved while typing')
  await page.locator('#pjc-gen').click()
  await expect.poll(() => writes.length).toBe(1)
  await field.fill('Keep my newer edit')
  await finder(page, other)
  await expect(page.locator('#toast')).toContainText('Finish saving')
  release()
  const discard = page.locator('#pjc-unsaved').getByRole('button', { name: 'Discard' })
  await expect(discard).toBeVisible()
  await expect(field).toHaveValue('Keep my newer edit')
  await discard.press('Enter')
  await expect(field).toHaveValue('Saved while typing')
  await expect(field).toBeFocused()
  await expect(discard).toBeHidden()
  await finder(page, other)
  await expect(page.locator('#pjname')).toHaveValue('Transcript practice')
  expect(writes).toEqual(['Saved while typing', 'Keep my newer edit'])
  // Drain any project refresh started by Finder before Playwright disposes the response.
  await page.unrouteAll({ behavior: 'wait' })
  expect(runs).toEqual([])
})

test('a rejected cancellation or failed poll releases the assistant for the next request', async ({
  page,
}) => {
  const queries: Query[] = []
  await page.route('**/api/assistant', (r) => {
    queries.push(r.request().postDataJSON())
    return r.fulfill({
      json:
        queries.length < 3
          ? { ...answer, job: 'job-' + queries.length, cancelable: queries.length === 1 }
          : { ...answer, title: 'Next request accepted' },
    })
  })
  await page.route('**/api/assistant/jobs/job-1/cancel', (r) =>
    r.fulfill({ status: 409, json: { detail: 'Already stopped' } }),
  )
  await page.route('**/api/assistant/jobs/job-2', (r) =>
    r.fulfill({ status: 409, json: { detail: 'No preview available' } }),
  )
  await page.goto('/')
  // Wait for the initial chapter to load before sending a request in its context.
  await expect(page.locator('#cast .vopen').first()).toBeAttached()
  await page.locator('.assistant-trigger:visible').click()
  await expect(page.locator(panel + ' textarea')).toBeFocused()
  await send(page, 'Check the first take.', panel)
  const box = page.locator(panel)
  await box.getByRole('button', { name: 'Cancel job' }).click()
  await expect(box).toContainText('Already stopped')
  await send(page, 'Try again.', panel)
  await expect(box).toContainText('No preview available')
  await send(page, 'What is installed?', panel)
  await expect(box).toContainText('Next request accepted')
  expect(queries.map((q) => q.previous)).toEqual([undefined, undefined, undefined])
})

test('the clip menu keeps manual tasks available without showing unrelated setup prompts', async ({
  page,
}) => {
  await page.goto('/')
  await page.locator('.pj-item').filter({ hasText: 'Music rehearsal' }).click()
  const piano = page.locator('#pjtl [data-cid=c2]')
  const menu = page.locator('#pjctx')
  for (const zh of [false, true]) {
    if (zh) await page.locator('#langsw button[lang=zh-CN]').click()
    await expect(piano).toHaveAttribute('title', zh ? /右键点击以智能编辑/ : /Right-click to edit with AI/)
    await piano.click({ button: 'right' })
    await expect(menu.locator('.clip-name')).toHaveText('Piano')
    await expect(menu.locator('.mhint, [data-intent]')).toHaveCount(0)
    const tools = menu.getByRole('menuitem', { name: zh ? '更多片段工具' : 'More clip tools' })
    await tools.click()
    await expect(menu.locator('[data-intent]').first()).toBeVisible()
    await menu.getByRole('menuitem', { name: zh ? '返回片段菜单' : 'Back to clip' }).click()
    const action = menu.getByRole('menuitem', { name: zh ? '智能编辑…' : 'Edit with AI…' })
    await action.hover()
    await expect(action).toHaveAttribute('title', zh ? /预览/ : /preview/)
    await action.click()
    await expect(page.locator(prompt)).toContainText('Piano')
    await page.keyboard.press('Escape')
    await expect(page.locator(prompt)).toBeHidden()
  }
})

test('only replies to the clicked selection inherit its direct scope', async ({ page }) => {
  const requests: Query[] = []
  await page.route('**/api/assistant', (r) => {
    requests.push(r.request().postDataJSON())
    const turn = 'turn' + requests.length
    return r.fulfill({ json: { ...answer, turn, title: turn } })
  })
  await page.goto('/')
  await page.locator('.pj-item').filter({ hasText: 'Music rehearsal' }).click()
  const ask = async (message: string, box = panel) => {
    const next = requests.length + 1
    await send(page, message, box)
    await expect(page.locator(panel + ' h3').last()).toHaveText('turn' + next)
    return requests[next - 1]
  }
  const rain = page.locator('#pjtl [data-cid=c3]')
  await clickEdit(page, rain)
  await ask('Lower this clip by 3 dB.', prompt)
  const outOfScope = await ask('Lower c2 instead.')
  expect(outOfScope.previous).toBe('turn1')
  expect(outOfScope.context).toMatchObject({ clip: 'c3', direct: true })
  await page.locator(panel).getByRole('button', { name: 'New chat' }).click()
  const fresh = await ask('Review the full mix.')
  expect(fresh.context.direct).toBeUndefined()
  expect(fresh.previous).toBeUndefined()
  await page.locator(panel + ' textarea').press('Escape')
  await clickEdit(page, rain)
  const again = await ask('Fade this clip out.', prompt)
  expect(again.previous).toBeUndefined()
  expect(again.context.direct).toBe(true)
  await page.locator('#pjtl [data-cid=c2]').click()
  const next = await ask('Pan left.')
  expect(next.previous).toBeUndefined()
  expect(next.context.direct).toBeUndefined()
})
