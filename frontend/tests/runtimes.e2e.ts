import { expect, test, type Page } from '@playwright/test'
import type { Listing, Runtime } from '../src/features/models/runtimeManager'

// Reproduce an actual update check where the bundled development build is
// ahead of all six PyPI releases. Never let a browser test install packages.
const bundled = '0.32.3.dev27+g7b35ab571'
const releases = ['0.32.2', '0.32.1', '0.32.0', '0.31.3', '0.31.2', '0.31.1']
const standalone = [
  {
    id: 'mlx-vlm',
    name: 'MLX-VLM',
    label: '0.8.5',
    version: 'stable-0.8.5',
    repository: 'Blaizzy/mlx-vlm',
  },
  {
    id: 'mlx-audio',
    name: 'MLX Audio',
    label: '0.6.10',
    version: 'stable-0.6.10-mlx',
    repository: 'Blaizzy/mlx-audio',
  },
  {
    id: 'transformers',
    name: 'Transformers',
    label: '5.27.0',
    version: 'stable-5.27.0-cpu',
    repository: 'huggingface/transformers',
  },
]

async function openRuntimes(
  page: Page,
  installed = false,
  active = false,
  job: Listing['job'] = { state: 'idle' },
) {
  const lm: Runtime = {
    id: 'mlx-lm',
    name: 'MLX-LM',
    package: 'mlx-lm',
    repository: 'ml-explore/mlx-lm',
    uses: 'chat',
    available: true,
    manage: true,
    active: 'app',
    default: 'app',
    actions: ['install', 'check', 'activate', 'pin', 'remove', 'probe'],
    updates: null,
    stable: [
      {
        id: 'stable-git-7b35ab5',
        label: 'git-7b35ab5',
        lock: 'chat-mlx-vlm.txt',
        verified: '2026-12-18',
        installed: false,
      },
    ],
    versions: [
      {
        id: 'app',
        label: bundled,
        version: bundled,
        channel: 'bundled',
        source: 'studio',
        active: true,
        default: true,
        removable: false,
        models: [],
        packages: [],
      },
    ],
  }
  const listing: Listing = {
    platform: 'darwin-arm64',
    runtimes: [
      { ...lm, recommended: { action: 'check', upstream_newer: 0 } },
      ...standalone.map(({ id, name, label, repository, version }): Runtime => ({
        ...lm,
        id,
        name,
        package: id,
        repository,
        uses: id === 'mlx-vlm' ? 'chat' : 'plugins',
        active: active ? version : null,
        previous: active ? { id: 'plugin', label, default: true } : null,
        actions: [...lm.actions, 'rollback'],
        default: null,
        stable: [{ ...lm.stable[0], id: version, label, installed }],
        versions: installed
          ? [
              {
                id: version,
                label,
                version: label,
                channel: 'stable',
                discovery:
                  id === 'mlx-audio'
                    ? { status: 'unavailable', families: 0, reason: 'Not checked yet' }
                    : undefined,
                source: 'bundled lock',
                active,
                validation: active
                  ? {
                      ok: true,
                      inference: id === 'transformers' ? 'model loaded' : 'worker checked',
                      model: id === 'transformers' ? 'Tiny CTC' : '',
                      tools: 'not applicable',
                    }
                  : null,
                default: false,
                removable: !active,
                models: [],
                packages: [],
              },
            ]
          : [],
        recommended: active
          ? { action: 'check' }
          : {
              action: installed ? 'use' : 'install',
              version,
              label,
              installed,
            },
      })),
    ],
    unsupported: [],
    job,
  }
  const writes: { path: string; body: unknown }[] = []
  await page.route('**/api/runtimes**', async (route) => {
    const req = route.request()
    const path = new URL(req.url()).pathname
    if (req.method() === 'GET' && path === '/api/runtimes') return route.fulfill({ json: listing })
    writes.push({ path, body: req.postDataJSON() })
    if (
      path === '/api/runtimes/install' ||
      path === '/api/runtimes/activate' ||
      path === '/api/runtimes/pin'
    )
      return route.fulfill({
        json: { state: 'stopped', runtime: req.postDataJSON().runtime, kind: path.split('/').pop() },
      })
    if (path === '/api/runtimes/probe') {
      const audio = listing.runtimes.find((r) => r.id === 'mlx-audio')!
      audio.versions[0].discovery = { status: 'ready', families: 77, reason: '' }
      return route.fulfill({ json: listing })
    }
    if (path !== '/api/runtimes/check-all') return route.abort()
    expect(req.postDataJSON()).toEqual({})
    listing.runtimes[0].updates = {
      checked: 1797730000,
      releases: releases.map((version) => ({ version, uploaded: '2026-10-16', installed: false })),
      commits: [],
    }
    await route.fulfill({ json: listing })
  })
  await page.goto('/')
  await page.locator('#studio-settings').click()
  await page.locator('#settings-nav').getByRole('button', { name: 'Runtimes' }).click()
  const card = page.getByRole('region', { name: 'MLX-LM', exact: true })
  await expect(card).toContainText(bundled)
  return { card, writes }
}

