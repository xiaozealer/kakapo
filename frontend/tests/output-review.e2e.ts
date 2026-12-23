import { expect, test, type Page } from '@playwright/test'

async function open(page: Page, project = 'Radio rehearsal') {
  await page.goto('/')
  await expect(page.locator('#projlist .pj-item').first()).toBeAttached()
  if (await page.locator('body.noside').count()) await page.locator('#sidebtn').click()
  await page.locator('#projlist .pj-item').filter({ hasText: project }).click()
  await page.locator('#projview [data-workspace=review]').click()
  await page.getByRole('button', { name: 'Check an output' }).click()
  const form = page.locator('.output-review')
  await expect(form.locator('[name=workflow]')).toBeEnabled()
  return form
}
test('project review releases the inspector immediately and preserves the timeline setting', async ({
  page,
}) => {
  await page.goto('/')
  await page.locator('#projlist .pj-item').filter({ hasText: 'Radio rehearsal' }).click()
  const inspector = page.locator('#inspector')
  if (!(await inspector.isVisible())) await page.locator('#pjinspbtn').click()
  await expect(inspector).toBeVisible()

  // A background WebView can suspend transitions. Check the first frame of
  // the new workspace before a discrete display transition could finish.
  const review = page.locator('#projview [data-workspace=review]')
  const layout = await review.evaluate(async (button: HTMLButtonElement) => {
    button.click()
    await new Promise(requestAnimationFrame)
    return {
      review: document.getElementById('project-review')!.getClientRects().length > 0,
      inspector: document.getElementById('inspector')!.getClientRects().length > 0,
    }
  })
  expect(layout).toEqual({ review: true, inspector: false })
  await page.locator('#projview [data-workspace=timeline]').click()
  await expect(inspector).toBeVisible()
})

test('review the actual mix, listen around a duration miss and jump to project time', async ({
  page,
  request,
}) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  const projects: { name: string; id: string }[] = await (await request.get('/api/projects')).json()
  const base = '/api/projects/' + projects.find((p) => p.name === 'Radio rehearsal')!.id
  const before = await (await request.get(base)).json()
  const form = await open(page)
  await expect(form.locator('[name=workflow]')).toHaveValue('mastering')
  await expect(form.locator('[name=output]')).toHaveValue('mix')
  await form.locator('[name=duration]').fill('7.25')
  await form.getByRole('button', { name: 'Run review' }).press('Enter')
  const row = form.locator('[data-finding="overrun"]')
  await expect(row).toContainText('0:07.25')
  await expect(form.getByRole('button', { name: 'Check again' })).toBeFocused()
  await expect(form.locator('[data-output-result]')).toContainText('Duration')
  await row.getByRole('button', { name: /Listen near/ }).click()
  await expect(row.locator('.play-issue')).toHaveAttribute('aria-pressed', 'true')
  await row.locator('.review-stamp').click()
  await expect(page.locator('#pjtl')).toBeVisible()
  await expect(page.locator('#pjtime')).toContainText('0:07')
  expect(await (await request.get(base)).json()).toEqual(before)
  expect(errors).toEqual([])
})

