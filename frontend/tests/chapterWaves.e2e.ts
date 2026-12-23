import { expect, test } from '@playwright/test'

test('chapter waveforms follow the real voices, zoom and keyboard selection', async ({ page, request }) => {
  const upload = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'chapter-waves.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# On air\n\nWho is listening?\n'),
      },
    },
  })
  expect(upload.ok()).toBe(true)
  const { id } = await upload.json()
  const base = '/api/books/' + id
  const lines = ['Who is listening?', 'Just us.', 'And then there was silence.'].map((text, i) => ({
    text,
    voice: i === 1 ? '阿明' : 'NARRATOR',
    label: i === 1 ? 'Ming' : 'NARRATOR',
    ...(i < 2 ? { res: { path: 'wave-' + i + '.wav', dur: 3 + i } } : {}),
  }))
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  const ids: string[] = []
  page.on('request', (r) => {
    if (r.url().endsWith('/api/timeline/waveforms')) ids.push(...r.postDataJSON().ids)
  })
  try {
    expect((await request.put(base + '/chapters/1/lines', { data: { lines } })).ok()).toBe(true)
    await page.addInitScript(() => localStorage.setItem('studio.strip', '1'))
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    const strip = page.locator('#abbody')
    const clips = strip.locator('.ab-ln')
    const waves = strip.locator('.line-wave[data-drawn] path')
    await expect(clips).toHaveCount(3)
    await expect(waves).toHaveCount(2)
    await expect(clips.nth(2)).toHaveClass(/est/)
    await expect(clips.nth(2).locator('svg')).toHaveCount(0)
    await expect(strip.locator('.pj-tick').first()).toContainText('00:00')
    const colors = await waves.evaluateAll((els) => els.map((el) => getComputedStyle(el).color))
    expect(new Set(colors).size).toBe(2)
    const marks = async () => (await waves.first().getAttribute('d'))?.split('M').length || 0
    const prior = await marks()
    expect(prior).toBeGreaterThan(8)
    const loaded = [...ids]
    expect(new Set(ids).size).toBeGreaterThanOrEqual(2)
    await clips.nth(1).click()
    await expect(page.locator('#ln1')).toHaveClass(/sel/)
    const second = (await clips.nth(1).boundingBox())!
    const clicked = (await page.locator('#abhead').boundingBox())!
    expect(Math.abs(clicked.x + clicked.width / 2 - second.x - second.width / 2)).toBeLessThan(2)
    await clips.nth(1).press('ArrowLeft')
    await expect(clips.first()).toHaveAttribute('aria-pressed', 'true')
    await page.locator('#abzin').click()
    await expect.poll(marks).toBeGreaterThan(prior)
    // A hover indicates the exact time even as the zoomed lanes scroll
    // underneath it. The blue playhead stays put until a press.
    const ruler = strip.locator('.pj-ticks')
    const guide = strip.locator('.cursor-guide')
    const time = strip.locator('.cursor-time')
    const head = page.locator('#abhead')
    const before = await head.getAttribute('style')
    const box = (await ruler.boundingBox())!
    const x = Math.round(box.x + 85)
    await page.mouse.move(x, box.y + box.height + 22)
    await expect(guide).toBeVisible()
    const atPointer = async () => Math.round((await guide.boundingBox())!.x)
    await expect.poll(atPointer).toBe(x)
    const label = await time.textContent()
    await strip.evaluate((el) => (el.scrollLeft += 55))
    await expect(time).not.toHaveText(label!)
    await expect.poll(atPointer).toBe(x)
    expect(await head.getAttribute('style')).toBe(before)
    await page.mouse.move(x, box.y + 8)
    await page.mouse.down()
    await expect(guide).toBeHidden()
    await page.mouse.move(x + 20, box.y + 8)
    const cursor = (await head.boundingBox())!
    expect(Math.abs(cursor.x + cursor.width / 2 - x - 20)).toBeLessThan(2)
    await page.mouse.up()
    await page.mouse.move(x + 16, box.y + 8)
    await expect(guide).toBeVisible()
    await page.mouse.move(x, box.y - 20)
    await expect(guide).toBeHidden()
    await page.locator('#abfit').click()
    await expect.poll(marks).toEqual(prior)
    expect(ids).toEqual(loaded)
    await page.setViewportSize({ width: 390, height: 844 })
    await expect(clips.first()).toBeVisible()
    await expect(waves.first()).toBeVisible()
    expect(errors).toEqual([])
  } finally {
    await page.goto('about:blank')
    await request.delete(base)
  }
})

