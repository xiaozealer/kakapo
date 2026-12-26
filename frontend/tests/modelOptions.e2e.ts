import { expect, test, type Locator } from '@playwright/test'

// A clipped control can still pass toBeVisible() and accept a scripted click.
async function expectUnclipped(control: Locator) {
  await control.scrollIntoViewIfNeeded()
  await expect(control).toBeInViewport({ ratio: 0.95 })
}

test('model controls follow the selected provider, preserve typed choices and isolate project overrides', async ({
  page,
  request,
}) => {
  const projects: { id: string; name: string }[] = await (await request.get('/api/projects')).json()
  const project = projects.find((p) => p.name === 'Music rehearsal')!.id
  const model = 'openbmb.voxcpm2'
  const op = 'speak/1'
  const profile = {
    model,
    op,
    name: 'Synth',
    schema: {
      type: 'object',
      properties: {
        tempo: { type: 'number', default: 1, minimum: 0.5, maximum: 2, step: 0.1, label: { en: 'Tempo' } },
        contrast: { enum: ['auto', true, false], default: 'auto', label: { en: 'Contrast' } },
        extra: { type: 'integer', minimum: 0, advanced: true, label: { en: 'Extra steps' } },
      },
    },
    defaults: {},
    project: {},
    presets: { Gentle: { tempo: 0.8 } } as Record<string, object>,
  }
  const other = {
    ...profile,
    model: '/models/folder',
    op: 'chat/1',
    name: 'Reader',
    schema: { properties: { context: { type: 'integer', label: { en: 'Token budget' } } } },
  }
  const posts: unknown[] = []
  let fail = true
  await page.route('**/api/model-options**', async (route) => {
    if (route.request().method() === 'POST') {
      const body = route.request().postDataJSON()
      posts.push(body)
      if (fail) {
        fail = false
        return route.fulfill({ status: 400, json: { detail: 'Rejected' } })
      }
      if (body.scope === 'preset') profile.presets[body.preset] = body.values
      else if (body.scope === 'defaults') profile.defaults = body.values ?? {}
      else profile.project = body.values ?? {}
    } else expect(new URL(route.request().url()).searchParams.get('project')).toBe(project)
    await route.fulfill({ json: { profiles: [other, profile] } })
  })
  await page.goto('/')
  await page.locator('#projlist .pj-item').filter({ hasText: 'Music rehearsal' }).click()
  await expect(page.locator('#pjname')).toHaveValue('Music rehearsal')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  await page
    .locator('[data-plugin="' + model + '"]')
    .getByRole('button', { name: 'Model settings' })
    .click()
  const panel = page.locator('#setupsheet .model-options')
  const submit = panel.getByRole('button', { name: 'Save settings' })
  await expectUnclipped(panel.getByLabel('Model and operation'))
  await expectUnclipped(panel.getByLabel('Settings scope'))
  await expectUnclipped(panel.getByLabel('Load preset…'))
  await expectUnclipped(submit)
  await expect(panel.getByLabel('Tempo', { exact: true })).toHaveAttribute('placeholder', '1')
  await panel.getByLabel('Contrast', { exact: true }).selectOption({ label: 'Off' })
  await panel.getByText('Advanced', { exact: true }).click()
  await panel.getByLabel('Extra steps', { exact: true }).fill('0')
  await submit.click()
  await expect(panel.getByRole('alert')).toHaveText('Rejected')
  await submit.click()
  await expect(submit).toBeDisabled()
  expect(posts[1]).toEqual({ model, op, project, scope: 'defaults', values: { contrast: false, extra: 0 } })
  await panel.getByRole('button', { name: 'Save as preset…' }).click()
  await expectUnclipped(panel.getByLabel('New preset name'))
  await panel.getByLabel('New preset name').fill('原声')
  await panel.getByRole('button', { name: 'Save preset' }).click()
  await expect(panel.getByLabel('Load preset…')).toHaveValue('原声')
  expect(posts[2]).toMatchObject({ preset: '原声', scope: 'preset', values: { contrast: false, extra: 0 } })
  await panel.getByLabel('Settings scope').selectOption('project')
  await expect(panel.getByLabel('Contrast', { exact: true }).locator('option:checked')).toHaveText('Off')
  await panel.getByLabel('Load preset…').selectOption('Gentle')
  await submit.click()
  await expect(submit).toBeDisabled()
  expect(posts[3]).toEqual({ model, op, project, scope: 'project', values: { tempo: 0.8 } })
  await panel.getByRole('button', { name: 'Clear overrides' }).click()
  await submit.click()
  await expect(submit).toBeDisabled()
  expect(posts[4]).toEqual({ model, op, project, scope: 'project', values: null })
  await panel.getByLabel('Model and operation').selectOption({ index: 0 })
  await expect(panel.getByLabel('Settings scope')).toHaveCount(0)
  await expect(panel.getByLabel('Token budget', { exact: true })).toHaveAttribute(
    'placeholder',
    'Automatic',
  )
})

