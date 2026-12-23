import { expect, test } from '@playwright/test'

test('a narration target and a text variant can be auditioned, kept and reopened without another render', async ({
  page,
  request,
}) => {
  const upload = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'workbench.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Returning\n\nThe boat came back alone.\n'),
      },
    },
  })
  expect(upload.ok()).toBe(true)
  const { id } = await upload.json()
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  const read = async () => (await (await request.get(url)).json()).lines
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  try {
    const lines = ['The boat came back alone.', "We're still here.", 'There is another light.'].map(
      (text, i) => ({
        text,
        voice: i === 1 ? '阿明' : 'NARRATOR',
        label: i === 1 ? 'May' : 'NARRATOR',
        ...(i < 2 ? { res: { path: 'returning-' + i + '.wav', dur: 3 + i } } : {}),
      }),
    )
    expect((await request.put(url + '/lines', { data: { lines } })).ok()).toBe(true)
    const before = await read()
    const result = before.map(
      (line: { id: string; key?: string; res?: { path: string } }, index: number) => ({
        id: line.id,
        key: line.key ?? null,
        path: line.res?.path ?? null,
        index,
        state: index === 2 ? 'missing' : 'checked',
        complete: index !== 2,
        issues: index === 1 ? [{ code: 'contraction', at_s: 0.35 }] : [],
        ...(index === 0 ? { pace: { unit: 'words', rate: 100, units: 5, seconds: 3, at_s: 1.25 } } : {}),
        ...(index === 1
          ? { heard: 'We are still here.', differences: [{ expected: ["We're"], heard: ['We', 'are'] }] }
          : {}),
      }),
    )
    let scans = 0
    const writes: string[] = []
    page.on('request', (r) => {
      if (
        ['POST', 'PUT', 'PATCH', 'DELETE'].includes(r.method()) &&
        /\/(speak|generate|listen|lines)$/.test(r.url())
      )
        writes.push(r.url())
    })
    await page.route('**' + url + '/review', (route) => {
      scans++
      return route.fulfill({
        contentType: 'application/x-ndjson',
        body: [{ state: 'start', total: 3 }, ...result, { state: 'complete' }]
          .map((e) => JSON.stringify(e))
          .join('\n'),
      })
    })
    await page.addInitScript(() => localStorage.setItem('studio.strip', '1'))
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    const controls = page.locator('button[data-inline]')
    const badge = page.locator('#projlist [aria-current="page"] .review-badge')
    await expect(page.locator('#ln1 .script-speaker')).toHaveText('May')
    await expect(page.locator('#ln1 .script-speaker')).toBeVisible()
    await expect(page.locator('#ln2 [data-act=ref]')).toBeVisible()
    await controls.click()
    await expect(page.locator('#ln1 .script-speaker')).toBeHidden()
    await expect(page.locator('#ln1 [data-act=ref]')).toBeVisible()
    await controls.click()

    const tab = (name: string) => page.locator('button[data-workspace="' + name + '"]').click()
    await tab('review')
    const box = page.locator('.inbox')
    await box.locator('[data-scan]').click()
    await expect(box).toContainText("We're → We are")
    await expect(box).toContainText('100 words/min')
    await expect(badge).toHaveCount(0)
    await box.locator('summary').click()
    const minimum = box.getByRole('spinbutton')
    await minimum.fill('125')
    await minimum.press('Tab')
    await expect(box).toContainText('slower than the target')
    await expect(badge).toHaveText('1')
    await box.getByRole('button', { name: 'Audition line 1' }).click()
    const audio = box.locator('audio')
    await expect.poll(() => audio.evaluate((e: HTMLAudioElement) => e.currentTime)).toBeGreaterThan(0.89)
    await box.getByRole('button', { name: 'Keep', exact: true }).click()
    await expect(audio).toHaveJSProperty('paused', true)
    await expect(badge).toHaveCount(0)
    await box.getByRole('button', { name: /Kept/ }).click()
    await box.getByRole('button', { name: 'Reopen' }).click()
    await expect(badge).toHaveText('1')
    await tab('script')
    await expect(page.locator('#ln1 .line-flag.variant')).toBeVisible()
    await expect(page.locator('#ln0 .line-flag')).toHaveText('Slow delivery')
    await page.locator('#ln0 .txt').click()
    await page.locator('#mix-toggle').click()
    const preview = page.locator('.preview-rate')
    await preview.locator('select').selectOption('1.25')
    await expect(preview).toContainText('125 words/min')
    await expect(preview.locator('audio')).toHaveJSProperty('playbackRate', 1.25)
    // Key presses inside native media controls belong to their player.
    expect(
      await preview
        .locator('audio')
        .evaluate((el) =>
          el.dispatchEvent(
            new KeyboardEvent('keydown', { key: ' ', code: 'Space', bubbles: true, cancelable: true }),
          ),
        ),
    ).toBe(true)
    await page.locator('#strip-transport').getByRole('button', { name: 'Next line' }).click()
    await expect(preview.locator('select')).toHaveValue('1')
    await expect(preview).not.toContainText('words/min')
    await tab('review')
    await expect(box).toContainText('slower than the target')
    expect(scans).toBe(1)
    expect(writes).toEqual([])
    expect(await read()).toEqual(before)
    expect(errors).toEqual([])
  } finally {
    await request.delete(base)
  }
})

