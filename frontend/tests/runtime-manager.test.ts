import { expect, test } from 'vitest'
import {
  activeVersion,
  canMove,
  candidates,
  installRequest,
  recommendation,
  recommendedRequest,
  summaryState,
  checkText,
  compareVersions,
  olderThanInUse,
  can,
  commitId,
  jobText,
  missingStable,
  modelGroups,
  newReleases,
  validationText,
  type Job,
  type Runtime,
} from '../src/features/models/runtimeManager'
import { messages } from '../src/locales/messages'

const runtime: Runtime = {
  id: 'mlx-lm',
  name: 'MLX-LM',
  package: 'mlx-lm',
  repository: 'ml-explore/mlx-lm',
  uses: 'chat',
  available: true,
  manage: true,
  active: 'app',
  default: 'app',
  updates: {
    checked: 1,
    releases: [
      { version: '0.31.0', uploaded: '2026-12-01', installed: false },
      { version: '0.30.0', uploaded: '2026-11-01', installed: true },
    ],
    commits: [],
  },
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
      label: '0.30.0',
      channel: 'bundled',
      source: 'studio',
      active: true,
      default: true,
      packages: [],
      removable: false,
      models: [
        { folder: '/m/a', label: 'a', roles: ['llm'], using: true },
        { folder: '/m/b', label: 'b', roles: [], using: false, compatible: true },
        { folder: '/m/c', label: 'c', roles: [], using: false, compatible: false },
      ],
    },
  ],
  actions: ['install', 'check', 'activate'],
}

test('only actions the server lists are offered', () => {
  expect(can(runtime, 'install')).toBe(true)
  expect(can(runtime, 'rollback')).toBe(false)
  expect(can({ actions: [] }, 'install')).toBe(false)
})

test('a commit is accepted only in full', () => {
  expect(commitId(' ' + 'A'.repeat(40) + ' ')).toBe('a'.repeat(40))
  expect(commitId('a'.repeat(39))).toBe('')
  expect(commitId('main')).toBe('')
  expect(commitId('https://github.com/x/y/commit/' + 'a'.repeat(40))).toBe('')
})

test('updates, stable pins and models are split as the section shows them', () => {
  expect(newReleases(runtime).map((r) => r.version)).toEqual(['0.31.0'])
  expect(newReleases({ updates: null })).toEqual([])
  expect(missingStable(runtime).map((s) => s.label)).toEqual(['git-7b35ab5'])
  expect(activeVersion(runtime)?.id).toBe('app')
  const groups = modelGroups(runtime.versions[0])
  expect(groups.using.map((m) => m.label)).toEqual(['a'])
  expect(groups.fits.map((m) => m.label)).toEqual(['b'])
})

test('job and validation lines are localized', () => {
  for (const lang of ['en', 'zh'] as const) {
    const words = messages[lang] as Record<string, string>
    const name = () => 'MLX-LM'
    expect(
      jobText({ state: 'running', phase: 'install', runtime: 'mlx-lm', version: '0.31.0' }, words, name),
    ).toContain('0.31.0')
    expect(jobText({ state: 'running', phase: 'unknown', runtime: 'mlx-lm' }, words, name)).toContain(
      'MLX-LM',
    )
    expect(jobText({ state: 'stopped', runtime: 'mlx-lm' }, words, name)).toContain('MLX-LM')
    const pinned = jobText(
      {
        state: 'done',
        kind: 'pin',
        runtime: 'mlx-lm',
        version: 'v',
        result: { version: '0.31.0', validation: undefined },
      },
      words,
      name,
    )
    expect(pinned).toBe(words.rtPinDone.replace('{runtime}', 'MLX-LM').replace('{version}', '0.31.0'))
    expect(
      jobText({ state: 'running', phase: 'pin', runtime: 'mlx-lm', version: '0.31.0' }, words, name),
    ).toContain('0.31.0')
    expect(validationText(null, words)).toBe(words.rtNotValidated)
    expect(
      validationText({ ok: true, inference: 'passed', tools: 'passed', model: 'qwen' }, words),
    ).toContain('qwen')
    expect(validationText({ ok: false, error: 'boom' }, words)).toContain('boom')
  }
})

