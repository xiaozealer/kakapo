import { expect, test, type APIRequestContext, type Page } from '@playwright/test'

// Inspect Web Audio nodes, not just the state of the buttons controlling them.
declare const PLAYER: {
  amp?: GainNode
  level: number
  currentTime: number
  sides?: AudioParam[]
}
declare const PJ: { nodes: AudioBufferSourceNode[] }

async function playback(page: Page) {
  return page.evaluate(() => ({
    position: PLAYER.currentTime,
    voice: PLAYER.amp && PLAYER.amp.gain.value / PLAYER.level,
    sides: PLAYER.sides?.map((gain) => gain.value),
    layers: PJ.nodes.length,
  }))
}

async function openChapter(
  page: Page,
  request: APIRequestContext,
  testChapter: (url: string, project: string) => Promise<void>,
  layers = true,
) {
  const book = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'chapter-mix.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Ferry stop\n\nThe queue was already around the corner.\n'),
      },
    },
  })
  await expect(book).toBeOK()
  const { id } = await book.json()
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  try {
    const lines = [
      {
        text: 'The queue was already around the corner.',
        label: 'NARRATOR',
        voice: 'NARRATOR',
        res: { path: 'chapter-mix-2.wav', dur: 5 },
      },
      {
        text: 'A second ferry came in after dark.',
        label: 'May',
        voice: '阿明',
        res: { path: 'chapter-mix-1.wav', dur: 4 },
      },
    ]
    await expect(await request.put(url + '/lines', { data: { lines } })).toBeOK()
    let project = ''
    if (layers) {
      const extras = await request.post(url + '/extras', { data: { music: 'Strings', sounds: 'Cafe' } })
      await expect(extras).toBeOK()
      const { id: pid, tracks } = await extras.json()
      project = '/api/projects/' + pid
      const projects: { id: string; name: string }[] = await (await request.get('/api/projects')).json()
      const rehearsal = projects.find((p) => p.name === 'Music rehearsal')!
      const { clips } = await (await request.get('/api/projects/' + rehearsal.id)).json()
      for (const [i, clip] of [clips.c2, clips.c3].entries()) {
        const buffer = await (
          await request.get('/api/artifacts/' + clip.takes[clip.chosen] + '/audio')
        ).body()
        await expect(
          await request.post(project + '/import', {
            multipart: {
              file: { name: 'Layer ' + i + '.wav', mimeType: 'audio/wav', buffer },
              track: tracks[i].id,
              start_s: '0',
            },
          }),
        ).toBeOK()
      }
    }
    await page.addInitScript(() => localStorage.setItem('studio.strip', '1'))
    await page.route('**' + url + '/timeline', async (route) => {
      const response = await route.fetch()
      const layout = await response.json()
      if (layout.lines?.[0]) layout.lines[0].pan = -0.6
      await route.fulfill({ response, json: layout })
    })
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    await expect(page.locator('#chapter-tools [data-workspace=timeline]')).toHaveCount(0)
    await expect(page.locator('#chapter-tools [data-workspace=script]')).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    await page.locator('#mix-toggle').click()
    await expect(page.locator('#ln0 .txt')).toBeVisible()
    await expect(page.locator('#abbody .ab-ln')).toHaveCount(2)
    await testChapter(url, project)
    expect(errors).toEqual([])
  } finally {
    await page.unrouteAll({ behavior: 'wait' })
    await request.delete(base)
  }
}