test('Speech and Model library refresh when a runtime install finishes on another panel', async ({
  page,
}) => {
  const models = await (await page.request.get('/api/models')).json()
  const speech = models.speech.options.find((o: { label: string }) => o.label === 'VoxCPM2')
  speech.available = false
  await page.route('**/api/models', (route) => route.fulfill({ json: models }))
  await openRuntimes(page)
  const job = { kind: 'install', runtime: 'mlx-audio' }
  await page.route('**/api/runtimes/install', (route) =>
    route.fulfill({ json: { ...job, state: 'running' } }),
  )
  await page.route('**/api/runtimes/job', (route) =>
    route.fulfill({ json: { ...job, state: speech.available ? 'done' : 'running' } }),
  )
  const card = page.getByRole('region', { name: 'MLX Audio', exact: true })
  await card.getByRole('button', { name: /^Install/ }).click()
  await expect(page.getByRole('button', { name: 'Cancel', exact: true })).toBeVisible()
  await page.locator('#settings-nav').getByRole('button', { name: 'Speech' }).click()
  const option = page.locator('#m-speech option').filter({ hasText: 'VoxCPM2' })
  await expect(option).toBeDisabled()
  const plugins = page.waitForResponse('**/api/plugins')
  speech.available = true
  await expect(option).toBeEnabled()
  await expect(option).toHaveText('VoxCPM2')
  await plugins
})

test('a refused switch keeps the Reviewer on its verified managed version', async ({ page }) => {
  const { writes } = await openRuntimes(page, true, true, {
    state: 'error',
    code: 'listening',
    runtime: 'mlx-vlm',
    folder: '/models/voice',
    label: 'Voice',
    keep: 'stable-0.8.5',
  })
  await page.getByRole('button', { name: 'Keep Voice where it listens' }).click()
  await expect
    .poll(() => writes)
    .toEqual([
      {
        path: '/api/runtimes/pin',
        body: { runtime: 'mlx-vlm', folder: '/models/voice', version: 'stable-0.8.5' },
      },
    ])
})

test('an older upstream release is never the recommended update', async ({ page }) => {
  const { card, writes } = await openRuntimes(page)
  const check = page.getByRole('button', { name: 'Check for updates' })
  const actions = card.getByRole('button', { name: /^(Install|Use this version|Update)\b/ })
  await expect(check).toBeVisible()
  await expect(actions).toHaveCount(0)
  await expect(card.getByRole('radio')).toHaveCount(0)
  await check.click()
  await expect(card.getByText(/No newer verified version/)).toBeVisible()
  await expect(actions).toHaveCount(0)
  await expect(card.getByRole('radio')).toHaveCount(0)
  const advanced = card.getByRole('button', { name: 'MLX-LM', exact: true })
  await advanced.click()
  await card.getByRole('radio', { name: 'Latest' }).check()
  const versions = card.getByRole('combobox', { name: 'Version' })
  await expect(versions).toBeVisible()
  await expect(versions.locator('option')).toHaveCount(releases.length)
  await expect(versions.locator('option:checked')).toContainText('older than ' + bundled)
  await versions.selectOption('0.31.2')
  await expect(versions).toHaveValue('0.31.2')
  await expect(card.getByRole('button', { name: 'Install and use', exact: true })).toHaveCount(1)
  await advanced.click()
  await expect(actions).toHaveCount(0)
  expect(writes).toEqual([{ path: '/api/runtimes/check-all', body: {} }])
})

