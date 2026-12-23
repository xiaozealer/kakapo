import { test, expect } from '@playwright/test'

test('voice bank, timeline and Assistant share the picker without changing the project or default', async ({
  page,
  request,
}) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  const voice = '阿明'
  const info = async () =>
    (await (await request.get('/api/info')).json()).voices.find((v: { name: string }) => v.name === voice)
  const old = await info()
  expect(await request.post('/api/voice/rights', { data: { voice, basis: 'mine' } })).toBeOK()
  // Keep the trimmed sample within the supported range on both Mac and Linux.
  const wav = await (await request.get('/audio?path=picker-reference.wav')).body()
  const root = page.locator('#voicepicker')
  const vr = (id: string) => root.locator('[data-vr=' + id + ']')
  const upload = async () => {
    await root.locator('[data-origin=upload]').click()
    await vr('file').setInputFiles({ name: 'New voice.wav', mimeType: 'audio/wav', buffer: wav })
    await expect(vr('details')).toBeVisible()
    await root.locator('[data-length=trim]').click()
    await vr('start').fill('0.5')
    await vr('start').blur()
    await vr('end').fill('5.5')
    await vr('end').blur()
    await expect(vr('summary')).toContainText('5 s')
  }
  try {
    // The disposable workspace has no conversion worker. Exercise the real picker and APIs without a GPU.
    await page.route('**/api/intents?*', async (route) => {
      const response = await route.fetch()
      const json = await response.json()
      for (const it of json) {
        if (it.id !== 'change-voice') continue
        it.available = true
        it.models = [{ id: 'test-converter', name: 'Test converter' }]
      }
      await route.fulfill({ response, json })
    })
    await page.goto('/')
    await page.locator('#cast .vopen').filter({ hasText: voice }).click()
    await page.locator('#managerefs').click()
    await expect(vr('details')).toBeVisible()
    await expect(vr('use')).toHaveText('Set as default')
    await upload()
    await expect(vr('use')).toBeHidden()
    await vr('cancel').click()
    await page.locator('#mclose').click()
    await page.locator('#projlist .pj-item').filter({ hasText: 'Music rehearsal' }).click()
    await expect(page.locator('#pjtl .pj-clip').nth(2)).toBeVisible()
    const count = await page.locator('#pjtl .pj-clip').count()
    await page.locator('#pjtl .pj-clip').nth(2).click({ button: 'right' })
    await page.locator('#pjctx [data-intent=change-voice]').click()
    const mode = page.locator('#ip-pitch_mode')
    const shift = page.locator('#ip-pitch_shift')
    await expect(mode).toHaveValue('preserve')
    await expect(shift).toBeHidden()
    await mode.selectOption('manual')
    await shift.fill('3')
    await mode.selectOption('match')
    await expect(shift).toBeDisabled()
    await expect(page.locator('#pitch-help')).toContainText('whole vocal')
    await mode.selectOption('preserve')
    await page.locator('#ip-voice').click()
    // The test workspace has no converter. Use real selection data and stand in for GPU inference.
    await page.route('**/api/reference/inspect', async (route) => {
      const response = await route.fetch({ postData: { ...route.request().postDataJSON(), model: null } })
      const json = await response.json()
      json.model = { id: 'test-converter', name: 'Test converter' }
      await route.fulfill({ response, json })
    })
    const long = await (await request.get('/audio?path=chapter-foley-1.wav')).body()
    await root.locator('[data-origin=upload]').click()
    await vr('file').setInputFiles({ name: 'Long.wav', mimeType: 'audio/wav', buffer: long })
    await expect(vr('limits')).toContainText('Studio suggests 10 s')
    await expect(vr('use')).toBeEnabled()
    await root.locator('[data-length=all]').click()
    await expect(vr('advice')).toContainText('Long references can produce silence')
    await expect(vr('use')).toBeEnabled()
    await vr('use').click()
    await expect(root).toBeHidden()
    await page.locator('#intentbody button').filter({ hasText: 'Long.wav' }).click()
    await expect(vr('use')).toBeEnabled()

    // Cancel as soon as preview submission starts, even before its job ID arrives.
    let release!: () => void
    const pending = new Promise<void>((resolve) => {
      release = resolve
    })
    let job = 0
    const cancelled: string[] = []
    await page.route('**/api/reference/preview', async (route) => {
      const id = ++job
      if (id === 1) await pending
      await route.fulfill({ json: { job: 'trial-' + id, original: 'vocal', duration: 10, offset: 1 } })
    })
    await page.route('**/api/jobs/trial-*/cancel', async (route) => {
      cancelled.push(route.request().url().split('/').at(-2)!)
      await route.fulfill({ json: { state: 'cancelled' } })
    })
    await page.route('**/api/jobs/trial-*', async (route) => {
      const id = route.request().url().split('/').at(-1)!
      const state = cancelled.includes(id) ? 'cancelled' : id === 'trial-3' ? 'done' : 'running'
      const step = {
        artifacts: ['result'],
        stage: 'converting',
        conversion_warning: { start_s: 5, semitones: -3 },
      }
      await route.fulfill({ json: { state, steps: [step] } })
    })
    await vr('test').click()
    await expect.poll(() => job).toBe(1)
    await expect(vr('test')).toHaveText('Cancel preview')
    await vr('test').click()
    release()
    await expect.poll(() => cancelled).toEqual(['trial-1'])
    await expect(vr('test')).toHaveText('Preview 10 seconds')
    await expect(vr('compare')).toBeHidden()

    // Closing the picker must cancel a live preview too. Reopening starts a fresh request.
    await vr('test').click()
    await expect(vr('status')).toContainText('converting')
    await vr('cancel').click()
    await expect.poll(() => cancelled).toEqual(['trial-1', 'trial-2'])
    await page.locator('#intentbody button').filter({ hasText: 'Long.wav' }).click()
    await expect(vr('details')).toBeVisible()
    await vr('test').click()
    await expect(vr('compare')).toBeVisible()
    await expect(vr('offset')).toHaveValue('1')
    await expect(vr('status')).toContainText('Check pitch around 0:05')
    await expect(vr('status')).toContainText('3 semitones')
    await root.locator('[data-length=trim]').click()
    await vr('end').fill('24')
    await vr('end').blur()
    await expect(vr('compare')).toBeHidden()
    await expect(vr('use')).toBeEnabled()
    expect(cancelled).toEqual(['trial-1', 'trial-2'])
    await root.locator('[data-length=auto]').click()
    await expect(vr('use')).toBeEnabled()
    await page.unroute('**/api/reference/inspect')
    await vr('cancel').click()
    await page.locator('#intentbody button').filter({ hasText: 'Remove' }).click()
    await page.locator('#intent-provider').selectOption('')
    await page.locator('#ip-voice').click()
    await upload()
    await vr('use').click()
    await expect(page.locator('#intentbody')).toContainText('New voice.wav')
    await page.locator('#intent-provider').selectOption('test-converter')
    await page.locator('#intentgo').click()
    await expect(page.locator('#intentstatus')).toContainText('Review')
    await page.locator('#intent-provider').selectOption('')
    await page.locator('#intentbody button').filter({ hasText: 'Review' }).click()
    await expect(vr('start')).toHaveValue('0.5')
    await expect(vr('end')).toHaveValue('5.5')
    await vr('use').click()
    await expect(root).toBeHidden()
    await expect(page.locator('#intentbody')).not.toContainText('Review')
    await page.locator('#intentcancel').click()
    await expect(page.locator('#pjtl .pj-clip')).toHaveCount(count)
    await page.keyboard.press('Control+j')
    await page
      .locator('#assistant-panel .assistant-composer textarea')
      .last()
      .fill('Make this song use my voice')
    const chat = page.locator('#assistant-panel .vr')
    await expect(chat).toBeVisible()
    await chat.locator('[data-origin=clip]').click()
    await chat.locator('[data-vr=project]').selectOption({ index: 1 })
    await expect(chat.locator('[data-vr=details]')).toBeVisible()
    await chat.locator('[data-length=all]').click()
    await chat.locator('[data-vr=use]').click()
    await expect(page.locator('#assistant-panel .reference-chip')).toBeVisible()
    expect((await info()).default_ref).toEqual(old.default_ref)
    expect(errors).toEqual([])
  } finally {
    await request.post('/api/voice/rights', { data: { voice, basis: old.rights?.basis || 'unknown' } })
  }
})