test('audition a layer or narration on the playing clock without writing any solos', async ({
  page,
  request,
}) => {
  await openChapter(page, request, async (_, project) => {
    const tracks = async () => (await (await request.get(project)).json()).tracks
    const before = await tracks()
    const saved: object[] = []
    page.on('request', (r) => {
      if (r.method() === 'PATCH' && r.url().includes(project + '/tracks/')) saved.push(r.postDataJSON())
    })
    const strip = page.locator('#strip-transport')
    const solo = strip.getByRole('button', { name: 'Solo narration' })
    const desk = page.locator('.desk')
    await expect(solo).toBeVisible()
    await expect(strip.getByRole('button', { name: /Standard|Cinematic/ })).toHaveCount(0)
    await page.evaluate(() =>
      window.addEventListener(
        'studio:enhance',
        () => {
          document.body.dataset.enhance = 'opened'
        },
        { once: true },
      ),
    )
    await page.getByRole('button', { name: 'Enhance with AI' }).click()
    await expect(page.locator('body')).toHaveAttribute('data-enhance', 'opened')
    await page.getByRole('button', { name: 'Close AI Kakapo' }).click()
    await strip.getByRole('button', { name: 'Audition selected line' }).click()
    await expect.poll(async () => (await playback(page)).layers).toBe(2)
    // The Web Audio clock can still be at zero when the sources are scheduled.
    await expect.poll(async () => (await playback(page)).position).toBeGreaterThan(0)
    const start = await playback(page)
    expect(start.voice).toBeCloseTo(Math.SQRT1_2, 4)
    expect(start.sides?.[0]).toBeCloseTo(Math.sqrt(1.6), 4)
    expect(start.sides?.[1]).toBeCloseTo(Math.sqrt(0.4), 4)
    await solo.click()
    await expect.poll(async () => (await playback(page)).voice).toBeCloseTo(1, 4)
    const dry = await playback(page)
    expect(dry.layers).toBe(0)
    expect(dry.sides).toEqual([1, 1])
    await desk.getByRole('button', { name: 'Solo Cafe' }).click()
    await expect(solo).toHaveAttribute('aria-pressed', 'false')
    await expect.poll(async () => (await playback(page)).voice).toBeCloseTo(0, 4)
    await expect.poll(async () => (await playback(page)).layers).toBe(1)
    const lane = page.locator('#abbody').getByRole('button', { name: 'Solo Cafe' })
    await expect(lane).toHaveAttribute('aria-pressed', 'true')
    await lane.click()
    await expect.poll(async () => (await playback(page)).layers).toBe(2)
    // The layer nodes reconnect before the de-clicking gain ramp completes.
    await expect.poll(async () => (await playback(page)).voice).toBeCloseTo(Math.SQRT1_2, 4)
    const restored = await playback(page)
    expect(restored.sides).toEqual(start.sides)
    expect(restored.position).toBeGreaterThan(start.position)
    await strip.getByRole('button', { name: 'Pause' }).click()
    expect(saved).toEqual([])
    expect(await tracks()).toEqual(before)
    await desk.getByRole('button', { name: 'Mute Cafe' }).click()
    await expect(desk.getByRole('button', { name: 'Unmute Cafe' })).toHaveAttribute('aria-pressed', 'true')
    await lane.click()
    await expect(strip.getByRole('button', { name: 'Stop soloing Cafe' })).toBeVisible()
    await page.locator('#abbtn').click()
    await page.locator('#abbtn').click()
    await expect(lane).toHaveAttribute('aria-pressed', 'false')
    expect(saved).toEqual([{ mute: true }])
    expect((await tracks()).find((t: { name: string }) => t.name === 'Cafe')).toMatchObject({ mute: true })
  })
})