test('Script checks pace and names chapter positions even with the mixer folded', async ({
  page,
  request,
}) => {
  const chapters = '/api/books/000000000000/chapters'
  const { added } = await (await request.post(chapters)).json()
  const url = chapters + '/' + added
  const saved = ['His pencil moves.', "I'll start here.", 'The paper shifts.'].map((text, i) => ({
    text,
    voice: 'NARRATOR',
    label: 'NARRATOR',
    res: { path: 'chapter-' + i + '.wav', dur: 3 + i },
  }))
  let release!: () => void
  const waiting = new Promise<void>((resolve) => (release = resolve))
  try {
    await expect(
      await request.put(url + '/lines', {
        data: { lines: saved, text: saved.map((l) => l.text).join('\n') },
      }),
    ).toBeOK()
    const { lines } = await (await request.get(url)).json()
    const layout = await (await request.get(url + '/timeline')).json()
    const at = (i: number) => '0:' + layout.lines[i].start_s.toFixed(1).padStart(4, '0')
    let scans = 0
    await page.route('**' + url + '/timeline', async (route) => {
      await waiting
      await route.fulfill({ json: layout })
    })
    await page.route('**' + url + '/review', (route) => {
      scans++
      const rows = lines.map(
        (line: { id: string; key?: string; res: { path: string } }, index: number) => ({
          index,
          id: line.id,
          key: line.key ?? null,
          path: line.res.path,
          state: 'checked',
          complete: true,
          issues: index === 1 ? [{ code: 'contraction', at_s: null }] : [],
          ...(index === 2 ? { pace: { unit: 'words', rate: 100, units: 5, seconds: 3, at_s: 0 } } : {}),
        }),
      )
      return route.fulfill({
        contentType: 'application/x-ndjson',
        body: [{ state: 'start', total: 3 }, ...rows, { state: 'complete' }]
          .map((e) => JSON.stringify(e))
          .join('\n'),
      })
    })
    await page.addInitScript(() => localStorage.setItem('studio.strip', '0'))
    await page.goto('/')
    await page.locator('.ownrow[data-n="' + added + '"]').click()
    const toggle = page.locator('.issues-toggle')
    const menu = page.locator('#script-issues')
    await expect(toggle).toHaveAccessibleName('Check')
    await toggle.press('Enter')
    await menu.getByRole('button', { name: 'Check chapter' }).press('Enter')
    await expect(menu.getByRole('button', { name: 'Check changed audio' })).toBeFocused()
    await menu.locator('summary').press('Enter')
    const minimum = menu.getByRole('spinbutton', { name: /Minimum.*words/ })
    await minimum.fill('130')
    await minimum.press('Tab')
    await expect(menu.locator('.quick-row')).toHaveCount(2)
    await expect(menu.locator('.quick-issue').last()).toContainText('Slow delivery · Line start')
    const variant = page.locator('#ln1 .line-flag.variant')
    const slow = page.locator('#ln2 .line-flag')
    await expect(variant).toHaveAccessibleName(/Line start/)
    await expect(slow).toHaveAccessibleName(/Slow delivery · Line start/)
    release()
    await expect(variant).toHaveAttribute('data-at', at(1))
    await expect(slow).toHaveAttribute('data-at', at(2))
    await expect(menu.locator('.quick-issue').first()).toContainText(
      'Line starts at ' + at(1) + ' in chapter',
    )
    await expect(menu.locator('.quick-issue').last()).toContainText(
      'Slow delivery · ' + at(2) + ' in chapter',
    )
    await page.keyboard.press('Escape')
    await expect(menu).toBeHidden()
    await page.locator('#langsw button[lang="zh-CN"]').click()
    await toggle.click()
    await expect(menu.locator('.quick-issue').first()).toContainText('本章 ' + at(1) + ' 句首')
    await expect(menu.locator('.quick-issue').last()).toContainText('本章 ' + at(2))
    await page.setViewportSize({ width: 850, height: 580 })
    await expect(menu).toBeInViewport({ ratio: 0.98 })
    await expect(slow).toHaveAccessibleName(new RegExp('本章 ' + at(2)))
    await page.keyboard.press('Escape')
    await expect(menu).toBeHidden()
    await page.setViewportSize({ width: 1320, height: 850 })
    await page.locator('button[data-workspace=review]').click()
    await page.locator('.inbox summary').click()
    await expect(page.locator('.inbox .pace-box input')).toHaveValue('130')
    expect(scans).toBe(1)
    expect((await (await request.get(url)).json()).lines).toEqual(lines)
  } finally {
    release()
    await request.delete(url)
  }
})