test('every runtime string has a Chinese translation', () => {
  const keys = Object.keys(messages.en).filter((k) => k.startsWith('rt') || k === 'runtimes')
  expect(keys.length).toBeGreaterThan(50)
  for (const key of keys) expect((messages.zh as Record<string, string>)[key], key).toBeTruthy()
})

test('the listening Reviewer moves only where it was checked to listen, and a refused switch says why', () => {
  const onStudio = { listens: true, hears: ['app'] }
  expect(canMove(onStudio, 'app')).toBe(true)
  expect(canMove(onStudio, 'latest-0.31.0')).toBe(false) // unpinning onto an unchecked version: no
  expect(canMove(onStudio, 'latest-0.31.0', true)).toBe(true) // pinning there checks its listening first
  expect(canMove(onStudio, null)).toBe(false)
  const managed = { listens: true, hears: ['latest-0.31.0'] } // listens through that version's own audio input
  expect(canMove(managed, 'latest-0.31.0')).toBe(true)
  expect(canMove(managed, 'app', true)).toBe(false) // Studio's process has no adapter for it
  expect(canMove({ listens: true }, 'app')).toBe(false)
  const moss = { listens: true, hears: ['app'], bundled: true } // Studio's adapter: the bundled path always listens
  expect(canMove(moss, 'latest-0.31.0')).toBe(true)
  expect(canMove(moss, null)).toBe(true)
  expect(canMove({}, 'latest-0.31.0')).toBe(true)
  expect(canMove({}, null)).toBe(true)
  for (const lang of ['en', 'zh'] as const) {
    const words = messages[lang] as Record<string, string>
    const parts = (listening: 'passed' | 'unsupported' | 'failed' | 'bundled') =>
      validationText({ ok: true, inference: 'passed', tools: 'passed', model: 'gemma', listening }, words)
    expect(parts('passed')).toContain(words.rtListeningOk)
    expect(parts('unsupported')).toContain(words.rtListeningNo)
    expect(parts('failed')).toContain(words.rtListeningFailed)
    expect(parts('bundled')).toContain(words.rtListeningBundled)
  }
  for (const lang of ['en', 'zh'] as const) {
    const words = messages[lang] as Record<string, string>
    const text = jobText(
      { state: 'error', code: 'listening', runtime: 'mlx-lm', label: 'Reviewer model', error: 'x' },
      words,
      () => 'MLX-LM',
    )
    expect(text).toContain('Reviewer model')
    expect(text).not.toContain('{model}')
    expect(words.rtKeepOnStudio).toContain('{model}')
  }
})

test('a finished job says what that action did, in both languages', () => {
  for (const lang of ['en', 'zh'] as const) {
    const words = messages[lang] as Record<string, string>
    const name = () => 'MLX-LM'
    const job = (kind: 'install' | 'activate' | 'rollback', version: string, validation?: object) =>
      jobText(
        {
          state: 'done',
          kind,
          runtime: 'mlx-lm',
          version,
          result: { version, label: '0.32.2', validation: validation as never },
        },
        words,
        name,
      )
    // no local model: only the environment was checked, and the text must not claim a test ran
    const untested = job('activate', 'latest-0.32.2', {
      ok: true,
      inference: 'no local model',
      tools: 'not tested',
    })
    expect(untested).toContain(words.rtSwitchedChecked)
    expect(untested).not.toContain(words.rtSwitchedTested.split('{model}')[0])
    expect(untested).toContain('0.32.2')
    const tested = job('activate', 'latest-0.32.2', {
      ok: true,
      inference: 'passed',
      tools: 'passed',
      model: 'qwen',
    })
    expect(tested).toContain('qwen')
    expect(tested).not.toContain(words.rtSwitchedChecked)
    const back = job('rollback', 'app', { ok: true, inference: 'not tested', tools: 'not tested' })
    expect(back).toContain(words.rtRolledBack.replace('{runtime}', 'MLX-LM').replace('{version}', '0.32.2'))
    expect(back).toContain(words.rtSwitchedStudio)
    expect(job('install', 'latest-0.32.2')).toBe(
      words.rtInstalled.replace('{runtime}', 'MLX-LM').replace('{version}', '0.32.2'),
    )
    for (const text of [untested, tested, back]) expect(text).not.toMatch(/[{}]/)
  }
})