test('Model Library opens the suggested release before any update check and waits for consent', async ({
  page,
}) => {
  const { card, writes } = await openRuntimes(page)
  await page.route('**/api/chat-hub/search?*', (route) => route.fulfill({ json: ['example/chat'] }))
  await page.route('**/api/chat-hub/inspect?*', (route) =>
    route.fulfill({ status: 400, json: { detail: 'Unknown architecture' } }),
  )
  await page.route('**/api/runtimes/offers?*', (route) =>
    route.fulfill({
      json: [
        {
          runtime: 'mlx-lm',
          version: 'latest-0.34.0',
          label: '0.34.0',
          installed: false,
          active: false,
          channel: 'latest',
        },
      ],
    }),
  )
  await page.locator('#settings-nav').getByRole('button', { name: 'My models' }).click()
  await page.locator('#setupsheet').getByRole('button', { name: 'Add model', exact: true }).click()
  await page.locator('.overview').getByText('Search Hugging Face').click()
  const hub = page.locator('.chat-hub')
  await hub.getByRole('button', { name: 'Qwen3' }).click()
  await expect(hub).toContainText('0.34.0 may support this model')
  await hub.getByRole('button', { name: 'Open Runtimes' }).click()
  await expect(card.getByRole('radio', { name: 'Latest' })).toBeChecked()
  await expect(card.getByRole('combobox', { name: 'Version' })).toHaveValue('0.34.0')
  expect(writes).toEqual([])
  await card.getByRole('button', { name: 'Install', exact: true }).click()
  await expect
    .poll(() => writes)
    .toEqual([
      {
        path: '/api/runtimes/install',
        body: { runtime: 'mlx-lm', channel: 'latest', version: '0.34.0', activate: false },
      },
    ])
})

test('worker validation names the loaded model and keeps rollback in Advanced', async ({ page }) => {
  const { writes } = await openRuntimes(page, true, true)
  const tf = page.getByRole('region', { name: 'Transformers', exact: true })
  await expect(tf.getByRole('button', { name: 'Uninstall' })).toBeVisible()
  const rollback = tf.locator('[data-action="rollback"]')
  await expect(rollback).not.toBeVisible()
  await tf.locator('.expand').click()
  await page.locator('[data-runtime="mlx-audio"] .expand').click()
  await expect(tf).toContainText('worker loaded Tiny CTC')
  await expect(page.getByRole('region', { name: 'MLX Audio', exact: true })).toContainText('worker checked')
  await expect(tf).not.toContainText('no tool calling')
  await expect(tf.getByRole('button', { name: 'Check for updates' })).toBeVisible()

  await expect(rollback).toBeVisible()
  await expect(rollback).toHaveText('Clear shared selection')
  expect(writes).toEqual([])
})

for (const { id, name, version } of standalone) {
  test(name + ' offers only its recommended stable install', async ({ page }) => {
    const { writes } = await openRuntimes(page)
    const card = page.getByRole('region', { name, exact: true })
    const install = card.getByRole('button', { name: /^Install/ })
    await expect(install).toHaveCount(1)
    await expect(card.getByRole('radio')).toHaveCount(0)
    await expect(card.getByRole('button', { name: 'Check for updates' })).toHaveCount(0)
    expect(writes).toEqual([])
    await install.click()
    await expect
      .poll(() => writes)
      .toEqual([
        {
          path: '/api/runtimes/install',
          body: { runtime: id, channel: 'stable', version, activate: true },
        },
      ])
  })

  test(name + ' can be activated without another install', async ({ page }) => {
    const { writes } = await openRuntimes(page, true)
    const card = page.getByRole('region', { name, exact: true })
    await expect(card.getByText(/Not installed/i)).not.toBeVisible()
    await expect(card.getByRole('button', { name: /^Install/ })).toHaveCount(0)
    await card.getByRole('button', { name: /^Use/ }).click()
    await expect
      .poll(() => writes)
      .toEqual([{ path: '/api/runtimes/activate', body: { runtime: id, version } }])
  })
}