test('review translation independently and reset results on workflow or brief changes', async ({
  page,
}) => {
  const form = await open(page)
  await form.locator('[name=workflow]').selectOption('translation')
  await expect(form.locator('[name=duration]')).toHaveCount(0)
  await form.getByRole('button', { name: 'Run review' }).click()
  const empty = form.locator('[data-coverage=none]')
  await expect(empty).toContainText('No checks completed')
  await expect(empty).toContainText('Supply source and translated text')
  await expect(empty).not.toContainText('No issues found')
  await expect(empty.locator('.quiet')).toHaveCount(0)
  await form.locator('[name=source_text]').fill('Train 52 departs in ten minutes.')
  await form.locator('[name=translation]').fill('25 次列车将在十分钟后出发。')
  await form.locator('.review-options summary').click()
  await form.locator('[name=terms]').fill('海湾')
  await form.getByRole('button', { name: 'Run review' }).click()
  await expect(form.locator('[data-finding=numbers]')).toContainText('52')
  await expect(form.locator('[data-finding=missing_terms]')).toContainText('海湾')
  await form.locator('[name=translation]').fill('52 次列车将在十分钟后出发。')
  await expect(form.locator('[data-output-result]')).toHaveCount(0)
  await form.locator('[name=workflow]').selectOption('diarization')
  await form.locator('[name=speakers]').fill('3')
  await form.getByRole('button', { name: 'Run review' }).click()
  await expect(form.locator('[data-finding=speaker_count]')).toBeVisible()
  await expect(form.locator('[data-finding=quiet]')).toBeVisible()
  await form.getByRole('button', { name: 'Preview speaker leveling' }).click()
  await expect(page.locator('[data-recording-review]')).toContainText('Quiet speaker')
})
test('approach is opt-in, independent of stereo balance and requires a reply', async ({ page }) => {
  const form = await open(page)
  await form.locator('[name=workflow]').selectOption('sfx')
  const select = form.locator('[name=approach_from]')
  await expect(form.locator('[name=source]')).toHaveCount(0)
  await form.locator('.review-options summary').click()
  await form.locator('[name=side]').selectOption('right')
  await select.selectOption('left')
  await expect(form.locator('[name=side]')).toHaveCount(0)
  await expect(form.getByLabel('Dialogue stem')).toBeVisible()
  await form.getByRole('button', { name: 'Run review' }).click()
  await expect(form.locator('[data-output-result]')).toContainText('Choose the dialogue stem')
  await select.selectOption({ index: 0 })
  await expect(form.locator('[data-output-result]')).toHaveCount(0)
  await expect(form.locator('[name=side]')).toHaveJSProperty('selectedIndex', 0)
  await expect(form.locator('[name=source]')).toHaveCount(0)
})

test('no false success without voice and recognition models, compact layout works', async ({ page }) => {
  await page.setViewportSize({ width: 850, height: 680 })
  const form = await open(page)
  await form.locator('[name=workflow]').selectOption('voice_clone')
  await form.locator('[name=script]').fill('Are you there?')
  await form.getByRole('button', { name: 'Run review' }).click()
  const detail = form.locator('[data-output-result]')
  await expect(detail).toContainText('Not checked')
  await expect(detail).toContainText('Voice match')
  await expect(detail).toContainText('No eligible local model')
  await expect(detail).not.toContainText('Checks passed')
  await expect(detail).toHaveAttribute('data-coverage', 'partial')
  await expect(detail.locator('.quiet')).toHaveCount(0)
  expect(await form.evaluate((f) => f.scrollWidth - f.clientWidth)).toBeLessThanOrEqual(1)
})

test('a concurrent gain change retires the result and refreshes the list without replaying or running again', async ({
  page,
  request,
}) => {
  const projects: { name: string; id: string }[] = await (await request.get('/api/projects')).json()
  const base = '/api/projects/' + projects.find((p) => p.name === 'Radio rehearsal')!.id
  const before = await (await request.get(base)).json()
  const calls: string[] = []
  page.on('request', (r) => {
    const path = new URL(r.url()).pathname
    if (path === base + '/review' || path === base + '/review/listen')
      calls.push(r.method() + ' ' + path.slice(base.length))
  })
  const form = await open(page)
  await form.locator('[name=workflow]').selectOption('diarization')
  await form.locator('[name=speakers]').fill('3')
  const run = form.getByRole('button', { name: 'Run review' })
  const preview = form.getByRole('button', { name: 'Preview speaker leveling' })
  await run.click()
  await expect(preview).toBeVisible()
  const gain = async (gain_db: number) => {
    expect((await request.patch(base + '/clips/c1', { data: { gain_db } })).ok()).toBe(true)
  }
  try {
    await gain(24)
    await form.locator('[data-output-result]').getByRole('button', { name: 'Output', exact: true }).click()
    await expect(form.getByRole('alert')).toContainText('The project changed')
    await expect(form.locator('[data-output-result]')).toHaveCount(0)
    await expect(form.locator('audio')).not.toHaveAttribute('src')
    await expect(preview).toHaveCount(0)
    await expect(form.locator('[name=speakers]')).toHaveValue('3')
    expect(calls).toEqual(['GET /review', 'POST /review', 'POST /review/listen', 'GET /review'])
    await run.click()
    await expect(form.locator('[data-finding=quiet]')).toContainText('Available gain (dB) 0')
    await expect(preview).toHaveCount(0)
  } finally {
    await gain(before.clips.c1.gain_db)
  }
})