test('versions compare as PyPI orders them', () => {
  expect(compareVersions('0.32.2', '0.32.3.dev27+g7b35ab571')).toBe(-1)
  expect(compareVersions('0.32.3.dev27', '0.32.3')).toBe(-1)
  expect(compareVersions('1.0rc1', '1.0')).toBe(-1)
  expect(compareVersions('1.0.post1', '1.0')).toBe(1)
  expect(compareVersions('0.33.0', '0.32.9')).toBe(1)
  expect(compareVersions('1.0', '1.0.0')).toBe(0)
  expect(compareVersions('git-7b35ab5', '1.0')).toBe(0)
  const inUse = {
    active: 'app',
    versions: [{ ...runtime.versions[0], id: 'app', version: '0.32.3.dev27+g7b35ab571' }],
  }
  expect(olderThanInUse(inUse, '0.32.2')).toBe('0.32.3.dev27+g7b35ab571')
  expect(olderThanInUse(inUse, '0.33.0')).toBe('')
  expect(olderThanInUse({ active: null, versions: [] }, '0.1.0')).toBe('')
})

test('an update check says what it found and where it is listed', () => {
  for (const lang of ['en', 'zh'] as const) {
    const words = messages[lang] as Record<string, string>
    const none = checkText({ name: 'MLX-LM', updates: { checked: 1, releases: [], commits: [] } }, words)
    expect(none).toBe(words.rtCheckNone.replace('{runtime}', 'MLX-LM'))
    const found = checkText(
      {
        name: 'MLX-LM',
        updates: {
          checked: 1,
          releases: [
            { version: '0.32.2', uploaded: '2026-12-01', installed: false },
            { version: '0.32.1', uploaded: '2026-11-01', installed: true },
          ],
          commits: [{ commit: 'c'.repeat(40), date: '2026-12-18', title: 't', installed: false }],
        },
      },
      words,
    )
    expect(found).toContain('1')
    expect(found).toContain(words.rtLatest)
    expect(found).not.toMatch(/[{}]/)
  }
})

test('one recommended action per library, worded in both languages', () => {
  const when = () => 'today'
  for (const lang of ['en', 'zh'] as const) {
    const words = messages[lang] as Record<string, string>
    const install = recommendation(
      { recommended: { action: 'install', version: 'stable-0.8.5', label: '0.8.5' }, updates: null },
      words,
      when,
    )!
    expect(install.label).toBe(words.rtRecInstall.replace('{version}', '0.8.5'))
    const update = recommendation(
      {
        recommended: { action: 'update', version: 'stable-0.31.0', label: '0.31.0', from: '0.30.0' },
        updates: null,
      },
      words,
      when,
    )!
    expect(update.label).toContain('0.31.0')
    expect(update.hint).toContain('0.30.0')
    const fresh = recommendation({ recommended: { action: 'check' }, updates: null }, words, when)!
    expect(fresh).toEqual({ label: words.rtCheck, hint: '' })
    const checked = { checked: 1, releases: [], commits: [] }
    expect(
      recommendation(
        { recommended: { action: 'check', upstream_newer: 0 }, updates: checked },
        words,
        when,
      )!.hint,
    ).toBe(words.rtUpToDate.replace('{when}', 'today'))
    // newer upstream releases are mentioned, never offered as the primary action
    const upstream = recommendation(
      { recommended: { action: 'check', upstream_newer: 3 }, updates: checked },
      words,
      when,
    )!
    expect(upstream.label).toBe(words.rtCheck)
    expect(upstream.hint).toContain('3')
    expect(recommendation({ recommended: null, updates: null }, words, when)).toBeNull()
    for (const r of [install, update, upstream]) expect(r.label + r.hint).not.toMatch(/[{}]/)
  }
})