test('the registry persists per-operation defaults and restores them without loading model weights', async ({
  page,
  request,
}) => {
  const model = 'openbmb.voxcpm2'
  const read = async () => {
    const response = await request.get('/api/model-options')
    expect(response.ok()).toBe(true)
    const { profiles } = await response.json()
    return profiles.filter((p: { model: string }) => p.model === model)
  }
  const original = await read()
  expect(original).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ op: 'speak/1' }),
      expect.objectContaining({ op: 'design_voice/1' }),
    ]),
  )
  await page.goto('/')
  const openModels = page.locator('#studio-shortcuts').getByText('Models')
  const row = page.locator('#setupsheet [data-plugin="' + model + '"]')
  const panel = page.locator('#setupsheet .model-options')
  const save = panel.getByRole('button', { name: 'Save settings' })
  const steps = panel.getByLabel('Steps', { exact: true })
  const open = async () => {
    await openModels.click()
    await row.getByRole('button', { name: 'Model settings' }).click()
    await panel.getByLabel('Model and operation').selectOption(JSON.stringify([model, 'speak/1']))
  }
  await open()
  await steps.fill('17')
  await page.locator('#settings-nav [data-section=library]').click()
  await expect(row.getByRole('button', { name: 'Model settings' })).toBeDisabled()
  page.once('dialog', (dialog) => dialog.dismiss())
  await page.locator('#setupdone').click()
  await expect(steps).toBeVisible()
  await expect(steps).toHaveValue('17')
  await save.click()
  await expect(panel.getByRole('status')).toHaveText('Saved')
  const after = await read()
  expect(after.find((p: { op: string }) => p.op === 'speak/1').defaults).toEqual({ steps: 17 })
  expect(after.find((p: { op: string }) => p.op === 'design_voice/1').defaults).toEqual({})
  await page.keyboard.press('Escape')
  await open()
  await expect(steps).toHaveValue('17')
  await panel.getByRole('button', { name: 'Restore defaults' }).click()
  await save.click()
  await expect(panel.getByRole('status')).toHaveText('Saved')
  expect(await read()).toEqual(original)
})

