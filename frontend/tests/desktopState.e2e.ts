import { expect, test, type Page } from '@playwright/test'

const base = '/api/books/000000000000/chapters'

interface State {
  version: number
  revision: number
  preferences: Record<string, string>
  drafts: Record<string, { text: string }>
}

// Exercise Studio's preload contract in an isolated renderer. No Electron or
// private routes are available to the ordinary browser test server.
async function desktop(page: Page, preferences: State['preferences']) {
  let state: State = { version: 1, revision: 0, preferences, drafts: {} }
  await page.addInitScript(() => {
    localStorage.clear()
    Object.assign(window, {
      kakapoDesktop: {
        onBeforeClose(save: () => Promise<boolean>) {
          Object.assign(window, { requestClose: save })
        },
      },
    })
  })
  await page.route('**/api/desktop/state', async (route) => {
    if (route.request().method() === 'GET') return route.fulfill({ json: state })
    const next = route.request().postDataJSON()
    expect(next.revision).toBe(state.revision)
    state = { ...next, revision: next.revision + 1 }
    await route.fulfill({ json: { revision: state.revision } })
  })
  await page.goto('/')
  await expect(page.locator('.ownrow').first()).toBeVisible()
  return () => state
}

test('closing before debounce waits for chapter save and restores preferences on a fresh origin', async ({
  page,
  request,
}) => {
  const { added } = await (await request.post(base)).json()
  const url = base + '/' + added
  try {
    const state = await desktop(page, { ownch: String(added), lang: 'zh' })
    await expect(page.locator('html')).toHaveAttribute('lang', 'zh-CN')
    await page.locator('.ownrow[data-n="' + added + '"]').click()
    await expect(page.locator('#src')).toBeVisible()
    const result = await page.evaluate(`(() => {
      setLang("en")
      $("src").value = "Chapter 一"
      $("src").dispatchEvent(new Event("input"))
      return window.requestClose()
    })()`)
    expect(result).toBe(true)
    expect(state().drafts).toEqual({})
    expect(state().preferences.lang).toBe('en')
    expect((await (await request.get(url)).json()).text).toBe('Chapter 一')
    await page.reload()
    await expect(page.locator('#src')).toHaveValue('Chapter 一')
    await expect(page.locator('html')).toHaveAttribute('lang', 'en')
  } finally {
    await request.delete(url)
  }
})

test('an unacknowledged chapter stays open and recoverable until the retry succeeds', async ({
  page,
  request,
}) => {
  const { added } = await (await request.post(base)).json()
  const url = base + '/' + added
  try {
    const state = await desktop(page, { ownch: String(added) })
    await page.locator('.ownrow[data-n="' + added + '"]').click()
    await page.route('**' + url + '/lines', (route) =>
      route.fulfill({ status: 409, json: { detail: 'busy' } }),
    )
    await page.locator('#src').fill('Still here')
    expect(await page.evaluate('window.requestClose()')).toBe(false)
    expect(Object.values(state().drafts)).toEqual([{ text: 'Still here', lines: [] }])
    await expect(page.locator('#draft-sheet')).toBeVisible()
    const download = page.waitForEvent('download')
    await page.locator('#draft-list button').first().click()
    expect((await download).suggestedFilename()).toBe('Kakapo-draft.json')
    await page.unroute('**' + url + '/lines')
    await page.locator('#draft-retry').click()
    await expect(page.locator('#draft-sheet')).toBeHidden()
    expect(await page.evaluate('window.requestClose()')).toBe(true)
    expect(state().drafts).toEqual({})
  } finally {
    await request.delete(url)
  }
})

