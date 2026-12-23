import { expect, test } from '@playwright/test'

test('a manuscript whisper cites the narration, previews only on request and expires with the cue', async ({
  page,
  request,
}) => {
  const chapters = '/api/books/000000000000/chapters'
  const { added } = await (await request.post(chapters)).json()
  const url = chapters + '/' + added
  const narration = 'May whispered.'
  const text = 'Can you hear me?'
  const words = 'whispering, soft and close'
  const req = { voice: '阿明', text, words: 'warm, gentle pace' }
  const lines = [
    { text: narration, label: 'NARRATOR', voice: 'NARRATOR' },
    { ...req, req, label: 'May', res: { path: 'repair-2.wav', dur: 5 } },
  ]
  const read = async () => (await (await request.get(url)).json()).lines[1]
  try {
    await expect(
      await request.put(url + '/lines', { data: { lines, text: narration + '\n' + text } }),
    ).toBeOK()
    const original = await read()
    const actions: string[] = []
    await page.route('**' + url + '/listen', async (route) => {
      const body = route.request().postDataJSON()
      expect(body.index).toBe(1)
      actions.push(body.choice)
      const report = {
        heard: text,
        checked: ['signal', 'transcript', 'speaker', 'whisper'],
        missing: {},
        models: {},
        similarity: 0.82,
      }
      if (body.choice === 'review')
        return route.fulfill({
          json: {
            ...report,
            status: 'check',
            issues: [{ code: 'script_whisper', at_s: 0.9 }],
            manuscript_cue: { line: 1, text: narration },
            repair: { action: 'script_whisper', ticket: 'offer', words },
          },
        })
      expect(body.choice).toBe('preview_repair')
      expect(body.support_ref_id).toBeUndefined()
      if (body.ticket === 'offer')
        return route.fulfill({
          json: {
            review: { ...report, status: 'check', issues: [{ code: 'voiced_whisper', at_s: 0.3 }] },
            url: original.res.url + '?failed',
            ticket: null,
            next_preview: 'another',
          },
        })
      expect(body.ticket).toBe('another')
      return route.fulfill({
        json: {
          review: {
            ...report,
            status: 'pass',
            issues: [],
            similarity: 0.34,
            cast_evidence: { state: 'uncertain', voices: 3, primary: 0.34, alternative: 0.28 },
          },
          url: original.res.url.replace('repair-2.wav', 'repair-1.wav'),
          ticket: 'select',
        },
      })
    })
    await page.goto('/')
    await page.locator('.ownrow[data-n="' + added + '"]').click()
    await page.locator('#ln1 .txt').click()
    await page.locator('#review-line-tab').click()
    await page.locator('#line-review').getByRole('button', { name: 'Review take' }).click()
    const panel = page.getByRole('dialog', { name: /Review take|检查录音/ })
    await expect(panel).toContainText('Script calls for a whisper')
    await expect(panel.locator('[data-manuscript-cue]')).toContainText('Narration · Line 1')
    await expect(panel.locator('[data-manuscript-cue]')).toContainText(narration)
    await expect(panel).toContainText('Direction for B · ' + words)
    await expect(panel.locator('#whisper-reference')).toHaveCount(0)
    expect(actions).toEqual(['review'])
    await panel.getByRole('button', { name: 'Preview whispered take' }).click()
    await expect(panel.locator('.decision')).toContainText('B still sounds voiced')
    await expect(panel.getByRole('button', { name: 'Use this take' })).toHaveCount(0)
    expect(actions).toEqual(['review', 'preview_repair'])
    expect(await read()).toEqual(original)
    await panel.getByRole('button', { name: 'Try another whisper' }).click()
    await expect(panel.getByRole('button', { name: 'Try another whisper' })).toHaveCount(0)
    await expect(panel.locator('.voice-match')).toContainText('A 0.82 · B 0.34')
    await expect(panel.locator('.decision')).toContainText('voice match is inconclusive')
    await expect(panel.locator('[data-cast-comparison]')).toContainText('Closest other voice 0.28')
    await expect(panel.getByRole('button', { name: 'Use this take' })).toBeVisible()
    await panel.getByRole('button', { name: 'Close' }).click()
    expect(await read()).toEqual(original)
    await page.locator('#langsw button[lang="zh-CN"]').click()
    await page.locator('#chapter-tools [data-workspace=review]').click()
    const row = page.locator('.inbox [data-row="1"]')
    await expect(row).toContainText('旁白提示此处应为耳语')
    await row.locator('.issue').click()
    await expect(panel.locator('[data-manuscript-cue]')).toContainText('旁白 · 第 1 句')
    await expect(panel.getByRole('button', { name: '试听耳语版' })).toBeVisible()
    await panel.getByRole('button', { name: '关闭' }).click()
    await page.locator('#chapter-tools [data-workspace=script]').click()
    await page.locator('#ln0 .txt').fill('May asked.')
    await expect(page.locator('#ln1 .line-flag')).toHaveCount(0)
    await page.locator('#chapter-tools [data-workspace=review]').click()
    await expect(row).toHaveCount(0)
    expect(actions).toEqual(['review', 'preview_repair', 'preview_repair', 'review'])
  } finally {
    await request.delete(url)
  }
})