test('shared programs and audio workers uninstall only after confirmation and remain downloadable', async ({
  page,
}) => {
  const programs = [
    {
      id: 'kakapo.audio-cpp',
      name: 'audio.cpp',
      version: '0.9.8',
      installed: true,
      paths: [],
      models: ['Kokoro'],
      bytes: 1000,
    },
    {
      id: 'worker.speech',
      name: 'IndexTTS',
      version: 'Python 3.13',
      installed: true,
      worker: true,
      present: true,
      paths: [],
      models: [],
      bytes: 0,
    },
  ]
  const writes: string[] = []
  await page.route('**/api/runtimes**', (route) => {
    const req = route.request()
    const listing = { programs, runtimes: [], job: { state: 'idle' }, unsupported: [] }
    if (req.method() === 'GET') return route.fulfill({ json: listing })
    const { runtime, versions } = req.postDataJSON()
    const p = programs.find((p) => p.id === runtime)!
    expect(versions).toEqual([p.version])
    const action = req.url().split('/').pop()!
    writes.push(action + ' ' + runtime)
    p.installed = p.present = action === 'program'
    p.bytes = p.installed ? 1000 : 0
    return route.fulfill({ json: p.installed ? { state: 'done', runtime } : listing })
  })
  await page.goto('/')
  await page.locator('#studio-settings').click()
  await page.locator('#settings-nav [data-section=runtimes]').click()
  for (const p of programs) {
    if (p.worker) await page.getByText('Specialized audio workers').click()
    const row = page.locator('[data-runtime="' + p.id + '"]')
    await row.getByText('Uninstall').click()
    if (!p.worker)
      await expect(page.getByText(/Kokoro will|models will need this runtime again/)).toBeVisible()
    await page.locator('#alertno').click()
    await expect(row.getByText('Uninstall')).toBeVisible()
    await row.getByText('Uninstall').click()
    await page.locator('#alertyes').click()
    await row.getByRole('button', { name: 'Install', exact: true }).click()
    await expect(row.getByText('Uninstall')).toBeVisible()
  }
  expect(writes).toEqual(programs.flatMap((p) => ['uninstall ' + p.id, 'program ' + p.id]))
})

test('only an explicit refresh asks the installed runtime for model support', async ({ page }) => {
  const { writes } = await openRuntimes(page, true, true)
  const audio = page.getByRole('region', { name: 'MLX Audio', exact: true })
  await audio.locator('.expand').click()
  await expect(audio).toContainText('Using the bundled model catalog')
  expect(writes).toEqual([])
  await audio.getByRole('button', { name: 'Refresh model support' }).click()
  await expect(audio).toContainText('Model families detected · 77')
  expect(writes).toEqual([
    { path: '/api/runtimes/probe', body: { runtime: 'mlx-audio', version: 'stable-0.6.10-mlx' } },
  ])
})