test('Model Library can suggest a release before the first update check or after a stale one', () => {
  const words = messages.en as Record<string, string>
  const fresh = { ...runtime, updates: null }
  expect(candidates(fresh, 'latest', words, '0.34.0')).toEqual([{ id: '0.34.0', text: '0.34.0' }])
  const ids = (version: string) => candidates(runtime, 'latest', words, version).map((c) => c.id)
  expect(ids('0.34.0')).toEqual(['0.34.0', '0.31.0'])
  expect(ids('0.31.0')).toEqual(['0.31.0'])
  const installed = { ...fresh, versions: [{ ...runtime.versions[0], version: '0.34.0' }] }
  expect(candidates(installed, 'latest', words, '0.34.0')).toEqual([])
})

test('Advanced offers one selector per channel and installs the single selection', () => {
  const words = messages.en as Record<string, string>
  const inUse = {
    ...runtime,
    active: 'app',
    versions: [{ ...runtime.versions[0], id: 'app', version: '0.32.3.dev27' }],
    updates: {
      checked: 1,
      releases: [
        { version: '0.33.0', uploaded: '2026-12-10', installed: false },
        { version: '0.32.2', uploaded: '2026-11-10', installed: false },
        { version: '0.32.1', uploaded: '2026-10-10', installed: true },
      ],
      commits: [{ commit: 'c'.repeat(40), date: '2026-12-18', title: 'Fix', installed: false }],
    },
  }
  expect(candidates(inUse, 'stable', words).map((c) => c.id)).toEqual(['stable-git-7b35ab5'])
  const latest = candidates(inUse, 'latest', words)
  expect(latest.map((c) => c.id)).toEqual(['0.33.0', '0.32.2'])
  expect(latest[0].text).not.toContain(words.rtOlder.split('{version}')[0])
  expect(latest[1].text).toContain('0.32.3.dev27') // older than the version in use, and says so
  expect(candidates(inUse, 'experimental', words)[0].id).toBe('c'.repeat(40))
  expect(installRequest('mlx-lm', 'latest', '0.33.0', true)).toEqual({
    runtime: 'mlx-lm',
    channel: 'latest',
    version: '0.33.0',
    activate: true,
  })
  expect(installRequest('mlx-lm', 'experimental', 'c'.repeat(40), false)).toEqual({
    runtime: 'mlx-lm',
    channel: 'experimental',
    commit: 'c'.repeat(40),
    activate: false,
  })
})

