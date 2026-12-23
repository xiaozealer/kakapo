import { expect, test, type APIRequestContext, type Page } from '@playwright/test'

async function radio(request: APIRequestContext) {
  const projects: { id: string; name: string }[] = await (await request.get('/api/projects')).json()
  const base = '/api/projects/' + projects.find((p) => p.name === 'Radio rehearsal')!.id
  const load = async () => (await request.get(base)).json()
  return { base, load }
}

async function open(page: Page, name = 'Radio rehearsal') {
  await page.goto('/')
  await page.locator('#projlist .pj-item').filter({ hasText: name }).click()
  await page.locator('#projview [data-workspace=review]').click()
  const panel = page.locator('[data-recording-review]')
  await expect(panel).toBeVisible()
  return panel
}

test('preview the guest in context, save a new take and undo after returning to review', async ({
  page,
  request,
}) => {
  const { load } = await radio(request)
  const before = await load()
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  const reads: string[] = []
  page.on('request', (r) => {
    if (r.url().endsWith('/review/inspect')) reads.push(r.postDataJSON().take)
  })
  const panel = await open(page)
  await expect(panel.getByRole('heading', { name: /Quiet speaker · Guest/ })).toBeVisible()
  await expect(panel).toContainText('Locked track')
  await expect(panel).toContainText('9.7 dB below Host')
  await expect(panel).toContainText('0.20 s')
  await expect(panel.locator('[data-passage]')).toHaveCount(2)
  await expect(panel.locator('[data-passage="0"]')).toContainText('No. I think that happened yesterday.')
  await expect(panel.locator('[data-passage="1"]')).toContainText('Just before the evening edition.')
  expect(reads).toEqual([before.clips.c1.takes[before.clips.c1.chosen]])
  const save = panel.getByRole('button', { name: 'Use take B' })
  await expect(save).toBeDisabled()
  const playA = panel.getByRole('button', { name: 'Play · Take A' })
  const playB = panel.getByRole('button', { name: 'Play · Take B' })
  await playA.click()
  await expect(panel.getByRole('button', { name: 'Pause · Take A' })).toBeVisible()
  await expect(save).toBeDisabled()
  await playB.click()
  await expect(playA).toBeVisible()
  await expect(save).toBeEnabled()
  await panel.getByRole('button', { name: 'This passage' }).click()
  await expect(save).toBeDisabled()
  await expect(panel).toContainText('Adjust 2.1 s')
  await playB.click()
  await expect(save).toBeEnabled()
  await panel.locator('[data-passage="1"]').click()
  await expect(save).toBeDisabled()
  await expect(panel).toContainText('Adjust 2.9 s')
  await panel.getByRole('button', { name: 'Show on timeline' }).click()
  await expect(panel).toHaveCount(0)
  await expect(page.locator('#pjtime')).toContainText('0:06.6')
  await page.locator('#projview [data-workspace=review]').click()
  await panel.getByRole('button', { name: 'Keep take A' }).click()
  await expect(panel.locator('.auditions')).toHaveCount(0)
  expect((await load()).clips).toEqual(before.clips)
  await panel.getByRole('button', { name: 'Reopen finding' }).click()
  await expect(save).toBeDisabled()
  await playB.click()
  await save.click()
  await expect(panel).toContainText('New take saved.')
  const after = await load()
  const source = before.clips.c1.takes[before.clips.c1.chosen]
  const changed = after.clips.c1.takes[after.clips.c1.chosen]
  expect(changed).not.toBe(source)
  expect(after.clips.c1.checks.transcript.take).toBe(changed)
  expect(after.clips.c2).toEqual(before.clips.c2)
  await page.locator('#projview [data-workspace=timeline]').click()
  await expect(panel).toHaveCount(0)
  await page.locator('#projview [data-workspace=review]').click()
  await panel.getByRole('button', { name: 'Undo level change' }).click()
  await expect(panel).toContainText('Original restored.')
  const restored = await load()
  expect(restored.clips.c1.takes[restored.clips.c1.chosen]).toBe(source)
  expect(restored.clips.c1.checks.transcript).toEqual(before.clips.c1.checks.transcript)
  await expect(panel.getByRole('alert')).toHaveCount(0)
  expect(errors).toEqual([])
})

test('a concurrent clip edit invalidates the audition without publishing a take', async ({
  page,
  request,
}) => {
  const { base, load } = await radio(request)
  const before = await load()
  const panel = await open(page)
  await panel.getByRole('button', { name: 'Play · Take B' }).click()
  const update = async (gain: number) => {
    const result = await request.patch(base + '/clips/c1', { data: { gain_db: gain } })
    expect(result.ok()).toBe(true)
  }
  try {
    await update(-1)
    await panel.getByRole('button', { name: 'Use take B' }).click()
    await expect(panel.getByRole('alert')).toContainText('The recording changed')
    expect((await load()).clips.c1.takes).toEqual(before.clips.c1.takes)
    await panel.getByRole('button', { name: 'Check again' }).click()
    await expect(panel.getByRole('alert')).toHaveCount(0)
    await expect(panel.getByRole('button', { name: 'Use take B' })).toBeDisabled()
  } finally {
    await update(before.clips.c1.gain_db)
  }
})

test('a flat interview gets a signal check without auto-starting a model', async ({ page, request }) => {
  const { load } = await radio(request)
  const clip = (await load()).clips.c1
  const buffer = await (await request.get('/api/artifacts/' + clip.takes[clip.chosen] + '/audio')).body()
  const name = 'Unlabelled conversation'
  const result = await request.post('/api/projects', { data: { name } })
  const base = '/api/projects/' + (await result.json()).id
  try {
    const response = await request.post(base + '/import', {
      multipart: { file: { name: 'room.wav', mimeType: 'audio/wav', buffer } },
    })
    expect(response.ok()).toBe(true)
    const checks: boolean[] = []
    page.on('request', (r) => {
      if (r.url().endsWith('/review/inspect')) checks.push(r.postDataJSON().identify)
    })
    const panel = await open(page, name)
    await expect(panel).toContainText('Speaker levels have not been compared.')
    expect(checks).toEqual([false])
    await panel.getByRole('button', { name: 'Identify speakers' }).click()
    await expect(panel).toContainText('No available local speaker model')
    expect(checks).toEqual([false, true])
    await expect(panel.getByRole('button', { name: 'Use take B' })).toHaveCount(0)
  } finally {
    await request.delete(base)
  }
})