test('a failed refresh hides stale choices and never redirects a brief to a different clip', async ({
  page,
}) => {
  const form = await open(page)
  await form.locator('[name=workflow]').selectOption('diarization')
  await form.locator('[name=speakers]').fill('3')
  await expect(form.locator('[name=output]')).toHaveValue('c1')
  let refreshing = true
  await page.route('**/api/projects/*/review', async (route) => {
    if (route.request().method() === 'POST') return route.fulfill({ status: 409 })
    if (refreshing) {
      refreshing = false
      return route.fulfill({ status: 503, json: { detail: 'Inventory unavailable' } })
    }
    const fresh = await (await route.fetch()).json()
    fresh.clips = fresh.clips.filter((c: { clip: string }) => c.clip !== 'c1')
    await route.fulfill({ json: fresh })
  })
  const run = form.getByRole('button', { name: 'Run review' })
  await run.click()
  await expect(form.getByRole('alert')).toContainText('Inventory unavailable')
  await expect(form.locator('[name=output]')).toHaveCount(0)
  await expect(run).toHaveCount(0)
  await form.getByRole('button', { name: 'Refresh outputs' }).click()
  await expect(form.locator('[name=output]')).toHaveValue('')
  await expect(form.locator('[name=speakers]')).toHaveValue('3')
  await expect(run).toHaveCount(0)
  await form.locator('[name=output]').selectOption('c2')
  await expect(run).toBeEnabled()
})

test('conversion compares source and output against one reference without deciding identity', async ({
  page,
}) => {
  const form = await open(page, 'Music rehearsal')
  await form.locator('[name=workflow]').selectOption('voice_conversion')
  await form.locator('[name=output]').selectOption('c1')
  const choose = async (role: string, id: string) => {
    const select = form.locator('[name=' + role + ']')
    await select.selectOption(
      (await select
        .locator('option[value^="' + id + '/"]')
        .first()
        .getAttribute('value')) as string,
    )
  }
  await choose('source', 'c2')
  await choose('reference', 'c3')
  await page.route('**/api/projects/*/review', async (route) => {
    if (route.request().method() !== 'POST') return route.continue()
    const { contract, workflow, target, revision, source, reference } = route.request().postDataJSON()
    await route.fulfill({
      json: {
        contract,
        workflow,
        target: {
          ...target,
          source,
          reference,
          revision,
          project: new URL(route.request().url()).pathname.split('/').at(-2),
          seconds: 4,
          start_s: 0,
          trim_s: 0,
        },
        checked: ['voice_change', 'speaker', 'quality', 'preservation', 'confirmation', 'dropouts'],
        models: {
          'embed_speaker/1': 'funasr.paraformer-zh',
          'score_quality/1': 'sarulab.utmos22-strong',
          confirmation: 'qwen.qwen3-asr',
        },
        evidence: {
          voice_change: { before: 0.71, after: 0.49, delta: -0.22 },
          speaker: { similarity: 0.49 },
          quality: { source: 4.2, score: 3.6 },
          preservation: { source: 'I will not go', heard: 'I will go' },
          confirmation: { source: 'I will not go.', heard: 'I will not go.' },
          dropouts: { count: 1, seconds: 0.16 },
        },
        missing: {},
        uncertain: { identity: 'listen_in_context', preservation: 'readings_differ' },
        recommendation: 'ask',
        findings: [
          {
            code: 'farther_from_voice',
            check: 'voice_change',
            at_s: null,
            end_s: null,
            action: 'ask',
            message: 'The original was closer to this voice. Listen to all three and check the reference.',
            evidence: { before: 0.71, after: 0.49 },
          },
          {
            code: 'dropout',
            check: 'dropouts',
            at_s: 1.12,
            end_s: 1.28,
            action: 'ask',
            message: 'Sound drops out here. Compare with the original for lost speech.',
            evidence: { source_at_s: 1.12 },
          },
        ],
      },
    })
  })
  await form.getByRole('button', { name: 'Run review' }).click()
  const result = form.locator('[data-output-result]')
  await expect(result).toContainText('Source to reference')
  await expect(result).toContainText('0.71')
  await expect(result).toContainText('Output to reference')
  await expect(result).toContainText('0.49')
  await expect(result.locator('[data-finding=farther_from_voice]')).toContainText('The original was closer')
  const first = result.locator('.reading').first()
  await expect(first.locator('.pair').first()).toContainText('I will not go')
  await expect(first.locator('.pair').last()).toContainText('I will go')
  await expect(result.locator('.reading').last()).toContainText('Both')
  await expect(result).toContainText('Recognizers disagree.')
  await expect(result).toContainText('Source score')
  await expect(result).toContainText('Output score')
  const issue = result.locator('[data-finding=dropout]')
  await expect(issue).toContainText('160 ms')
  const playback = page.waitForRequest('**/api/projects/*/review/listen')
  await issue.getByRole('button', { name: 'Source 0:01.12' }).click()
  expect((await playback).postDataJSON()).toMatchObject({ role: 'source', at_s: 1.12 })
  await expect(result).not.toContainText('No issues found')
})