test('AI agent reasoning follows the active chat schema and shares model defaults with settings', async ({
  page,
  request,
}) => {
  const original = await (await request.get('/api/models')).json()
  const [base, agent, simple] = ['/models/Base', '/other/Agent', '/models/Thinker']
  const options = [base, agent, simple].map((id) => ({ id, label: id.split('/').pop(), kind: 'folder' }))
  let current = base
  const models = () => ({
    ...original,
    llm: { current: base, options },
    assistant: { current, options, follows: current === base },
  })
  const profile = (model: string, levels: string[]) => ({
    model,
    name: model.split('/').pop(),
    op: 'chat/1',
    sources: { temperature: 'runtime', reasoning_effort: 'template' },
    schema: {
      properties: {
        reasoning_effort: {
          type: 'string',
          enum: levels,
          default: levels[0],
          label: { en: 'Reasoning effort' },
        },
        temperature: { type: 'number', minimum: 0, maximum: 2, step: 0.1, label: { en: 'Temperature' } },
      },
    },
    defaults: { temperature: 0.4 },
    project: {},
    presets: {},
  })
  const full = profile(agent, ['low', 'off', 'high', 'xhigh'])
  const profiles = [full, profile(simple, ['off', 'on'])]
  const posts: unknown[] = []
  await page.route('**/api/models', (route) => route.fulfill({ json: models() }))
  await page.route('**/api/model', (route) => {
    current = route.request().postDataJSON().assistant || base
    return route.fulfill({ json: models() })
  })
  await page.route('**/api/model-options**', (route) => {
    if (route.request().method() === 'POST') {
      const body = route.request().postDataJSON()
      posts.push(body)
      if (posts.length === 1) return route.fulfill({ status: 400, json: { detail: 'Rejected' } })
      full.defaults = body.values
    }
    return route.fulfill({ json: { profiles } })
  })
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  const nav = page.locator('#settings-nav')
  await nav.locator('[data-section=ai]').click()
  const picker = page.locator('#assistant-model')
  const level = page.getByRole('combobox', { name: 'Reasoning', exact: true })
  await expect(picker).toHaveValue('')
  await expect(level).toHaveCount(0)
  await picker.selectOption(agent)
  await expect(level).toHaveValue('low')
  await expect(level.locator('option')).toHaveText(['Low', 'Off', 'High', 'Extra high'])
  await level.selectOption('xhigh')
  await expect(page.locator('#setupsheet').getByRole('alert')).toHaveText('Rejected')
  await expect(level).toHaveValue('low')
  await level.selectOption('high')
  await expect(level).toHaveValue('high')
  expect(posts[1]).toMatchObject({
    model: agent,
    op: 'chat/1',
    scope: 'defaults',
    values: { temperature: 0.4, reasoning_effort: 'high' },
  })
  const panel = page.locator('#setupsheet .model-options')
  await page.getByRole('button', { name: 'AI agent · Model settings' }).click()
  await expect(panel.getByText('· Model template', { exact: true })).toBeVisible()
  await expect(panel.getByText('· Local runtime', { exact: true })).toBeVisible()
  const effort = panel.getByLabel('Reasoning effort', { exact: true })
  await expect(effort.locator('option:checked')).toHaveText('High')
  await effort.selectOption({ label: 'Off' })
  await nav.locator('[data-section=ai]').click()
  await expect(level).toBeDisabled()
  await expect(level).toHaveValue('high')
  await nav.locator('[data-section=defaults]').click()
  await panel.getByRole('button', { name: 'Save settings' }).click()
  await nav.locator('[data-section=ai]').click()
  await expect(level).toHaveValue('off')
  await picker.selectOption(simple)
  await expect(level.locator('option')).toHaveText(['Off', 'On'])
  await picker.selectOption('')
  await expect(level).toHaveCount(0)
  expect(posts).toHaveLength(3)
})