test('choose chapter export independently of playback and preserve the full mix link', async ({
  page,
  request,
}) => {
  await openChapter(page, request, async (url, project) => {
    const tracks = async () => (await (await request.get(project)).json()).tracks
    const before = await tracks()
    const choices: string[] = []
    page.on('request', (req) => {
      if (req.method() === 'POST' && req.url().endsWith(url + '/export'))
        choices.push(req.postDataJSON().mix)
    })
    const exportReply = () =>
      page.waitForResponse((r) => r.url().endsWith(url + '/export') && r.request().method() === 'POST')
    const desk = page.locator('.desk')
    const choose = desk.getByRole('button', { name: 'Export MP3…' })
    const dialog = page.getByRole('dialog', { name: 'Export chapter as MP3' })
    await page.getByRole('button', { name: 'Solo narration' }).click()
    await choose.click()
    await dialog.getByRole('button', { name: 'Cancel' }).click()
    await expect(dialog).toBeHidden()
    expect(choices).toEqual([])
    await choose.click()
    const current = exportReply()
    await dialog.getByRole('button', { name: 'Current mix' }).click()
    const exported = await (await current).json()
    expect(exported).toMatchObject({ mix: 'current', project: project.split('/').pop() })
    const full = page.locator('#bookhead a[download]')
    await expect(full).toHaveAttribute('href', exported.url)
    await desk.getByRole('button', { name: 'Solo Strings' }).click()
    await choose.click()
    const dry = exportReply()
    await dialog.getByRole('button', { name: 'Narration only' }).click()
    const narration = await (await dry).json()
    expect(narration).toMatchObject({ mix: 'narration', project: null })
    expect(narration.url).not.toBe(exported.url)
    expect(choices).toEqual(['current', 'narration'])
    await expect(full).toHaveAttribute('href', exported.url)
    expect(await tracks()).toEqual(before)
    // Saved mix changes immediately invalidate the old download. Monitoring
    // and the separate dry export above left it alone. Restore the original
    // values without navigating away or rendering another MP3.
    await desk.getByRole('button', { name: 'Mute Cafe' }).click()
    await expect(desk.getByRole('button', { name: 'Unmute Cafe' })).toBeVisible()
    await expect(full).toHaveCount(0, { timeout: 3000 })
    await expect(
      page.locator('#bookhead').getByRole('button', { name: 'Export MP3', exact: true }),
    ).toBeVisible()
    await desk.getByRole('button', { name: 'Unmute Cafe' }).click()
    await expect(full).toHaveAttribute('href', exported.url)
    await page.locator('#langsw button[lang="zh-CN"]').click()
    await page.locator('#abbtn').click()
    await page.locator('#bookhead').getByRole('button', { name: '重新导出' }).click()
    await expect(page.getByRole('dialog', { name: '将本章导出为 MP3' })).toBeVisible()
    await page.keyboard.press('Escape')
    expect(choices).toEqual(['current', 'narration'])
  })
})

test('panned voices alone still allow a centred narration comparison and separate export', async ({
  page,
  request,
}) => {
  await openChapter(
    page,
    request,
    async () => {
      const solo = page.getByRole('button', { name: 'Solo narration' })
      await solo.click()
      await page.locator('#strip-transport').getByRole('button', { name: 'Audition selected line' }).click()
      await expect.poll(async () => (await playback(page)).sides).toEqual([1, 1])
      await solo.click()
      await expect.poll(async () => (await playback(page)).voice).toBeCloseTo(Math.SQRT1_2, 4)
      await page.locator('.desk').getByRole('button', { name: 'Export MP3…' }).click()
      await expect(page.getByRole('dialog', { name: 'Export chapter as MP3' })).toBeVisible()
    },
    false,
  )
})