test('local AI suggestions require a click and never enable a download', async ({ page }) => {
  const { writes } = await openRuntimes(page)
  const requests: unknown[] = []
  await page.route('**/api/chat-hub/search?*', (route) => route.fulfill({ json: ['example/new'] }))
  await page.route('**/api/chat-hub/inspect?*', (route) =>
    route.fulfill({ status: 400, json: { detail: 'Unknown architecture' } }),
  )
  await page.route('**/api/runtimes/offers?*', (route) => route.fulfill({ json: [] }))
  await page.route('**/api/hub/suggest', (route) => {
    requests.push(route.request().postDataJSON())
    return route.fulfill({
      json: {
        repo: 'example/new',
        revision: 'a'.repeat(40),
        suggestions: { architecture: { value: ['unseen'], state: 'suggested', source: 'config.json' } },
      },
    })
  })
  await page.locator('#settings-nav').getByRole('button', { name: 'My models' }).click()
  await page.locator('#setupsheet').getByRole('button', { name: 'Add model', exact: true }).click()
  await page.locator('.overview').getByText('Search Hugging Face').click()
  const hub = page.locator('.chat-hub')
  await hub.getByRole('button', { name: 'Qwen3' }).click()
  const action = hub.getByRole('button', { name: 'Inspect with local AI' })
  await expect(action).toBeVisible()
  expect(requests).toEqual([])
  await action.click()
  await expect(hub).toContainText('Unverified AI suggestions')
  await expect(hub).toContainText('unseen')
  await expect(hub).toContainText('config.json')
  await expect(hub.getByRole('button', { name: 'Download' })).toHaveCount(0)
  expect(requests).toEqual([{ repo: 'example/new' }])
  expect(writes).toEqual([])
})

test('on Windows, Runtimes says what comes with a model and what is for other computers', async ({
  page,
}) => {
  const row = (over: Partial<Runtime>) => ({
    package: 'x',
    repository: 'x/x',
    uses: 'plugins',
    available: false,
    manage: false,
    active: null,
    default: null,
    actions: [],
    updates: null,
    stable: [],
    versions: [],
    recommended: null,
    ...over,
  })
  await page.route('**/api/runtimes', (route) =>
    route.fulfill({
      json: {
        platform: 'windows-x86_64',
        runtimes: [
          row({ id: 'mlx-lm', name: 'MLX-LM', uses: 'chat' }),
          row({
            id: 'transformers',
            name: 'Transformers',
            available: true,
            reason: { en: 'Installed with each model that uses it.', zh: '随使用它的模型一起安装。' },
          }),
        ],
        unsupported: [],
        job: { state: 'idle' },
      },
    }),
  )
  await page.goto('/')
  await page.locator('#studio-settings').click()
  await page.locator('#settings-nav').getByRole('button', { name: 'Runtimes' }).click()
  const group = (title: string) =>
    page.locator('.runtime-group').filter({ has: page.getByRole('heading', { name: title, exact: true }) })
  await expect(group('Available')).toContainText('Installed with each model that uses it.')
  await expect(group('Available')).not.toContainText('Does not run on this computer.')
  await expect(group('For other computers')).toContainText('MLX-LM')
  await expect(group('For other computers')).toContainText('Does not run on this computer.')
})

for (const [gpus, words] of [
  [[], '5.0 GB download · about 7 GB memory'],
  [[{ name: 'RTX 4090', vram_gb: 24, driver: '1' }], '5.0 GB download · 7 GB of GPU memory (VRAM)'],
] as const)
  test(`a model's memory is ${gpus.length ? 'the graphics card’s' : 'the computer’s when it has no NVIDIA GPU'}`, async ({
    page,
  }) => {
    const id = 'indexteam.indextts2'
    const catalog = await (await page.request.get('/api/plugins')).json()
    const model = catalog.plugins.find((p: { id: string }) => p.id === id)
    model.variant = { name: 'cuda', backend: 'cuda', memory_gb: 7, measured: true, download_mb: 5000 }
    model.state = {
      runs_here: true,
      environment: { makes: true },
      weights: [{ present: false }],
      download_mb: 5000,
    }
    await page.route('**/api/plugins', (route) => route.fulfill({ json: catalog }))
    const setup = await (await page.request.get('/api/setup')).json()
    await page.route('**/api/setup', (route) =>
      route.fulfill({ json: { ...setup, backend: 'cuda', gpus } }),
    )
    await page.goto('/')
    await page.locator('#studio-shortcuts').getByText('Models').click()
    const sheet = page.locator('#setupsheet')
    await sheet.getByRole('button', { name: 'Add model', exact: true }).click()
    await sheet.getByRole('searchbox', { name: /Filter this library/ }).fill('indextts')
    await expect(sheet.locator(`[data-plugin="${id}"]`)).toContainText(words)
  })