test('whisper preview uses only an explicit second clip and shows the identity tradeoff', async ({
  page,
  request,
}) => {
  const text = 'The last train passed us in the dark.'
  const upload = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'night-train.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Train lights\n\n' + text + '\n'),
      },
    },
  })
  const { id } = await upload.json()
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  const req = { text, voice: 'NARRATOR', words: 'whisper throughout' }
  const line = { ...req, label: req.voice, req, res: { path: 'repair-0.wav', dur: 3 } }
  const current = async () => (await (await request.get(url)).json()).lines[0]
  try {
    expect((await request.put(url + '/lines', { data: { lines: [line] } })).ok()).toBe(true)
    const saved = await current()
    const other = saved.res.url.replace('repair-0.wav', 'repair-1.wav')
    const previews: (string | undefined)[] = []
    await page.route('**/listen', async (route) => {
      const body = route.request().postDataJSON()
      const evidence = {
        heard: text,
        checked: ['signal', 'transcript', 'speaker', 'whisper'],
        models: { 'embed_speaker/1': 'local' },
        missing: {},
        similarity: 0.77,
        status: 'check',
        issues: [{ code: 'voiced_whisper', at_s: 0.72 }],
      }
      if (body.choice === 'review') {
        await route.fulfill({
          json: {
            ...evidence,
            repair: {
              action: 'whisper',
              ticket: 'offer',
              references: [{ id: 'hush', text: 'Keep this between us.', url: other }],
            },
          },
        })
        return
      }
      expect(body.choice).toBe('preview_repair')
      expect(body.ticket).toBe('offer')
      previews.push(body.support_ref_id)
      const paired = body.support_ref_id === 'hush'
      await route.fulfill({
        json: {
          review: paired ? { ...evidence, status: 'pass', issues: [], similarity: 0.47 } : evidence,
          url: other,
          ticket: paired ? 'select' : null,
        },
      })
    })
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    const review = page.getByRole('button', { name: 'Review take' })
    const panel = page.getByRole('dialog', { name: /Review take/ })
    const support = panel.locator('#whisper-reference')
    const preview = panel.getByRole('button', { name: 'Preview another reading' })
    const use = panel.getByRole('button', { name: 'Use this take' })
    await review.click()
    await expect(support).toHaveValue('')
    await preview.click()
    await expect(panel).toContainText('The chapter keeps the original.')
    await expect(use).toHaveCount(0)
    await panel.getByRole('button', { name: 'Close' }).click()
    await review.click()
    await support.selectOption('hush')
    const sample = panel.locator('.whisper-choice audio')
    await sample.evaluate((el: HTMLAudioElement) => el.play())
    await panel.getByRole('button', { name: /Listen at/ }).click()
    await expect(sample).toHaveJSProperty('paused', true)
    await preview.click()
    await expect(use).toBeVisible()
    await expect(panel.locator('.voice-match')).toContainText('A 0.77 · B 0.47')
    await expect(panel.locator('.voice-match')).toContainText('same character')
    await panel.getByRole('button', { name: 'Keep take A' }).click()
    await expect(panel).toHaveCount(0)
    expect(previews).toEqual([undefined, 'hush'])
    expect(await current()).toEqual(saved)
  } finally {
    await request.delete(base)
  }
})