test('an installed but unused recommended version is used, never installed again', () => {
  for (const lang of ['en', 'zh'] as const) {
    const words = messages[lang] as Record<string, string>
    const use = recommendation(
      {
        recommended: { action: 'use', version: 'stable-0.8.5', label: '0.8.5', installed: true },
        updates: null,
      },
      words,
      () => '',
    )!
    expect(use.label).toBe(words.rtRecUse.replace('{version}', '0.8.5'))
    expect(use.hint).not.toContain(words.rtNothingRuns)
    const vlm = {
      manage: true,
      active: null,
      versions: [{ ...runtime.versions[0], id: 'stable-0.8.5', label: '0.8.5', active: false }],
    }
    const idle = summaryState(vlm, words)
    expect(idle).toBe(words.rtInstalledIdle.replace('{versions}', '0.8.5'))
    expect(idle).not.toContain(words.rtNothingRuns) // 'Not installed' is never said about an installed version
    const pinned = { ...vlm.versions[0], models: [{ label: 'tiny', roles: [], using: true, pinned: true }] }
    expect(summaryState({ ...vlm, versions: [pinned] }, words)).toBe(
      words.rtPinnedOnly.replace('{versions}', '0.8.5'),
    )
    expect(summaryState({ manage: true, active: null, versions: [] }, words)).toBe(words.rtNothingRuns)
    // view-only: each version number once, however many sources have it
    const transformers = {
      manage: false,
      active: 'app',
      versions: [
        { ...runtime.versions[0], id: 'app', label: '5.22.2' },
        { ...runtime.versions[0], id: 'plugin-5.22.2', label: '5.22.2' },
      ],
    }
    expect(summaryState(transformers, words)).toBe(words.rtInstalledHere.replace('{versions}', '5.22.2'))
  }
  expect(
    recommendedRequest('mlx-vlm', {
      action: 'use',
      version: 'stable-0.8.5',
      label: '0.8.5',
      installed: true,
    }),
  ).toEqual({ kind: 'activate', runtime: 'mlx-vlm', version: 'stable-0.8.5' })
  expect(
    recommendedRequest('mlx-lm', {
      action: 'update',
      version: 'stable-0.31.0',
      label: '0.31.0',
      installed: true,
    }),
  ).toEqual({ kind: 'activate', runtime: 'mlx-lm', version: 'stable-0.31.0' })
  expect(
    recommendedRequest('mlx-vlm', {
      action: 'install',
      version: 'stable-0.8.5',
      label: '0.8.5',
      installed: false,
    }),
  ).toEqual({
    kind: 'install',
    request: { runtime: 'mlx-vlm', channel: 'stable', version: 'stable-0.8.5', activate: true },
  })
  expect(recommendedRequest('mlx-lm', { action: 'check' })).toBeNull()
})

test('a plugin runtime is described by its worker, never with chat wording', () => {
  for (const lang of ['en', 'zh'] as const) {
    const words = messages[lang] as Record<string, string>
    const loaded = { ok: true, inference: 'model loaded', model: 'tiny-test-ctc', tools: 'not applicable' }
    const checked = { ok: true, inference: 'worker checked', model: '', tools: 'not applicable' }
    expect(validationText(loaded, words)).toBe(words.rtWorkerLoaded.replace('{model}', 'tiny-test-ctc'))
    expect(validationText(checked, words)).toBe(words.rtWorkerChecked)
    for (const v of [loaded, checked]) {
      const text = validationText(v, words)
      expect(text).not.toContain(words.rtInferenceSkipped)
      expect(text).not.toContain(words.rtToolsNa)
    }
    const done = (validation: object, kind = 'activate') =>
      jobText(
        {
          state: 'done',
          kind,
          runtime: 'transformers',
          result: { version: 'stable-5.27.0-cpu', label: '5.27.0', validation },
        } as Job,
        words,
        () => 'Transformers',
      )
    expect(done(loaded)).toContain(words.rtSwitchedWorker.replace('{model}', 'tiny-test-ctc'))
    expect(done(checked)).toContain(words.rtSwitchedWorkerChecked)
    expect(done(checked)).not.toContain(words.rtSwitchedChecked)
    expect(done({ ok: true, default: true }, 'rollback')).toBe(
      words.rtRolledBackDefault.replace('{runtime}', 'Transformers'),
    )
  }
})

test('plugin models can be pinned to any installed build', () => {
  const groups = modelGroups({
    models: [
      { label: 'kokoro', roles: [], using: false, compatible: null, pinnable: true },
      { label: 'qwen', roles: [], using: false, compatible: null },
      { label: 'missing weights', roles: [], using: false, ready: false, pinnable: true },
    ],
  })
  expect(groups.fits.map((m) => m.label)).toEqual(['kokoro'])
})
