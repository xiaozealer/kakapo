import { expect, test, type Page } from '@playwright/test'

const panel = '#assistant-panel'
const palette = 'dialog.palette'
const open = async (page: Page) => {
  await page.goto('/')
  await page.locator('#projlist .pj-item').filter({ hasText: 'Music rehearsal' }).click()
  await page.locator('#pjtl [data-cid=c3]').click()
  await expect(page.locator('#pjc-name')).toHaveValue('Rain')
}
const select = async (page: Page, text: string) => {
  await page.locator(palette + ' [role=combobox]').fill(text)
  const option = page.locator('#commands [role=option]').filter({ hasText: text }).first()
  await expect(option).toBeVisible()
  await option.click()
}

test.beforeEach(({ page }) => {
  page.on('pageerror', (error) => {
    throw error
  })
})

test('a host extension and two-step edit share real audio, Apply and Undo through both palettes', async ({
  page,
  request,
}) => {
  await open(page)
  const projects: { id: string; name: string }[] = await (await request.get('/api/projects')).json()
  const base = '/api/projects/' + projects.find((p) => p.name === 'Music rehearsal')!.id
  const clips = async () => (await (await request.get(base)).json()).clips
  const old = await clips()
  let prompts = 0
  page.on('request', (r) => {
    if (r.url().endsWith('/api/assistant')) prompts++
  })
  await page.keyboard.press('Control+k')
  await select(page, 'Pan by percentage')
  await expect(page.locator(palette)).toContainText('Rain')
  const submit = page.getByRole('button', { name: 'Preview in Studio' })
  await expect(submit).toBeDisabled()
  await page.getByLabel('Amount *').fill('125')
  await expect(submit).toBeDisabled()
  await page.getByLabel('Amount *').fill('38')
  await submit.click()
  const apply = page.locator(panel + ' .assistant-actions .primary')
  const undo = page.locator(panel).getByRole('button', { name: 'Undo', exact: true })
  try {
    await expect(apply).toBeVisible()
    expect(await clips()).toEqual(old)
    const audio = page.locator(panel + ' audio')
    await expect(audio).toHaveCount(2)
    const urls = await audio.evaluateAll((nodes) => nodes.map((n) => (n as HTMLAudioElement).src))
    const [a, b] = await Promise.all(urls.map(async (url) => (await request.get(url)).body()))
    expect(a.toString('ascii', 0, 4)).toBe('RIFF')
    expect(b.toString('ascii', 0, 4)).toBe('RIFF')
    expect(a.equals(b)).toBe(false)
    await apply.click()
    await expect(undo).toBeVisible()
    expect(await clips()).toEqual({ ...old, c3: { ...old.c3, pan: 0.38 } })
    await undo.click()
    await expect(undo).toHaveCount(0)
    await expect.poll(clips).toEqual(old)
    await page.locator(panel + ' textarea').fill('留着这条草稿')
    await page.getByRole('button', { name: 'Studio Actions', exact: true }).click()
    await select(page, 'Edit clip')
    await page.locator(palette).getByLabel('Pan', { exact: true }).fill('0.4')
    await page.getByLabel('Add step', { exact: true }).selectOption('timeline_clip')
    await page
      .locator(palette + ' .fields')
      .nth(1)
      .getByLabel('Level (dB)')
      .fill('-5')
    await submit.click()
    await expect(apply).toBeVisible()
    await expect(page.locator(panel + ' textarea')).toHaveValue('留着这条草稿')
    expect(await clips()).toEqual(old)
    await apply.click()
    await expect(undo).toBeVisible()
    expect(await clips()).toEqual({ ...old, c3: { ...old.c3, pan: 0.4, gain_db: -5 } })
    await undo.click()
    await expect.poll(clips).toEqual(old)
    expect(prompts).toBe(0)
  } finally {
    await request.patch(base + '/clips/c3', {
      data: { pan: old.c3.pan ?? 0, gain_db: old.c3.gain_db ?? 0 },
    })
  }
})