test('audition a proposed repair, apply it once and restore the original', async ({ page, request }) => {
  const text = 'We never left the station.'
  const voice = 'NARRATOR'
  const upload = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'repair.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Platform five\n\n' + text + '\n'),
      },
    },
  })
  const { id } = await upload.json()
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  const original = 'repair-0.wav',
    candidate = 'repair-1.wav'
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  const current = async () => (await (await request.get(url)).json()).lines[0]
  try {
    const save = async (path: string) => {
      const existing = await current()
      const req = { text, voice, take: path === original ? 0 : 1 }
      const line = {
        ...req,
        label: voice,
        id: existing?.id,
        req,
        res: { path, dur: path === original ? 3 : 4 },
      }
      const next = { text: 'Our bags were already on board.', voice, label: voice }
      expect((await request.put(url + '/lines', { data: { lines: [line, next] } })).ok()).toBe(true)
      return current()
    }
    const first = await save(original)
    // Voice and transcript models are absent in the browser harness. The HTTP
    // integration tests exercise the actual worker, repair eligibility and undo.
    const actions: string[] = []
    let pass = false
    await page.route('**/listen', async (route) => {
      const req = route.request().postDataJSON()
      actions.push(req.choice)
      const line = await current()
      expect([req.key, req.path]).toEqual([line.key, line.res.path])
      const info = {
        checked: ['signal', 'transcript', 'speaker'],
        models: { 'transcribe/1': 'listener' },
        missing: {},
        status: 'pass',
        issues: [],
        heard: text,
        similarity: 0.92,
      }
      if (req.choice === 'review') {
        await route.fulfill({
          json: {
            ...info,
            status: 'check',
            issues: [{ code: 'repeated_line', at_s: 1.21 }],
            heard: text + ' ' + text,
            emotion_deferred: !req.with_emotion,
            repair: { ticket: 'offer', action: 'remove_copy' },
          },
        })
      } else if (req.choice === 'preview_repair') {
        expect(req.ticket).toBe('offer')
        await route.fulfill({
          json: {
            review: pass
              ? info
              : { ...info, status: 'partial', missing: { 'embed_speaker/1': 'unavailable' } },
            url: first.res.url.replace(original, candidate),
            ticket: pass ? 'select' : null,
          },
        })
      } else if (req.choice === 'select_repair') {
        expect(['select', 'undo']).toContain(req.ticket)
        const row = await save(req.ticket === 'select' ? candidate : original)
        await route.fulfill({
          json: { key: row.key, path: row.res.path, ticket: req.ticket === 'select' ? 'undo' : null },
        })
      } else {
        throw new Error(req.choice)
      }
    })
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    const button = page.getByRole('button', { name: 'Review take' })
    const panel = page.getByRole('dialog', { name: /Review take/ })
    const press = async (name: string) => panel.getByRole('button', { name, exact: true }).click()
    await button.click()
    await expect(panel).toContainText('The whole line may have been read twice')
    await press('Estimate mood')
    await expect(panel.getByRole('button', { name: 'Estimate mood' })).toHaveCount(0)
    await press('Preview one correction')
    await expect(panel).toContainText('The chapter keeps the original.')
    await expect(panel.getByRole('button', { name: 'Use this take' })).toHaveCount(0)
    await press('Close')
    await expect(panel).toHaveCount(0)
    pass = true
    await button.click()
    await press('Preview one correction')
    const players = panel.locator('audio')
    await expect(players).toHaveCount(2)
    for (const audio of await players.all()) await audio.evaluate((p: HTMLAudioElement) => p.play())
    await expect(players.first()).toHaveJSProperty('paused', true)
    expect((await current()).res.path).toBe(original)
    await press('Use this take')
    await expect(panel).toContainText('Changed only this line.')
    expect((await current()).res.path).toBe(candidate)
    await press('Undo')
    await expect(panel).toContainText('Original restored.')
    await press('Close')
    await expect(panel).toHaveCount(0)
    expect((await current()).res.path).toBe(original)
    expect(actions).toEqual([
      'review',
      'review',
      'preview_repair',
      'review',
      'preview_repair',
      'select_repair',
      'select_repair',
    ])
    await button.click()
    await press('Preview one correction')
    await press('Use this take')
    await expect(panel).toContainText('Changed only this line.')
    // The server saved the new take. An old chapter must not become editable
    // while the first reload is delayed, or if that reload fails.
    let release!: () => void
    const gate = new Promise<void>((resolve) => (release = resolve))
    await page.route(
      '**' + url,
      async (route) => {
        await gate
        await route.fulfill({ status: 503, json: { detail: 'Unavailable' } })
      },
      { times: 1 },
    )
    await page.keyboard.press('Escape')
    await expect(panel).toContainText('Reloading the chapter')
    expect(await panel.evaluate((el) => el.matches(':modal'))).toBe(true)
    release()
    await expect(panel).toContainText('Could not verify the saved take')
    await press('Reload chapter')
    await expect(panel).toHaveCount(0)
    const updated = 'Our bags were elsewhere.'
    await page.locator('#ln1 .txt').fill(updated)
    await expect.poll(async () => (await (await request.get(url)).json()).lines[1].text).toBe(updated)
    expect((await current()).res.path).toEqual(candidate)
    await page.reload()
    await page.locator('[data-bid="' + id + '"]').click()
    await expect(page.locator('#ln1 .txt')).toHaveText(updated)
    expect((await current()).res.path).toEqual(candidate)
    expect(errors).toEqual([])
  } finally {
    await request.delete(base)
  }
})

