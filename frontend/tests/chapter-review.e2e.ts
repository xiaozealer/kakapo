import { expect, test } from '@playwright/test'

test('review a saved chapter, audition one line and open the line inspector without changing recordings', async ({
  page,
  request,
}) => {
  const upload = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'chapter-pass.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Pier\n\nThe rope is wet.\n'),
      },
    },
  })
  expect(upload.ok()).toBe(true)
  const base = '/api/books/' + (await upload.json()).id
  const url = base + '/chapters/1'
  const read = async () => (await (await request.get(url)).json()).lines
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  try {
    const lines = ['The rope is wet.', 'Tie it here.', 'Try again.'].map((text, i) => ({
      text,
      voice: 'NARRATOR',
      label: 'NARRATOR',
      ...(i < 2 ? { res: { path: 'chapter-' + i + '.wav', dur: 3 + i } } : {}),
    }))
    expect((await request.put(url + '/lines', { data: { lines } })).ok()).toBe(true)
    const before = await read()
    await page.goto('/')
    await page.locator('[data-bid="' + base.split('/').pop() + '"]').click()
    const button = page.getByRole('button', { name: 'Review chapter' })
    await button.click()
    const panel = page.getByRole('dialog', { name: /Review chapter/ })
    await expect(panel).toContainText('Checked 3 / 3')
    await expect
      .poll(() =>
        panel.getByRole('status').evaluate((el) => {
          const box = el.parentElement!.getBoundingClientRect()
          const text = el.getBoundingClientRect()
          return Math.max(box.top - text.top, text.bottom - box.bottom, text.right - box.right)
        }),
      )
      .toBeLessThanOrEqual(1)
    await expect(panel).toContainText('Incomplete checks · 3')
    await expect(panel).toContainText('No take yet')
    await expect(panel.locator('article')).toHaveCount(3)
    await panel.locator('article').nth(1).getByRole('button', { name: 'Play' }).click()
    await expect
      .poll(() => panel.locator('audio').evaluate((el: HTMLAudioElement) => el.currentTime))
      .toBeGreaterThan(0.02)
    await panel.locator('article').nth(1).getByRole('button', { name: 'Open line' }).click()
    await expect(panel).toHaveCount(0)
    const take = page.getByRole('dialog', { name: /Review take.*2/ })
    await expect(take).toContainText('Tie it here.')
    await take.getByRole('button', { name: 'Close' }).click()
    expect(await read()).toEqual(before)

    // A response for an obsolete recording must never open the current line.
    await page.route('**/review', (route) =>
      route.fulfill({
        contentType: 'application/x-ndjson',
        body: [
          { state: 'start', total: 3 },
          { state: 'checked', index: 0, key: 'stale', id: before[0].id, path: before[0].res.path },
          { state: 'complete' },
        ]
          .map((x) => JSON.stringify(x))
          .join('\n'),
      }),
    )
    await button.click()
    await expect(panel.getByRole('alert')).toContainText('chapter changed')
    await expect(panel.locator('article')).toHaveCount(0)
    expect(errors).toEqual([])
  } finally {
    await request.delete(base)
  }
})
