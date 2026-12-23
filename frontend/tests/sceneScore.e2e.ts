import { expect, test, type APIRequestContext, type Page } from '@playwright/test'

async function scene(request: APIRequestContext, page: Page, run: (url: string) => Promise<void>) {
  const projects: { id: string; name: string }[] = await (await request.get('/api/projects')).json()
  const source = '/api/projects/' + projects.find((p) => p.name === 'Music rehearsal')!.id
  const clip = (await (await request.get(source)).json()).clips.c1
  const buffer = await (await request.get('/api/artifacts/' + clip.takes[clip.chosen] + '/audio')).body()
  const name = 'Railway practice scene'
  const result = await request.post('/api/projects', { data: { name } })
  const id = (await result.json()).id
  const base = '/api/projects/' + id
  try {
    const track = await (
      await request.post(base + '/tracks', { data: { name: 'Actors', layout: 'flow' } })
    ).json()
    for (let i = 1; i <= 5; i++) {
      const imported = await request.post(base + '/import', {
        multipart: { file: { name: 'Take ' + i + '.wav', mimeType: 'audio/wav', buffer }, track: track.id },
      })
      expect(imported.ok()).toBe(true)
    }
    await page.goto('/')
    await page.locator('#projlist .pj-item[data-pid="' + id + '"]').click()
    await page.getByRole('button', { name: 'Score scene' }).click()
    await run(base)
  } finally {
    await request.delete(base)
  }
}

test('a local Director reading is optional and only an accepted arc invalidates the audition', async ({
  page,
  request,
}) => {
  let revision = ''
  let requests = 0
  let suggestion: string | null = 'grief'
  await page.route('**/cinematic', async (route) => {
    const response = await route.fetch()
    const choices = await response.json()
    revision = choices.revision
    await route.fulfill({ json: { ...choices, can_direct: true } })
  })
  await page.route('**/cinematic/direction', async (route) => {
    expect(route.request().postDataJSON()).toEqual({ revision })
    requests++
    await route.fulfill({ json: { suggestion } })
  })
  await scene(request, page, async (url) => {
    const before = await (await request.get(url)).json()
    const dialog = page.getByRole('dialog', { name: 'Score scene' })
    const ask = dialog.getByRole('button', { name: 'Ask Director' })
    const arc = dialog.getByLabel('Emotional arc')
    const rest = dialog.getByLabel('Drop music under')
    await arc.selectOption('tension')
    await rest.selectOption('c3')
    await dialog.getByRole('button', { name: 'Preview score' }).click()
    const mix = dialog.getByLabel('Scored mix')
    await expect(mix).toBeVisible()
    expect(requests).toBe(0)
    await ask.click()
    await expect(dialog.getByText('Director’s pick', { exact: false })).toBeVisible()
    await expect(arc).toHaveValue('tension')
    await expect(mix).toBeVisible()
    await dialog.getByRole('button', { name: 'Use Grief' }).click()
    await expect(arc).toHaveValue('grief')
    await expect(rest).toHaveValue('c3')
    await expect(mix).toHaveCount(0)
    await dialog.getByRole('button', { name: 'Close' }).click()
    suggestion = null
    await page.getByRole('button', { name: 'Score scene' }).click()
    await ask.click()
    await expect(dialog.getByText('No clear mood.', { exact: false })).toBeVisible()
    await expect(arc).not.toHaveValue('grief')
    expect(requests).toBe(2)
    expect(await (await request.get(url)).json()).toEqual(before)
  })
})

test('audition a music break, compare from the same playhead, save editable tracks and undo', async ({
  page,
  request,
}) => {
  await scene(request, page, async (url) => {
    const load = async () => (await request.get(url)).json()
    const before = await load()
    const dialog = page.getByRole('dialog', { name: 'Score scene' })
    await expect(dialog.getByLabel('Balance dialogue levels for music')).not.toBeChecked()
    await dialog.getByLabel('Emotional arc').selectOption('tension')
    await dialog.getByLabel('Setting').selectOption('bridge')
    await dialog.getByLabel('Drop music under').selectOption('c3')
    await dialog.getByLabel('Sound effect').selectOption('bell')
    await dialog.getByRole('button', { name: 'Preview score' }).click()
    const save = dialog.getByRole('button', { name: 'Add tracks' })
    await expect(save).toBeDisabled()
    await expect(dialog.getByRole('button', { name: /Music out/ })).toBeVisible()
    await dialog.getByRole('button', { name: /Bell/ }).click()
    await expect(save).toBeEnabled()
    await dialog.getByRole('button', { name: /Music out/ }).click()
    const active = dialog.locator('audio:visible')
    await expect.poll(() => active.evaluate((a: HTMLAudioElement) => a.currentTime)).toBeGreaterThan(2)
    await dialog.getByRole('button', { name: 'A · Current' }).click()
    await expect(active).toHaveAccessibleName('Current mix')
    await expect
      .poll(() => active.evaluate((a: HTMLAudioElement) => !a.paused && a.currentTime > 2))
      .toBe(true)
    expect(await load()).toEqual(before)
    await save.click()
    await expect(dialog.getByText('Added editable tracks', { exact: false })).toBeVisible()
    const updated = await load()
    expect(updated.tracks.length).toBe(4)
    expect(updated.clips.c1).toEqual(before.clips.c1)
    await dialog.getByRole('button', { name: 'Close' }).click()
    await page.getByRole('button', { name: 'Score scene' }).click()
    await dialog.getByRole('button', { name: 'Undo score' }).click()
    await expect(dialog.getByRole('button', { name: 'Preview score' })).toBeVisible()
    expect((await load()).tracks).toEqual(before.tracks)
  })
})