test('a possible scripted laugh keeps the heard words and offers no retake in either language', async ({
  page,
  request,
}) => {
  const chapters = '/api/books/000000000000/chapters'
  const { added } = await (await request.post(chapters)).json()
  const url = chapters + '/' + added
  const narration = '小夏笑出了声。'
  const text = '第二天就到了。'
  const heard = '呵呵第二天就到了'
  const req = { text, voice: '阿明' }
  const lines = [
    { text: narration, label: 'NARRATOR', voice: 'NARRATOR' },
    { ...req, req, label: '小夏', res: { path: 'repair-2.wav', dur: 5 } },
  ]
  const read = async () => (await (await request.get(url)).json()).lines[1]
  try {
    await expect(
      await request.put(url + '/lines', { data: { lines, text: narration + '\n' + text } }),
    ).toBeOK()
    const before = await read()
    const actions: string[] = []
    await page.route('**' + url + '/listen', (route) => {
      actions.push(route.request().postDataJSON().choice)
      return route.fulfill({
        json: {
          status: 'check',
          issues: [{ code: 'script_laughter', at_s: 0.1 }],
          checked: ['signal', 'transcript', 'speaker'],
          differences: [{ kind: 'insert', index: 0, expected: [], heard: ['呵', '呵'] }],
          models: {},
          missing: {},
          heard,
          manuscript_cue: { line: 1, text: narration },
          direction_target: { kind: 'laughter', target: 'laugh' },
        },
      })
    })
    await page.goto('/')
    await page.locator('.ownrow[data-n="' + added + '"]').click()
    await page.locator('#ln1 .txt').click()
    await page.locator('#review-line-tab').click()
    const panel = page.getByRole('dialog', { name: /Review take|检查录音/ })
    for (const zh of [false, true]) {
      if (zh) await page.locator('#langsw button[lang="zh-CN"]').click()
      await page.locator('#line-review').getByRole('button', { name: /Review take|检查录音/ }).click()
      await expect(panel).toContainText(zh ? '可能是原文提示的笑声' : 'Possible scripted laugh')
      await expect(panel.locator('[data-manuscript-cue]')).toContainText(narration)
      await expect(panel.locator('.heard')).toContainText(heard)
      await expect(panel.locator('.finding')).toContainText(zh ? '复听开头' : 'opening sound')
      await expect(panel.getByRole('button', { name: /Preview|Use this take|试听.*版|选用/ })).toHaveCount(0)
      await panel.getByRole('button', { name: zh ? '关闭' : 'Close' }).click()
    }
    expect(actions).toEqual(['review', 'review'])
    expect(await read()).toEqual(before)
  } finally {
    await request.delete(url)
  }
})