test('the script, timeline, saved track levels and playback stay together as the panel folds', async ({
  page,
  request,
}) => {
  await openChapter(page, request, async (url, project) => {
    const script = page.locator('#chapter-tools [data-workspace=script]')
    const mix = page.locator('#mix-toggle')
    const strip = page.locator('#abstrip')
    const time = page.locator('#abtime')
    const fold = page.locator('#abbtn')
    const selected = page.locator('#ln1')
    const layout = await (await request.get(url + '/timeline')).json()
    await expect(script).toHaveAttribute('aria-pressed', 'true')
    await expect(mix).toHaveAttribute('aria-expanded', 'true')
    await selected.locator('.txt').click()
    await expect(page.locator('#abbody .ab-ln[data-line="1"]')).toHaveAttribute('aria-pressed', 'true')
    await expect(time).toContainText('0:' + layout.lines[1].start_s.toFixed(1).padStart(4, '0') + ' /')
    await expect(selected).toBeInViewport()
    const marker = await time.textContent()
    await mix.click()
    await expect(page.locator('#chapter-mixer')).toBeHidden()
    await expect(selected).toHaveAttribute('aria-selected', 'true')
    await mix.click()
    await expect(time).toHaveText(marker!)
    await expect(selected).toBeInViewport()
    const level = page.locator('.desk').getByRole('spinbutton', { name: 'Cafe' })
    const patch = page.waitForResponse(
      (r) => r.request().method() === 'PATCH' && r.url().includes(project + '/tracks/'),
    )
    await level.fill('-0.5')
    await level.press('Enter')
    expect((await patch).ok()).toBeTruthy()
    await expect(level).toHaveValue('-0.5')
    await expect(page.locator('#abbody .pk-effects .track-level input')).toHaveValue('-0.5')
    await expect(selected).toHaveAttribute('aria-selected', 'true')
    await expect(script).toHaveAttribute('aria-pressed', 'true')
    await page.locator('#abbody .ab-ln[data-line="0"]').click()
    await expect(page.locator('#ln0')).toHaveAttribute('aria-selected', 'true')
    // Clicking the middle of this five-second waveform seeks to the pointer.
    await expect(time).toContainText('0:02.5 /')
    await page.locator('#strip-transport').getByRole('button', { name: 'Audition selected line' }).click()
    await expect.poll(async () => (await playback(page)).layers).toBe(2)
    await expect.poll(async () => (await playback(page)).position).toBeGreaterThan(0)
    const before = await playback(page)
    await fold.click()
    await expect(page.locator('#abbody')).toBeHidden()
    await expect(page.locator('#chapter-mixer')).toBeHidden()
    await expect(page.locator('#ln0')).toBeVisible()
    await expect.poll(async () => (await playback(page)).position).toBeGreaterThan(before.position)
    const folded = await playback(page)
    expect(folded.layers).toBe(2)
    await fold.click()
    await expect(page.locator('#abbody')).toBeVisible()
    await expect(mix).toHaveAttribute('aria-expanded', 'false')
    await expect.poll(async () => (await playback(page)).position).toBeGreaterThan(folded.position)
    await strip.getByRole('button', { name: 'Pause' }).click()
    await page.setViewportSize({ width: 390, height: 760 })
    if ((await page.locator('#inspbtn').getAttribute('aria-pressed')) === 'true')
      await page.locator('#inspbtn').click()
    await mix.click()
    await expect(page.locator('#chapter-mixer')).toBeInViewport()
    await expect(page.locator('#abbody')).toBeInViewport()
    await expect(page.locator('#ln0')).toBeInViewport()
    expect(await strip.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
    await expect(script).toHaveAttribute('aria-pressed', 'true')
  })
})

test('Studio Actions sets the numeric audition rate without retiming or changing the chapter', async ({
  page,
  request,
}) => {
  await openChapter(
    page,
    request,
    async (url) => {
      const saved = async () => (await (await request.get(url)).json()).lines
      const original = await saved()
      await page.locator('#ln0 .txt').click()
      await page.keyboard.press('Control+k')
      const palette = page.locator('dialog.palette')
      await palette.getByRole('combobox').fill('Adjust voice preview speed')
      await palette.getByRole('option', { name: /Adjust voice preview speed/ }).click()
      await palette.getByLabel('Rate *').selectOption('1.25')
      const proposal = page.waitForRequest((r) => r.url().endsWith('/api/actions/preview'))
      await palette.getByRole('button', { name: 'Preview in Studio' }).click()
      expect((await proposal).postDataJSON().steps).toEqual([{ op: 'preview_speed', rate: 1.25 }])
      await page
        .locator('#assistant-panel')
        .getByRole('button', { name: 'Preview line 1 at 1.25×' })
        .click()
      await expect(page.locator('#chapter-mixer .preview-rate select')).toHaveValue('1.25')
      await expect
        .poll(() =>
          page
            .locator('#chapter-mixer .preview-rate audio')
            .evaluate((a: HTMLAudioElement) => a.playbackRate),
        )
        .toBe(1.25)
      expect(await saved()).toEqual(original)
    },
    false,
  )
})

test('the timeline divider resizes without seeking and remembers the preferred height', async ({
  page,
  request,
}) => {
  await openChapter(page, request, async (url) => {
    const divider = page.getByRole('separator', { name: 'Resize timeline' })
    const pane = page.locator('#chapter-sequence')
    const height = () => pane.evaluate((el) => Math.round(el.getBoundingClientRect().height))
    const fold = page.locator('#abbtn')
    const line = page.locator('#ln1')
    await line.locator('.txt').click()
    await expect(line).toHaveAttribute('aria-selected', 'true')
    const time = await page.locator('#abtime').textContent()
    await expect(divider).toBeVisible()
    const original = await height()
    const box = (await divider.boundingBox())!
    const x = box.x + box.width / 2
    const y = box.y + box.height / 2
    await page.mouse.move(x, y)
    await page.mouse.down()
    await page.mouse.move(x, y - 90, { steps: 5 })
    await page.mouse.up()
    await expect.poll(height).toBe(original + 90)
    await divider.press('ArrowDown')
    await expect.poll(height).toBe(original + 74)
    await expect(line).toHaveAttribute('aria-selected', 'true')
    await expect(page.locator('#abtime')).toHaveText(time!)
    await fold.click()
    await expect(divider).toBeHidden()
    await expect.poll(height).toBe(0)
    await fold.click()
    await expect.poll(height).toBe(original + 74)
    await page.setViewportSize({ width: 1000, height: 540 })
    await expect.poll(height).toBeLessThan(original + 74)
    expect(await page.locator('#main').evaluate((el) => el.clientHeight)).toBeGreaterThan(200)
    await page.setViewportSize({ width: 1320, height: 850 })
    await expect.poll(height).toBe(original + 74)
    await page.reload()
    await page.locator('[data-bid="' + url.split('/')[3] + '"]').click()
    await expect(page.locator('#abbody .ab-ln')).toHaveCount(2)
    await expect.poll(height).toBe(original + 74)
    await divider.dblclick()
    await expect.poll(height).toBeLessThan(original)
    await page.locator('#mix-toggle').click()
    await expect.poll(height).toBe(original)
    await page.locator('#strip-transport').getByRole('button', { name: 'Audition selected line' }).click()
    await expect.poll(async () => (await playback(page)).position).toBeGreaterThan(0)
    const before = await playback(page)
    await divider.press('ArrowUp')
    await expect.poll(height).toBe(original + 16)
    await expect.poll(async () => (await playback(page)).position).toBeGreaterThan(before.position)
    expect((await playback(page)).layers).toBe(2)
  })
})

test('chapter layers share clip gain, mute, preview, new track, and undo with projects', async ({
  page,
  request,
}) => {
  await openChapter(page, request, async (_url, project) => {
    const tl = page.locator('#abbody')
    const bar = page.locator('#abclipbar')
    const clip = tl.locator('.pk-music .pj-clip').first()
    const line = clip.locator('.pj-gain')
    await expect(tl.locator('.ab-ln .pj-gain')).toHaveCount(0)
    await expect(line).toBeVisible()
    const data = async () => (await request.get(project)).json()
    const initial = await data()
    const id = (await clip.getAttribute('data-cid'))!
    await line.scrollIntoViewIfNeeded()
    const bounds = (await line.boundingBox())!
    const x = bounds.x + bounds.width * 0.35,
      y = bounds.y + bounds.height / 2
    await page.mouse.move(x, y)
    await page.mouse.down()
    await page.mouse.move(x, y + 24, { steps: 5 })
    await expect(line).toHaveAttribute('aria-valuenow', '-6')
    await page.mouse.up()
    await expect.poll(async () => (await data()).clips[id].gain_db).toBe(-6)
    await expect(bar).toBeVisible()
    await bar.getByRole('button', { name: 'Mute clip', exact: true }).click()
    await expect(clip).toHaveClass(/clip-muted/)
    const muted = await data()
    await bar.getByRole('button', { name: 'Listen alone' }).click()
    await expect.poll(async () => (await playback(page)).layers).toBe(1)
    await bar.getByRole('button', { name: 'End preview' }).click()
    expect((await data()).edit_revision).toEqual(muted.edit_revision)
    await bar.getByRole('button', { name: 'Move to new track' }).click()
    await expect.poll(async () => (await data()).tracks.length).toBe(initial.tracks.length + 1)
    await bar.getByRole('button', { name: 'Undo move' }).click()
    await bar.getByRole('button', { name: 'Undo clip mute change' }).click()
    await bar.getByRole('button', { name: 'Undo clip level' }).click()
    await expect.poll(async () => (await data()).clips).toEqual(initial.clips)
  })
})
