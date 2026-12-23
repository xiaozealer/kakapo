import { expect, test } from '@playwright/test'

test('save chats across reload, rename, search, resume, delete and pause history', async ({ page }) => {
  const panel = page.locator('#assistant-panel')
  const button = (name: string) => panel.getByRole('button', { name, exact: true })
  const ask = async (text: string) => {
    const answer = page.waitForResponse(
      (r) => r.url().endsWith('/api/assistant') && r.request().method() === 'POST',
    )
    await panel.locator('textarea').fill(text)
    await panel.locator('textarea').press('Enter')
    const r = await answer
    expect(r.status()).toBe(200)
    return r.json()
  }
  const start = async () => {
    await page.goto('/')
    await expect(page.locator('#cast .vopen').first()).toBeAttached()
    await page.locator('.assistant-trigger:visible').click()
  }
  await start()
  const first = await ask('How do I make a gentle mix? 轻柔')
  expect(first.session).toBeTruthy()
  await start()
  await expect(panel.locator('.assistant-user').filter({ hasText: 'gentle mix' })).toBeVisible()
  await expect(panel.locator('.archive-boundary')).toBeVisible()
  const next = await ask('More ideas for an acoustic version?')
  expect(next.session).toBe(first.session)
  await button('New chat').click()
  const another = await ask('Can you help me mix a podcast?')
  expect(another.session).not.toBe(first.session)
  await button('Chat history').click()
  await panel.getByRole('searchbox').fill('轻柔')
  await expect(panel.locator('.chat-item')).toHaveCount(1)
  await button('Rename chat').click()
  await panel.locator('#history-title').fill('Studio sketches')
  await button('Save').click()
  await expect(panel.locator('.chat-item')).toContainText('Studio sketches')
  await panel.locator('.chat-item').click()
  await expect(panel.getByText(/acoustic version/)).toBeVisible()
  await expect(panel.getByText(/mix a podcast/)).toHaveCount(0)
  await button('Chat history').click()
  await panel.getByRole('searchbox').fill('sketches')
  await expect(panel.locator('.chat-item')).toHaveCount(1)
  await button('Delete chat').click()
  await button('Delete').click()
  await expect(panel.getByText('No matching chats')).toBeVisible()
  await panel.getByLabel('Chat retention').selectOption('off')
  await button('Confirm change').click()
  await expect(panel.getByText(/New messages are not saved/)).toBeVisible()
  await button('Back to chat').click()
  expect((await ask('An unsaved message')).session).toBeUndefined()
  await button('Chat history').click()
  await panel.getByLabel('Chat retention').selectOption('forever')
  await button('Confirm change').click()
  await expect(panel.getByText(/Saved in this local workspace/)).toBeVisible()
  await page.request.post('/api/assistant/sessions/delete', { data: { id: another.session } })
})

test('switch tasks with the drawer open, restore the chosen chat, and keep drafts local', async ({
  page,
}) => {
  const panel = page.locator('#assistant-panel')
  const input = panel.locator('textarea')
  const button = (name: string) => panel.getByRole('button', { name, exact: true })
  const project = (title: string) => page.locator('#projlist .pj-item').filter({ hasText: title }).click()
  const ask = async (message: string) => {
    const response = page.waitForResponse((r) => r.url().endsWith('/api/assistant'))
    await input.fill(message)
    await input.press('Enter')
    const result = await response
    expect(result.ok()).toBeTruthy()
    await expect(button('New chat')).toBeEnabled()
    return (await result.json()).session
  }
  await page.goto('/')
  await project('Music rehearsal')
  await page.locator('.assistant-trigger:visible').click()
  await button('New chat').click()
  const a = await ask('Acoustic arrangement')
  await input.fill('private arrangement notes')
  await button('New chat').click()
  await expect(input).toHaveValue('')
  const b = await ask('鼓点节奏')
  await button('New chat').click()
  await input.fill('notes for an unsent task')
  await button('Switch chat').click()
  const row = panel.locator('.row').filter({ hasText: 'Acoustic arrangement' })
  await row.getByLabel('Pin chat').click()
  await expect(row.getByLabel('Unpin chat')).toBeVisible()
  await row.locator('.chat-item').click()
  await expect(input).toHaveValue('private arrangement notes')
  await project('Transcript practice')
  await expect(panel).not.toContainText('Acoustic arrangement')
  await expect(input).toHaveValue('')
  await button('New chat').click()
  const c = await ask('Podcast edits')
  await button('Switch chat').click()
  await expect(row).toHaveCount(0)
  await button('All chats').click()
  await row.locator('.chat-item').click()
  await expect(page.locator('#pjname')).toHaveValue('Music rehearsal')
  await expect(input).toHaveValue('private arrangement notes')
  await expect(panel.locator('.assistant-user')).toHaveText('Acoustic arrangement')
  await expect(panel).not.toContainText('Podcast edits')
  await button('Switch chat').click()
  await button('Resume unsent draft').click()
  await expect(input).toHaveValue('notes for an unsent task')
  await expect(panel.locator('.assistant-user')).toHaveCount(0)
  await button('Switch chat').click()
  await row.locator('.chat-item').click()
  await expect(input).toHaveValue('private arrangement notes')
  await page.reload()
  await project('Music rehearsal')
  await page.locator('.assistant-trigger:visible').click()
  await expect(panel.locator('.assistant-user')).toHaveText('Acoustic arrangement')
  await expect(input).toHaveValue('')
  await button('Switch chat').click()
  await row.getByLabel('Archive chat').click()
  await expect(row).toHaveCount(0)
  await button('Archived').click()
  await row.getByLabel('Unarchive chat').click()
  await expect(row).toHaveCount(0)
  for (const id of [a, b, c]) await page.request.post('/api/assistant/sessions/delete', { data: { id } })
})