test('model recommendations show where values come from and model card suggestions stay unverified', async ({
  page,
}) => {
  const model = 'openbmb.voxcpm2'
  const profile = {
    model,
    op: 'speak/1',
    name: 'Synth',
    repo: 'openbmb/VoxCPM2',
    schema: {
      type: 'object',
      properties: {
        tempo: { type: 'number', default: 1, minimum: 0.5, maximum: 2, step: 0.1, label: { en: 'Tempo' } },
        contrast: { enum: ['auto', true, false], default: 'auto', label: { en: 'Contrast' } },
        extra: { type: 'integer', minimum: 0, label: { en: 'Extra steps' } },
      },
    },
    sources: { tempo: 'plugin', contrast: 'runtime' },
    states: { tempo: 'verified', contrast: 'expected' },
    recommendations: {
      tempo: { value: 1.2, source: 'generation_config.json', state: 'verified' },
      contrast: { value: true, source: 'config.json', state: 'expected' },
    },
    defaults: {},
    project: {},
    presets: {},
  }
  const other = {
    ...profile,
    model: '/models/folder',
    op: 'chat/1',
    name: 'Reader',
    repo: 'someone/reader',
  }
  const posts: { values: object | null }[] = []
  const asked: unknown[] = []
  const answers: ((body: object) => void)[] = []
  await page.route('**/api/model-options**', async (route) => {
    if (route.request().method() === 'POST') posts.push(route.request().postDataJSON())
    await route.fulfill({ json: { profiles: [profile, other] } })
  })
  await page.route('**/api/model-options/suggest', async (route) => {
    asked.push(route.request().postDataJSON())
    const body = await new Promise<object>((resolve) => answers.push(resolve))
    await route.fulfill({ json: body })
  })
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  await page
    .locator('[data-plugin="' + model + '"]')
    .getByRole('button', { name: 'Model settings' })
    .click()
  const panel = page.locator('#setupsheet .model-options')
  const tempo = panel.getByLabel('Tempo', { exact: true })
  const contrast = panel.getByLabel('Contrast', { exact: true })
  const tempoRow = panel.locator('.option').filter({ has: page.getByLabel('Tempo', { exact: true }) })
  await expect(tempoRow).toContainText('Default · 1 · Plugin')
  await expect(tempoRow).toContainText('Verified')
  await expect(tempoRow).toContainText('Model recommends · 1.2 · generation_config.json · Verified')
  const contrastRow = panel.locator('.option').filter({ has: page.getByLabel('Contrast', { exact: true }) })
  await expect(contrastRow).toContainText('Expected')
  // Nothing is applied until asked, and an explicit choice survives applying the model's recommendations.
  await expect(tempo).toHaveValue('')
  await contrast.selectOption({ label: 'Off' })
  await panel.getByRole('button', { name: 'Apply model recommendations' }).click()
  await expect(tempo).toHaveValue('1.2')
  await expect(contrast.locator('option:checked')).toHaveText('Off')
  await expect(panel.getByRole('button', { name: 'Apply model recommendations' })).toBeDisabled()
  await panel.getByRole('button', { name: 'Restore defaults' }).click()
  await expect(tempo).toHaveValue('')
  // A model card answer that arrives after switching belongs to the model it was asked for.
  await panel.getByRole('button', { name: 'Inspect model card' }).click()
  await expect(panel.getByRole('button', { name: 'Inspecting…' })).toBeDisabled()
  await expect.poll(() => asked).toEqual([{ model, op: 'speak/1' }])
  await panel.getByLabel('Model and operation').selectOption(JSON.stringify(['/models/folder', 'chat/1']))
  answers[0]({
    repo: 'openbmb/VoxCPM2',
    revision: 'a'.repeat(40),
    recommendations: {
      extra: { value: 3, source: 'README.md', state: 'suggested' },
      invented: { value: 1, source: 'README.md', state: 'suggested' },
    },
  })
  await expect(panel.getByRole('button', { name: 'Inspect model card' })).toBeEnabled()
  await expect(panel.getByText('Unverified suggestions from the model card')).toHaveCount(0)
  await panel.getByLabel('Model and operation').selectOption(JSON.stringify([model, 'speak/1']))
  await expect(panel.getByText('Unverified suggestions from the model card')).toBeVisible()
  await expect(panel.locator('.card-advice')).toContainText('Revision aaaaaaa')
  await expect(panel.locator('.suggestion')).toHaveText([/Extra steps · 3 \(README\.md\)/])
  await expect(panel.getByLabel('invented')).toHaveCount(0)
  await expect(panel.getByLabel('Extra steps', { exact: true })).toHaveValue('')
  await panel.getByRole('button', { name: 'Use · Extra steps' }).click()
  await expect(panel.getByLabel('Extra steps', { exact: true })).toHaveValue('3')
  await panel.getByRole('button', { name: 'Save settings' }).click()
  await expect(panel.getByRole('status')).toHaveText('Saved')
  expect(posts.at(-1)).toMatchObject({ model, op: 'speak/1', scope: 'defaults', values: { extra: 3 } })
})