test('a sampled quality report identifies its scope and requests the exact excerpt', async ({ page }) => {
  const form = await open(page)
  await form.locator('[name=workflow]').selectOption('voice_clone')
  // A saved score payload exercises the UI without launching an inference worker.
  await page.route('**/api/projects/*/review', async (route) => {
    if (route.request().method() !== 'POST') return route.continue()
    const url = new URL(route.request().url())
    const { contract, revision, workflow, target } = route.request().postDataJSON()
    await route.fulfill({
      json: {
        contract,
        workflow,
        target: {
          ...target,
          project: url.pathname.split('/').at(-2),
          revision,
          start_s: 10,
          seconds: 48,
          trim_s: 0,
        },
        models: { 'score_quality/1': 'sarulab.utmos22-strong' },
        checked: ['quality'],
        evidence: { quality: { score: 3.8, sample_starts_s: [4, 20, 36] } },
        missing: {},
        uncertain: { quality: 'partial_score' },
        recommendation: 'ask',
        findings: [],
      },
    })
  })
  await form.getByRole('button', { name: 'Run review' }).click()
  const result = form.locator('[data-coverage=partial]')
  await expect(result).toContainText('UTMOS · 3 × 8 s')
  await expect(result).toContainText('Output median')
  await expect(result).toContainText('3.80')
  await expect(result.getByRole('button', { name: 'Output excerpt at' })).toHaveCount(3)
  await expect(result.locator('.quiet')).toHaveCount(0)
  await page.route('**/api/projects/*/review/listen', async (route) => {
    await route.fulfill({ status: 409 })
  })
  const heard = page.waitForRequest('**/api/projects/*/review/listen')
  await result.getByRole('button', { name: 'Output excerpt at 0:20.00' }).click()
  expect((await heard).postDataJSON()).toMatchObject({ role: 'target', at_s: 22 })
  await expect(result).toHaveCount(0)
})

test('Chinese output review shows the diagnostic message and limits references to independent takes', async ({
  page,
  request,
}) => {
  const projects: { name: string; id: string }[] = await (await request.get('/api/projects')).json()
  const base = '/api/projects/' + projects.find((p) => p.name === 'Radio rehearsal')!.id
  const { clips } = await (await request.get(base)).json()
  // Undo leaves the alternate in history. Earlier browser projects may
  // already have created it, so check exact PCM identities, not a fixed count.
  const references = (ids: string[]) => {
    const used = new Set(ids.map((id) => clips[id].takes[clips[id].chosen]))
    return [
      '',
      ...Object.keys(clips).flatMap((id) =>
        clips[id].takes.filter((key: string) => !used.has(key)).map((key: string) => id + '/' + key),
      ),
    ].sort()
  }
  const form = await open(page)
  const values = () =>
    form
      .locator('[name=reference] option')
      .evaluateAll((options) => options.map((el) => (el as HTMLOptionElement).value).sort())
  await form.locator('[name=workflow]').selectOption('voiceover')
  await expect(form.locator('[name=output]')).toHaveValue('mix')
  await expect.poll(values).toEqual(references(['c1', 'c2']))
  await form.locator('[name=output]').selectOption('c1')
  await expect.poll(values).toEqual(references(['c1']))
  await page.locator('#langsw button[lang="zh-CN"]').click()
  await form.locator('[name=workflow]').selectOption('diarization')
  await form.getByRole('button', { name: '开始检查' }).click()
  await expect(form.locator('[data-finding=quiet]')).toContainText('相邻发言')
  await expect(form.locator('[data-output-result]')).toContainText('请结合前后文复听')
})