test('a pending external proposal belongs to the selection and has no authority to commit', async ({
  page,
  request,
}) => {
  await open(page)
  const projects: { id: string; name: string }[] = await (await request.get('/api/projects')).json()
  const project = projects.find((p) => p.name === 'Music rehearsal')!.id
  const original = (await (await request.get('/api/projects/' + project)).json()).clips
  const context = { workspace: 'timeline', project, clip: 'c3' }
  const body = {
    context,
    external: true,
    steps: [{ op: 'percent_balance', amount: 39 }],
    message: '把环境声稍微放在右边',
  }
  const send = async () => {
    const result = await request.post('/api/actions/preview', { data: body })
    await expect(result).toBeOK()
    const receipt = await result.json()
    expect(Object.keys(receipt).sort()).toEqual(['expires_in', 'id', 'status'])
  }
  await send()
  await page.locator('#pjtl [data-cid=c2]').click()
  const launch = () =>
    page.evaluate(
      () => !window.dispatchEvent(new CustomEvent('studio:actions', { detail: {}, cancelable: true })),
    )
  expect(await launch()).toBe(true)
  await expect(page.locator('#commands')).toContainText('Pan by percentage')
  await expect(page.locator('#commands')).not.toContainText('External proposal')
  await page.keyboard.press('Escape')
  await page.locator('#pjtl [data-cid=c3]').click()
  expect(await launch()).toBe(true)
  await select(page, 'External proposal')
  await expect(page.locator(palette)).toContainText(body.message)
  await expect(page.locator(palette)).toContainText('39')
  await page.locator(palette).getByText('Dismiss').click()
  await expect(page.locator('#commands')).not.toContainText('External proposal')
  await page.keyboard.press('Escape')
  await send()
  expect(await launch()).toBe(true)
  await select(page, 'External proposal')
  await page.getByRole('button', { name: 'Preview in Studio' }).click()
  await expect(page.locator(panel + ' .assistant-actions .primary')).toBeVisible()
  await expect(page.locator(panel + ' audio')).toHaveCount(2)
  await page.locator('#pjtl [data-cid=c1]').click()
  await expect(page.locator(panel + ' .assistant-actions .primary')).toHaveCount(0)
  const clips = (await (await request.get('/api/projects/' + project)).json()).clips
  expect(clips).toEqual(original)
})

declare const PJ: { t: number; sel: string }

test('seek changes playback only and a pending command cannot follow the user to a new clip', async ({
  page,
  request,
}) => {
  await open(page)
  const snapshot = async () => {
    const projects: { id: string; name: string }[] = await (await request.get('/api/projects')).json()
    return (
      await (
        await request.get('/api/projects/' + projects.find((p) => p.name === 'Music rehearsal')!.id)
      ).json()
    ).clips
  }
  const before = await snapshot()
  const seek = async (seconds: string) => {
    await page.keyboard.press('Control+k')
    await select(page, 'Seek project playhead')
    await page.locator(palette).getByLabel('Seconds', { exact: true }).fill(seconds)
    await page.locator(palette).getByRole('button', { name: 'Preview in Studio' }).click()
    const action = page.locator(panel).getByRole('button', { name: 'Seek to ' + seconds + ' s' })
    await expect(action).toBeVisible()
    return action
  }
  const first = await seek('0.65')
  await first.click()
  await expect.poll(() => page.evaluate(() => [PJ.t, PJ.sel])).toEqual([0.65, 'c3'])
  const old = await seek('0.45')
  await page.locator('#pjtl [data-cid=c2]').click()
  await expect(old).toHaveCount(0)
  expect(await snapshot()).toEqual(before)
})

test('a chained output needs its source even when the visible fields are valid', async ({ page }) => {
  // Simulate a host that contributes a chained action with no bound input.
  await page.route('**/api/actions/list', async (route) => {
    const response = await route.fetch()
    const json = await response.json()
    json.actions.push({
      id: 'post_filter',
      label: 'Finish recording',
      mode: 'chain',
      requires_previous: true,
      next: [],
      scope: 'clip',
      group: 'timeline',
      description: 'Filter the preceding result.',
      parameters: { properties: {} },
    })
    await route.fulfill({ response, json })
  })
  await open(page)
  await page.keyboard.press('Control+k')
  await select(page, 'Finish recording')
  await expect(page.locator(palette)).toContainText('Start with a compatible action')
  await expect(page.getByRole('button', { name: 'Preview in Studio' })).toBeDisabled()
})