test('changing the cue discards the audition and external edits stale the preview', async ({
  page,
  request,
}) => {
  await scene(request, page, async (url) => {
    const dialog = page.getByRole('dialog', { name: 'Score scene' })
    const preview = dialog.getByRole('button', { name: 'Preview score' })
    await preview.click()
    await expect(dialog.locator('audio')).toHaveCount(2)
    await dialog.getByLabel('Sound effect').selectOption('radio')
    await expect(dialog.locator('audio')).toHaveCount(0)
    await preview.click()
    await dialog.getByRole('button', { name: /Radio/ }).click()
    const response = await request.patch(url + '/clips/c2', { data: { gain_db: -3 } })
    expect(response.ok()).toBe(true)
    await dialog.getByRole('button', { name: 'Add tracks' }).click()
    await expect(dialog.getByRole('alert')).toContainText('project changed')
    expect((await (await request.get(url)).json()).tracks).toHaveLength(1)
  })
})

test('Chinese cue controls allow an effect under a music break without writing audio', async ({
  page,
  request,
}) => {
  await scene(request, page, async (url) => {
    const before = await (await request.get(url)).json()
    await page.keyboard.press('Escape')
    await page.locator('#langsw button[lang="zh-CN"]').click()
    await page.getByRole('button', { name: '场景配乐' }).click()
    const dialog = page.getByRole('dialog', { name: '场景配乐' })
    await dialog.getByLabel('停止配乐的台词').selectOption('c1')
    await dialog.getByRole('combobox', { name: '音效', exact: true }).selectOption('whistle')
    await expect(dialog).toContainText('配乐停顿时仍会播放音效。')
    await expect(dialog.getByRole('button', { name: '预听配乐' })).toBeEnabled()
    const timing = dialog.getByRole('checkbox', { name: '使用本地语音识别对齐音效' })
    await expect(timing).not.toBeChecked()
    await timing.check()
    const pending = page.waitForRequest('**/cinematic/preview')
    await dialog.getByRole('button', { name: '预听配乐' }).click()
    expect((await pending).postDataJSON()).toMatchObject({ align: true, anchor: 'c1', clear: 'c1' })
    await expect(dialog.getByRole('button', { name: /汽笛/ })).toBeVisible()
    await expect(dialog).toContainText('音效位置为估算值')
    await expect(dialog.getByRole('button', { name: /添加音轨/ })).toBeDisabled()
    expect(await (await request.get(url)).json()).toEqual(before)
  })
})

test('Studio Actions requires the scored audition before applying and undoing a scene', async ({
  page,
  request,
}) => {
  await scene(request, page, async (url) => {
    await page.keyboard.press('Escape')
    const load = async () => (await request.get(url)).json()
    const before = await load()
    await page.keyboard.press('Control+k')
    const palette = page.locator('dialog.palette')
    await palette.getByRole('combobox').fill('score_scene')
    await palette.getByRole('option').filter({ hasText: 'Score scene' }).click()
    await palette.getByLabel('Mood', { exact: true }).selectOption('tension')
    await palette.getByLabel('Setting', { exact: true }).selectOption('bridge')
    await palette.getByLabel('Music Break Line', { exact: true }).fill('3')
    await palette.getByRole('button', { name: 'Preview in Studio' }).click()
    const panel = page.locator('#assistant-panel')
    await panel.getByRole('button', { name: 'Render preview', exact: true }).click()
    const apply = panel.getByRole('button', { name: 'Apply score', exact: true })
    await expect(apply).toBeDisabled({ timeout: 15000 })
    const players = panel.locator('.take-audio')
    await expect(players).toHaveCount(2)
    await players
      .first()
      .getByRole('button', { name: /Play.*Current/ })
      .click()
    await expect
      .poll(() =>
        players
          .first()
          .locator('audio')
          .evaluate((a: HTMLAudioElement) => a.currentTime),
      )
      .toBeGreaterThan(0)
    await expect(apply).toBeDisabled()
    await players
      .last()
      .getByRole('button', { name: /Play.*Scored/ })
      .click()
    await expect(apply).toBeEnabled()
    expect(await load()).toEqual(before)
    await apply.click()
    const undo = panel.getByRole('button', { name: 'Undo', exact: true })
    await expect(undo).toBeVisible()
    const after = await load()
    expect(after.tracks.length).toBeGreaterThan(before.tracks.length)
    expect(after.clips.c1).toEqual(before.clips.c1)
    // The pending state also hides Undo. Wait for the server to commit the restoration.
    const undone = page.waitForResponse(
      (r) => r.url().endsWith('/api/assistant/undo') && r.request().method() === 'POST',
    )
    await undo.click()
    expect((await undone).ok()).toBe(true)
    await expect(undo).toHaveCount(0)
    const restored = await load()
    expect(restored.tracks).toEqual(before.tracks)
    expect(restored.clips).toEqual(before.clips)
  })
})