test('a late action stays in its own project and cannot offer approval in the next one', async ({
  page,
}) => {
  const panel = page.locator('#assistant-panel')
  const project = (name: string) => page.locator('#projlist .pj-item').filter({ hasText: name }).click()
  let release!: () => void
  const waiting = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route('**/api/assistant', async (route) => {
    await waiting
    await route.fulfill({
      json: { title: 'Late preview', confirm: 'Add new layer', token: 'old', turn: 'previous' },
    })
  })
  await page.goto('/')
  await project('Music rehearsal')
  await page.locator('.assistant-trigger:visible').click()
  const input = panel.locator('textarea')
  await input.fill('Separate arrangement')
  await input.press('Enter')
  await expect(panel.getByText('Planning', { exact: true })).toBeVisible()
  await project('Transcript practice')
  await expect(panel).toContainText('Finishing in the previous workspace')
  release()
  await expect(panel.getByRole('button', { name: 'New chat' })).toBeEnabled()
  await expect(panel).not.toContainText('Separate arrangement')
  await expect(panel).not.toContainText('Add new layer')
  await expect(input).toHaveValue('')
})

test('All chats follows the original editor and continues only the clicked thread', async ({
  page,
  request,
}) => {
  test.setTimeout(60000)
  const panel = page.locator('#assistant-panel')
  const button = (name: string) => panel.getByRole('button', { name, exact: true })
  const base = '/api/assistant'
  const chapters = '/api/books/000000000000/chapters'
  const own = (await (await request.post(chapters)).json()).added
  const book = (
    await (
      await request.post('/api/books', {
        multipart: {
          file: {
            name: 'Ferry.md',
            mimeType: 'text/markdown',
            buffer: Buffer.from('# Crossing\n\nThe ship sailed.\n'),
          },
        },
      })
    ).json()
  ).id
  const projects = await (await request.get('/api/projects')).json()
  const project = projects.find((p: { name: string }) => p.name === 'Transcript practice').id
  const ids: string[] = []
  async function start(context: object, message: string) {
    const res = await request.post(base, { data: { session: 'new', message, context } })
    expect(res.ok(), await res.text()).toBeTruthy()
    const { session } = await res.json()
    ids.push(session)
    return session
  }
  const pick = async (name: string) => {
    await button('Switch chat').click()
    await button('All chats').click()
    await panel.locator('.chat-item').filter({ hasText: name }).click()
    await expect(panel.locator('textarea')).toBeVisible()
    await expect(panel.locator('.assistant-user').first()).toHaveText(name)
  }
  try {
    const lines = [{ text: 'Listen for the ferry.', voice: 'NARRATOR' }]
    await expect(
      await request.put(chapters + '/' + own + '/lines', { data: { lines, text: 'Draft text' } }),
    ).toBeOK()
    const url = '/api/books/' + book + '/chapters/1'
    await expect(await request.put(url + '/lines', { data: { lines } })).toBeOK()
    const extras = await (
      await request.post(url + '/extras', { data: { music: 'Music', sounds: 'Sounds' } })
    ).json()
    const cases: [string, Record<string, unknown>][] = [
      ['Podcast review notes', { workspace: 'review', project }],
      ['Imported narration', { workspace: 'script', book, chapter: 1 }],
      ['Library exports', { workspace: 'exports' }],
      ['Voice notes', { workspace: 'voices', voice: '阿明' }],
      ['Chapter review notes', { workspace: 'review', book, chapter: 1 }],
      ['Project timeline notes', { workspace: 'timeline', project }],
      ['My own chapter notes', { workspace: 'script', book: '000000000000', chapter: own }],
      ['Studio notes', { workspace: 'studio' }],
      ['Chapter backing layers', { workspace: 'timeline', project: extras.id }],
      ['Sample notes', { workspace: 'script' }],
    ]
    for (const [name, context] of cases) await start(context, name)
    await start(cases[1][1], 'More recent chapter thread')
    await page.goto('/')
    await page.locator('.assistant-trigger:visible').click()
    for (const [index, [name, context]] of cases.entries()) {
      await test.step(name, async () => {
        await pick(name)
        const answer = page.waitForResponse((r) => r.url().endsWith(base))
        await panel.locator('textarea').fill('Can we continue?')
        await panel.locator('textarea').press('Enter')
        const result = await answer
        expect(result.ok(), await result.text()).toBeTruthy()
        const sent = result.request().postDataJSON()
        expect(sent).toMatchObject({ session: ids[index], context })
        expect(sent.previous).toBeUndefined()
        expect(sent.historyFrom).toBeUndefined()
        expect((await result.json()).session).toBe(ids[index])
        await expect(button('Switch chat')).toBeEnabled()
      })
    }
    await pick('Imported narration')
    await expect(panel.locator('.assistant-user')).toHaveCount(2)
    await button('Switch chat').click()
    await panel.locator('.row').filter({ hasText: 'Imported narration' }).getByLabel('Archive chat').click()
    await expect(panel.locator('.chat-item').filter({ hasText: 'Imported narration' })).toHaveCount(0)
    await button('Back to chat').click()
    await pick('Podcast review notes')
    await button('Switch chat').click()
    await button('Archived').click()
    await panel.locator('.chat-item').filter({ hasText: 'Imported narration' }).click()
    await expect(panel.locator('textarea')).toHaveCount(0)
    await button('Unarchive and continue').click()
    await expect(panel.locator('.assistant-user').first()).toHaveText('Imported narration')
    await expect(panel.locator('textarea')).toBeFocused()
  } finally {
    for (const id of ids) await request.post(base + '/sessions/delete', { data: { id } })
    await request.delete('/api/books/' + book)
    await request.delete(chapters + '/' + own)
  }
})

