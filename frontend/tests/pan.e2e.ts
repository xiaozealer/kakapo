import { expect, test } from '@playwright/test'

test('position a clip from the timeline, reopen it and restore the centre', async ({ page }) => {
  await page.goto('/')
  const open = async () => {
    await page.locator('#projlist .pj-item').filter({ hasText: 'Transcript practice' }).click()
    await page.locator('#pjtl .pj-clip').first().click()
    if (!(await page.locator('#pjc-pan').isVisible())) await page.locator('#pjinspbtn').click()
  }
  // Clip-specific tasks can arrive between focusing the control and the first keypress.
  let release!: () => void
  const gate = new Promise<void>((resolve) => (release = resolve))
  await page.route(
    (url) => url.pathname === '/api/assistant/suggestions' && url.searchParams.has('clip'),
    async (route) => {
      await gate
      await route.fulfill({
        json: {
          kind: 'speech',
          suggestions: [{ label: 'Lower by 3 dB', message: 'Reduce the gain by 3 dB.' }],
        },
      })
    },
    { times: 1 },
  )
  await open()
  const pan = page.locator('#pjc-pan')
  await expect(pan).toHaveAccessibleName('Pan')
  await pan.focus()
  release()
  await expect(page.locator('#assistant-context .assistant-suggestions')).toBeVisible()
  await expect(pan).toBeFocused()
  await expect(pan).toBeInViewport()
  const set = async (key: string) => {
    const saved = page.waitForResponse(
      (r) => r.request().method() === 'PATCH' && r.url().includes('/clips/'),
    )
    await page.keyboard.press(key)
    return (await saved).json()
  }
  expect((await set('Home')).pan).toBe(-1)
  await page.reload()
  await open()
  await expect(pan).toHaveAttribute('aria-valuetext', 'Left 100%')
  await pan.focus()
  expect((await set('ArrowRight')).pan).toBe(-0.99)
  await expect(pan).toHaveValue('-99')
  await expect(pan).toHaveAttribute('value', '-99') // project reloaded after PATCH
  await expect(pan).toBeFocused()
  const reset = page.waitForResponse((r) => r.request().method() === 'PATCH' && r.url().includes('/clips/'))
  await pan.dispatchEvent('dblclick')
  expect((await reset).ok()).toBe(true)
  await expect(pan).toHaveAttribute('aria-valuetext', 'Center')
})

test('browser playback matches stereo export for a mono voice and independent stereo channels', async ({
  page,
}) => {
  await page.goto('/')
  const liveGain = await page.evaluate(async () => {
    const ctx = new AudioContext()
    const output = ctx.destination
    await ctx.close()
    return output instanceof GainNode ? output.gain.value : null
  })
  expect(liveGain).toBe(0)
  const samples = await page.evaluate(async () => {
    const render = async (channels: number, pan: number) => {
      const ctx = new OfflineAudioContext(2, 256, 44100)
      const src = ctx.createBufferSource()
      src.buffer = ctx.createBuffer(channels, 256, 44100)
      src.buffer.getChannelData(0).fill(0.25)
      if (channels === 2) src.buffer.getChannelData(1).fill(-0.125)
      const output = (
        window as unknown as {
          pjOutput: (ctx: OfflineAudioContext, node: AudioNode, channels: number, pan: number) => void
        }
      ).pjOutput
      output(ctx, src.connect(ctx.createGain()), channels, pan)
      src.start()
      const data = await ctx.startRendering()
      return [data.getChannelData(0)[128], data.getChannelData(1)[128]]
    }
    return Promise.all([render(1, 0), render(1, -1), render(1, 0.3), render(2, -0.6), render(2, 1)])
  })
  const pairs = [
    [0.25, 0.25],
    [0.25 * Math.SQRT2, 0],
    [0.25 * Math.sqrt(0.7), 0.25 * Math.sqrt(1.3)],
    [0.25 * Math.sqrt(1.6), -0.125 * Math.sqrt(0.4)],
    [0, -0.125 * Math.SQRT2],
  ]
  for (const [i, pair] of pairs.entries()) {
    expect(samples[i][0]).toBeCloseTo(pair[0], 6)
    expect(samples[i][1]).toBeCloseTo(pair[1], 6)
  }
})
