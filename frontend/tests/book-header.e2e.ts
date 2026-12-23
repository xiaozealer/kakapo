import { expect, test } from '@playwright/test'

test('one chapter clock includes pauses, with live book progress and current export actions', async ({
  page,
  request,
}) => {
  const upload = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'Harbor signals.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from(
          '# In the harbor\n\nThe river was frozen. Tomorrow we leave.\n\n# One ship\n\nTime to go.\n',
        ),
      },
    },
  })
  expect(upload.ok()).toBe(true)
  const { id } = await upload.json()
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  try {
    const lines = [
      {
        text: 'The river was frozen.',
        voice: 'NARRATOR',
        label: 'Ada',
        res: { path: 'audition.wav', dur: 3 },
      },
      { text: 'Tomorrow we leave.', voice: '阿明', label: 'Ben' },
    ]
    expect((await request.put(url + '/lines', { data: { lines } })).ok()).toBe(true)
    await page.addInitScript(() => localStorage.setItem('studio.strip', '1'))
    await page.goto('/')
    const entry = page.locator('[data-bid="' + id + '"]')
    const completed = entry.locator('.count')
    const header = page.locator('#bookhead')
    const status = page.locator('#chapter-tools .summary')
    const clock = page.locator('#abtime')
    await entry.click()
    await expect(header.locator('#bh-title')).toHaveText('In the harbor')
    await expect(completed).toHaveText('0 / 2')
    await expect(status).toHaveText('1 of 2 ready')
    await expect(clock).toContainText('≈')
    await expect(header).toContainText('Ada read by the narrator')
    const generate = page.locator('#ln1 [data-act=gen]')
    await generate.click()
    await expect(completed).toHaveText('1 / 2')
    await expect(status).toHaveText('2 of 2 ready')
    await expect(header.locator('#bh-banner .msg')).toHaveCount(0)
    await expect(header.getByRole('button', { name: 'Review chapter' })).toBeVisible()

    const layout = await (await request.get(url + '/timeline')).json()
    const [first, second] = layout.lines
    expect(layout.estimated).toBe(false)
    expect(second.gap_s).toBeGreaterThan(0)
    expect(layout.duration_s).toBeCloseTo(first.dur_s + second.gap_s + second.dur_s, 4)
    const end = '/ 0:' + layout.duration_s.toFixed(1).padStart(4, '0')
    await expect(clock).toContainText(end)

    await header.getByRole('button', { name: 'Export MP3' }).click()
    await expect(header.getByRole('link', { name: 'Download MP3' })).toBeVisible()
    await page.locator('#langsw button[lang="zh-CN"]').click()
    await expect(header.getByRole('button', { name: '重新导出' })).toBeVisible()
    await expect(status).toHaveText('已生成 2 / 2 句')
    await expect(clock).toContainText(end)
    await expect(header.locator('#bh-banner .msg')).toHaveCount(0)

    // A collapsed book still tracks accepted saves. Replacing a take retires its previous MP3.
    await page.locator('#abbtn').click()
    await expect(clock).toBeHidden()
    await entry.click()
    await expect(entry).toHaveAttribute('aria-expanded', 'false')
    await page.locator('#ln1 .txt').fill('We leave at dawn.')
    await expect(completed).toHaveText('0 / 2')
    await expect(status).toHaveText('已生成 1 / 2 句')
    await expect(header).toContainText('Ada 暂由旁白朗读')
    await page.locator('#abbtn').click()
    await expect(clock).toContainText('≈')
    await generate.click()
    await expect(completed).toHaveText('1 / 2')
    await expect(header.getByRole('button', { name: '导出 MP3' })).toBeVisible()
    await expect(header.getByRole('link', { name: '下载 MP3' })).toHaveCount(0)
  } finally {
    await request.delete(base)
  }
})

test('a chapter keeps setup visible until audio exists, then puts secondary actions one click away', async ({
  page,
  request,
}) => {
  const lines = ['The bakery opened before sunrise.', 'By six, the first bus had arrived.']
  const book = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'Morning route.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Open early\n\n' + lines.join(' ') + '\n\n# Route five\n\nTime to go.\n'),
      },
    },
  })
  expect(book.ok()).toBe(true)
  const base = '/api/books/' + (await book.json()).id
  try {
    const data = { lines: lines.map((text) => ({ voice: 'NARRATOR', label: 'NARRATOR', text })) }
    expect((await request.put(base + '/chapters/1/lines', { data })).ok()).toBe(true)
    await page.goto('/')
    const entry = page.locator('[data-bid="' + base.split('/').pop() + '"]')
    await entry.click()
    await expect(entry.locator('img')).toHaveCount(0)
    const header = page.locator('#bookhead')
    const steps = header.locator('#bh-steps')
    const toggle = header.locator('#bh-details > summary')
    await expect(header.locator('#bh-title')).toHaveText('Open early')
    await expect(header.locator('#bh-meta')).toContainText('of audio')
    await expect(steps).toBeVisible()
    await expect(steps.getByRole('button', { name: /^Generate/ })).toBeEnabled()
    const initial = (await header.boundingBox())!.height
    await page.locator('#ln0 [data-act="gen"]').click()
    await expect(header.getByRole('button', { name: 'Review chapter' })).toBeVisible()
    await expect(header.getByRole('button', { name: /Resume/ })).toBeVisible()
    await expect(header.locator('#bh-meta')).not.toContainText('of audio')
    await expect(steps).not.toBeVisible()
    expect((await header.boundingBox())!.height).toBeLessThan(initial)
    await toggle.click()
    await expect(steps).toBeVisible()
    await expect(header.getByRole('button', { name: /Remaining Chapters/ })).toBeVisible()
    await header.locator('#bh-textsum').click()
    await expect(header.locator('#bh-text')).toHaveText(lines.join(' '))
    await page.setViewportSize({ width: 390, height: 760 })
    await expect.poll(() => header.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
    await page.setViewportSize({ width: 1320, height: 850 })
    await header.locator('#bh-next').click()
    await expect(header.locator('#bh-title')).toHaveText('Route five')
    await expect(steps).toBeVisible()
    await header.locator('#bh-prev').click()
    await expect(header.locator('#bh-title')).toHaveText('Open early')
    await expect(steps).not.toBeVisible()
    await expect(header.locator('#bh-text')).not.toBeVisible()
  } finally {
    await request.delete(base)
  }
})