test('a missing destination remains readable while a compact draft follows its original chat', async ({
  page,
  request,
}) => {
  const panel = page.locator('#assistant-panel')
  const buttons = (name: string) => panel.getByRole('button', { name, exact: true })
  const projects = await (await request.get('/api/projects')).json()
  const project = projects.find((p: { name: string }) => p.name === 'Transcript practice').id
  const context = { workspace: 'timeline', project }
  const { session } = await (
    await request.post('/api/assistant', {
      data: { session: 'new', message: 'Open this old timeline', context },
    })
  ).json()
  try {
    await page.goto('/')
    await page.locator('.pj-item').filter({ hasText: 'Music rehearsal' }).click()
    await page.locator('#pjtl [data-cid=c2]').click()
    const draft = page.getByRole('textbox', { name: 'Ask about this clip' })
    await draft.fill('Keep this unfinished task')
    await page.locator('.assistant-trigger:visible').click()
    await expect(panel.locator('textarea')).toHaveValue('Keep this unfinished task')
    await page.route(
      '**/api/projects/' + project + '?all=1',
      (r) => r.fulfill({ status: 404, json: { detail: 'Not found' } }),
      { times: 1 },
    )
    await buttons('Switch chat').click()
    await buttons('All chats').click()
    await panel.locator('.chat-item').filter({ hasText: 'Open this old timeline' }).click()
    await expect(panel).toContainText('Could not reopen')
    await expect(panel.locator('.assistant-user')).toHaveText('Open this old timeline')
    await expect(page.locator('#pjname')).toHaveValue('Music rehearsal')
    await buttons('Retry opening').click()
    await expect(page.locator('#pjname')).toHaveValue('Transcript practice')
    await expect(panel.locator('textarea')).toBeFocused()
    await expect(panel.locator('.assistant-user')).toHaveText('Open this old timeline')
  } finally {
    await request.post('/api/assistant/sessions/delete', { data: { id: session } })
  }
})

test('a slow history request yields to a newer manual navigation', async ({ page, request }) => {
  const panel = page.locator('#assistant-panel')
  const projects = await (await request.get('/api/projects')).json()
  const project = projects.find((p: { name: string }) => p.name === 'Music rehearsal').id
  const { session } = await (
    await request.post('/api/assistant', {
      data: {
        session: 'new',
        message: 'Delayed project chat',
        context: { workspace: 'timeline', project },
      },
    })
  ).json()
  let release!: () => void
  const gate = new Promise<void>((r) => {
    release = r
  })
  try {
    await page.goto('/')
    await page.locator('.assistant-trigger:visible').click()
    await panel.getByRole('button', { name: 'Switch chat' }).click()
    await panel.getByRole('button', { name: 'All chats' }).click()
    const path = '**/api/projects/' + project + '?all=1'
    await page.route(
      path,
      async (r) => {
        await gate
        await r.continue()
      },
      { times: 1 },
    )
    const pending = page.waitForRequest(path)
    await panel.locator('.chat-item').filter({ hasText: 'Delayed project chat' }).click()
    await pending
    await page.locator('#tab-exports').click()
    await expect(page.locator('#exportsview')).toBeVisible()
    release()
    await expect(panel.getByRole('button', { name: 'New chat' })).toBeEnabled()
    await expect(page.locator('#exportsview')).toBeVisible()
    await expect(panel.locator('textarea')).toBeVisible()
    await expect(panel).not.toContainText('Delayed project chat')
  } finally {
    release()
    await request.post('/api/assistant/sessions/delete', { data: { id: session } })
  }
})