test('a recovered draft needs confirmation and cannot overwrite the original chapter', async ({
  page,
  request,
}) => {
  const { added } = await (await request.post(base)).json()
  const url = base + '/' + added
  let imported
  try {
    const state = await desktop(page, { ownch: String(added) })
    const row = page.locator('.ownrow[data-n="' + added + '"]')
    await row.click()
    await page.route('**' + url + '/lines', (route) =>
      route.fulfill({ status: 409, json: { detail: 'busy' } }),
    )
    await page.locator('#src').fill('Interrupted draft')
    await expect.poll(() => Object.keys(state().drafts).length).toBe(1)
    await page.reload()
    await expect(row).toBeVisible()
    for (const action of ['alertno', 'alertyes']) {
      await page.locator('#projaddbtn').click()
      await page.locator('#draft-recover').click()
      await page.locator('#draft-list button').last().click()
      await expect(page.locator('#alertmsg')).toContainText('Interrupted draft')
      await page.locator('#' + action).click()
      if (action === 'alertno') expect(Object.keys(state().drafts)).toHaveLength(1)
    }
    await expect(page.locator('#src')).toHaveValue('Interrupted draft')
    await expect.poll(() => Object.keys(state().drafts).length).toBe(0)
    imported = state().preferences.ownch
    expect(imported).not.toBe(String(added))
    expect((await (await request.get(base + '/' + imported)).json()).text).toBe('Interrupted draft')
    expect((await (await request.get(url)).json()).text).toBe('')
  } finally {
    if (imported && imported !== String(added)) await request.delete(base + '/' + imported)
    await request.delete(url)
  }
})

test('the original browser can export a legacy draft without exposing paths or changing it', async ({
  page,
  request,
}) => {
  const original = {
    text: 'From the browser',
    lines: [{ text: 'Opening words', voice: 'Ann', label: 'Speaker', res: { path: 'private.wav' } }],
    sel: 1,
  }
  const calls: string[] = []
  page.on('request', (request) => {
    if (request.url().includes('/api/desktop/')) calls.push(request.url())
  })
  await page.addInitScript((draft) => {
    localStorage.setItem('studio.ownmoved', '1')
    localStorage.setItem('studio.own', JSON.stringify(draft))
  }, original)
  await page.goto('/')
  await expect(page.locator('.ownrow').first()).toBeVisible()
  await page.locator('#projaddbtn').click()
  const download = page.waitForEvent('download')
  await page.locator('#draft-export').click()
  const file = await download
  const stream = await file.createReadStream()
  const chunks = []
  for await (const chunk of stream) chunks.push(chunk)
  const buffer = Buffer.concat(chunks)
  expect(JSON.parse(buffer.toString())).toEqual({
    text: original.text,
    lines: [{ text: 'Opening words', voice: 'Ann', label: 'Speaker' }],
  })
  await page.locator('#projaddbtn').click()
  await page.locator('#draft-import').click()
  await page
    .locator('#draft-file')
    .setInputFiles({ name: 'draft.json', mimeType: 'application/json', buffer })
  await expect(page.locator('#alertmsg')).toContainText(original.text)
  const created = page.waitForResponse(
    (response) => response.url().endsWith(base) && response.request().method() === 'POST',
  )
  await page.locator('#alertyes').click()
  const { added } = await (await created).json()
  const url = base + '/' + added
  try {
    await expect.poll(async () => (await (await request.get(url)).json()).text).toBe(original.text)
    const chapter = await (await request.get(url)).json()
    expect(chapter.lines[0].text).toBe('Opening words')
    expect(chapter.lines[0].res).toBeFalsy()
    expect(await page.evaluate("localStorage.getItem('studio.own')")).toBe(JSON.stringify(original))
    expect(calls).toEqual([])
  } finally {
    await request.delete(url)
  }
})

test('cancelling a busy close keeps the session editable and retries pending clip writes', async ({
  page,
}) => {
  await desktop(page, {})
  page.once('dialog', (dialog) => dialog.dismiss())
  expect(await page.evaluate('BUSY = true; window.requestClose()')).toBe(false)
  const writes: string[] = []
  await page.route('**/api/projects/example/clips/*', async (route) => {
    writes.push(route.request().postDataJSON().payload.text)
    await route.fulfill({ json: {} })
  })
  const result = await page.evaluate(`(async () => {
    BUSY = false
    PJ.id = "example"
    pjText("first", "One")
    pjText("second", "Two")
    return window.requestClose()
  })()`)
  expect(result).toBe(true)
  expect(writes.sort()).toEqual(['One', 'Two'])
})