test('project hover shows time without moving the playback cursor', async ({ page }) => {
  await page.goto('/')
  await page.locator('#projlist .pj-item').filter({ hasText: 'Music rehearsal' }).click()
  const panel = page.locator('#pjtl')
  const clip = panel.locator('[data-cid=c2]').first()
  await expect(clip).toBeVisible()
  const head = panel.locator('.pj-playhead')
  const before = await head.boundingBox()
  const guide = panel.locator('.cursor-guide')
  await clip.hover()
  await expect(guide).toBeVisible()
  await expect(panel.locator('.cursor-time')).toHaveText(/^\d+:\d\d\.\d$/)
  expect(await head.boundingBox()).toEqual(before)
  await panel.locator('.pj-corner').hover()
  await expect(guide).toBeHidden()
})

test('waveform clicks and playhead drags seek without moving clips, including during playback', async ({
  page,
  request,
}) => {
  const projects: { name: string; id: string }[] = await (await request.get('/api/projects')).json()
  const { id } = projects.find((p) => p.name === 'Music rehearsal')!
  const snapshot = async () => (await (await request.get('/api/projects/' + id)).json()).clips.c2
  const original = await snapshot()
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  await page.goto('/')
  await page.locator('#projlist [data-pid="' + id + '"]').click()
  const panel = page.locator('#pjtl')
  const clip = panel.locator('.pj-clip[data-cid=c2]')
  const play = page.locator('#pjplay')
  const head = page.locator('#pjhead')
  const center = async () => {
    const h = (await head.boundingBox())!
    return h.x + h.width / 2
  }
  await expect(clip).toBeVisible()
  const initial = (await clip.boundingBox())!
  await page.mouse.move(initial.x + 1, initial.y + 30)
  await page.mouse.down()
  await page.mouse.move(initial.x + initial.width / 4, initial.y + 30, { steps: 4 })
  await page.mouse.up()
  await expect(page.locator('#pjtime')).toHaveText(/^0:02\.0 /)
  await clip.click({ position: { x: 20, y: 33 } })
  const box = (await clip.boundingBox())!
  const y = box.y + 34
  const x = (fraction: number) => box.x + box.width * fraction
  await page.mouse.click(x(0.25), y)
  await expect.poll(async () => Math.abs((await center()) - x(0.25))).toBeLessThan(2)
  await expect(page.locator('#pjtime')).toHaveText(/^0:02\.0 /)
  await page.mouse.move((await center()) + 2, y)
  await page.mouse.down()
  await page.mouse.move(x(0.5), y, { steps: 5 })
  await expect.poll(async () => Math.abs((await center()) - x(0.5))).toBeLessThan(2)
  await page.mouse.up()
  await expect(page.locator('#pjtime')).toHaveText(/^0:04\.0 /)
  await play.click()
  await expect(play).toHaveAttribute('data-state', 'pause')
  await expect.poll(center).toBeGreaterThan(x(0.53))
  await page.mouse.click(x(0.15), y)
  await expect.poll(center).toBeLessThan(x(0.35))
  await expect.poll(center).toBeGreaterThan(x(0.18))
  await page.mouse.move(await center(), y)
  await page.mouse.down()
  await page.mouse.move(x(0.66), y, { steps: 5 })
  await expect.poll(async () => Math.abs((await center()) - x(0.66))).toBeLessThan(2)
  await page.mouse.up()
  await expect(play).toHaveAttribute('data-state', 'pause')
  await expect.poll(center).toBeGreaterThan(x(0.7))
  await play.click()
  await expect(play).toHaveAttribute('data-state', 'play')
  await page.locator('#pjzin').click()
  await page.locator('#pjzin').click()
  await panel.evaluate((el) => {
    el.scrollLeft = 60
  })
  await expect.poll(async () => panel.evaluate((el) => el.scrollLeft)).toBeGreaterThan(0)
  const zoomed = (await clip.boundingBox())!
  await page.mouse.click(zoomed.x + zoomed.width * 0.5, zoomed.y + 34)
  await expect(page.locator('#pjtime')).toHaveText(/^0:04\.0 /)
  expect(await snapshot()).toEqual(original)
  expect(errors).toEqual([])
})
