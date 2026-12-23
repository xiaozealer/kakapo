import { expect, test } from '@playwright/test'

test('audition and repair one standalone line without replacing the script or collecting feedback', async ({
  page,
  request,
}) => {
  const base = '/api/books/000000000000/chapters'
  const { added: n } = await (await request.post(base)).json()
  const url = base + '/' + n
  const text = 'The ferries still run.'
  const source = '[host] ' + text + '\n[host] Even in November?'
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  const read = async () => (await request.get(url)).json()
  const save = async (take: number) => {
    const previous = (await read()).lines
    const lines = [text, 'Even in November?'].map((script, i) => {
      const voice = 'NARRATOR'
      const which = i ? 2 : take
      const req = { text: script, voice, take: which }
      return {
        ...req,
        id: previous[i]?.id,
        req,
        label: voice,
        res: { path: 'inspector-' + which + '.wav', dur: 3 + which },
      }
    })
    expect((await request.put(url + '/lines', { data: { lines, text: source } })).ok()).toBe(true)
    return (await read()).lines[0]
  }
  try {
    const initial = await save(0)
    const other = (await read()).lines[1]
    await page.addInitScript((n) => localStorage.setItem('studio.ownch', String(n)), n)
    await page.goto('/')
    await page.locator('.ownrow[data-n="' + n + '"]').click()
    const tabs = page.locator('#line-tabs'),
      reviewer = page.locator('#line-review')
    await tabs.getByRole('button', { name: 'Reviewer' }).click()
    await expect(reviewer).toContainText(text)
    await expect(reviewer.locator('.scrubber path')).toHaveAttribute('d', /^M/)
    await expect(reviewer.getByText('Compare takes')).toHaveCount(0)
    await expect(reviewer.getByText('Like take')).toHaveCount(0)
    const primary = reviewer.locator('audio')
    await reviewer.getByRole('button', { name: /Play · Take A/ }).click()
    await expect
      .poll(() => primary.evaluate((el: HTMLAudioElement) => el.currentTime))
      .toBeGreaterThan(0.02)
    await reviewer.getByRole('button', { name: 'Listen in context' }).click()
    await expect(primary).toHaveJSProperty('paused', true)
    await reviewer.getByRole('button', { name: 'Stop', exact: true }).click()
    const inspect = reviewer.getByRole('button', { name: 'Review take' })
    const panel = page.getByRole('dialog', { name: /Review take/ })
    const press = async (name: string) => panel.getByRole('button', { name, exact: true }).click()
    await inspect.click()
    await expect(panel).toContainText('Unavailable checks')
    await expect(panel).toContainText('Speaker match')
    await press('Close')
    await expect(panel).toHaveCount(0)
    // Keep the real persistence and reload paths. Stub the unavailable speech workers.
    const actions: string[] = []
    await page.route('**/listen', async (route) => {
      const req = route.request().postDataJSON()
      actions.push(req.choice)
      const line = (await read()).lines[0]
      expect([req.index, req.key, req.path]).toEqual([0, line.key, line.res.path])
      const review = {
        status: 'pass',
        issues: [],
        checked: ['signal', 'transcript', 'speaker'],
        models: {},
        missing: {},
        heard: text,
      }
      if (req.choice === 'review')
        return route.fulfill({
          json: {
            ...review,
            status: 'retry',
            issues: [{ code: 'saturation', at_s: 1.5 }],
            repair: { action: 'new_take', ticket: 'offer' },
          },
        })
      if (req.choice === 'preview_repair') {
        expect(req.ticket).toBe('offer')
        return route.fulfill({
          json: {
            review,
            url: initial.res.url.replace('inspector-0.wav', 'inspector-1.wav'),
            ticket: 'pick',
          },
        })
      }
      expect(req.choice).toBe('select_repair')
      expect(['pick', 'undo']).toContain(req.ticket)
      const next = await save(req.ticket === 'pick' ? 1 : 0)
      return route.fulfill({
        json: { path: next.res.path, key: next.key, ticket: req.ticket === 'pick' ? 'undo' : null },
      })
    })
    await inspect.click()
    await panel.getByRole('button', { name: /Listen at/ }).click()
    await expect
      .poll(() => panel.locator('audio').evaluate((el: HTMLAudioElement) => el.currentTime))
      .toBeGreaterThan(1)
    await press('Keep take A')
    await expect(panel).toHaveCount(0)
    await expect(reviewer.getByRole('heading')).toHaveText('Kept take A')
    await expect(tabs.locator('.flag')).toHaveCount(0)
    expect(actions).toEqual(['review'])
    expect((await read()).lines[0].res.path).toBe(initial.res.path)

    for (const undo of [true, false]) {
      await inspect.click()
      await press('Preview one correction')
      await panel.getByRole('button', { name: /Play · Take B/ }).click()
      await expect(panel.locator('audio').nth(1)).toHaveJSProperty('paused', false)
      await press('Use this take')
      await expect(panel).toContainText('Changed only this line.')
      if (undo) {
        await press('Undo')
        await expect(panel).toContainText('Original restored.')
      }
      await press('Close')
      await expect(panel).toHaveCount(0)
      const saved = await read()
      expect(saved.text).toBe(source)
      expect(saved.lines[0].res.path).toBe(undo ? 'inspector-0.wav' : 'inspector-1.wav')
      expect(saved.lines[1]).toEqual(other)
      await expect(primary).toHaveAttribute('src', saved.lines[0].res.url)
      await expect(reviewer.getByRole('heading')).toHaveText(
        undo ? 'Possible distortion' : 'No issues found',
      )
    }
    // A delayed review should never open a drawer for a previous selection.
    let release!: () => void
    const gate = new Promise<void>((resolve) => (release = resolve))
    await page.route(
      '**/listen',
      async (route) => {
        await gate
        await route.fallback()
      },
      { times: 1 },
    )
    const response = page.waitForResponse('**/listen')
    const requestSent = page.waitForRequest('**/listen')
    await inspect.click()
    await requestSent
    await page.getByRole('button', { name: 'Next line in inspector' }).click()
    await expect(reviewer).toContainText('Even in November?')
    release()
    await (await response).finished()
    await expect(panel).toHaveCount(0)
    await page.getByRole('button', { name: 'Previous line in inspector' }).click()
    await expect(reviewer.getByRole('heading')).toHaveText('No issues found')
    await tabs.getByRole('button', { name: 'Director' }).click()
    await expect(reviewer).not.toBeVisible()
    await page.locator('#ln1 .txt').fill('Even in December?')
    await expect.poll(async () => (await read()).lines[1].text).toBe('Even in December?')
    expect((await read()).lines[0].res.path).toBe('inspector-1.wav')
    expect(errors).toEqual([])
  } finally {
    await request.delete(url)
  }
})
