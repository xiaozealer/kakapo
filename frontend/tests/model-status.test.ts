import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import { expect, test } from 'vitest'
import type { Plugin } from '../src/features/models/catalog'

// Load the same standalone script the offline page includes before either renderer starts.
const script = new URL('../../src/kakapo/studio/editor/model-status.js', import.meta.url)
const status: typeof modelStatus = runInNewContext(readFileSync(script, 'utf8') + '\nmodelStatus')
const bundled: Plugin = {
  id: 'example',
  name: 'Example',
  source: 'bundled',
  variant: { download_mb: 120, memory_gb: 2 },
  state: { runs_here: true, environment: { makes: true }, weights: [{ present: false }], download_mb: 120 },
}

test('setup depends on environment, weights and remote configuration', () => {
  expect(status(bundled, undefined)).toMatchObject({ action: 'setup', fetches: true })
  const state = { ...bundled.state, weights: [{ present: true }] }
  expect(status({ ...bundled, state }, undefined)).toMatchObject({ action: 'setup', fetches: false })
  for (const blocked of [{ runs_here: false }, { remote: { set_up: false } }, { environment: {} }]) {
    expect(status({ ...bundled, state: { ...state, ...blocked } }, undefined)).toMatchObject({
      action: '',
      showNext: true,
    })
  }
})

test('a local service offers narration only after connection and never a download', () => {
  const service = (set_up: boolean) => ({
    ...bundled,
    speech: 'voice',
    variant: { download_mb: 0, memory_gb: 0 },
    state: {
      runs_here: true,
      environment: { ready: true },
      ready: set_up,
      local_server: { set_up, host: set_up ? '127.0.0.1:8000' : '' },
    },
  })
  expect(status(service(false), undefined)).toMatchObject({ action: '', fetches: false, showNext: true })
  expect(status(service(true), undefined).action).toBe('narrate')
  expect(status(service(true), undefined, 'voice').action).toBe('current')
})

test('active chat models and running jobs cannot be removed', () => {
  const chat = { ...bundled, chat: { in_use: false }, state: { ...bundled.state, installed: true } }
  expect(status(chat, undefined)).toMatchObject({ action: 'use', removable: true })
  expect(status({ ...chat, chat: { in_use: true } }, undefined)).toMatchObject({
    action: 'current',
    removable: false,
  })
  expect(status({ ...chat, in_use: true }, undefined)).toMatchObject({ action: 'use', removable: false })
  const job = status(chat, { state: 'running', stage: 'downloading weights', frac: 0.6 })
  expect(job).toMatchObject({ action: 'stop', removable: false })
  // frac is no measure: without progress the bar is indeterminate and no bytes are said
  expect(job).toMatchObject({ progress: undefined, downloaded: 0, mb: 0 })
})

test('a running job shows only bytes the server measured', () => {
  const chat = { ...bundled, chat: { in_use: false } }
  const progress = {
    source: 'measured' as const,
    stage: 'download',
    completed: 30e6,
    total: 120e6,
    unit: 'bytes' as const,
  }
  const job = status(chat, { state: 'running', stage: 'downloading weights', frac: 0.6, progress })
  expect(job).toMatchObject({ progress: 0.25, downloaded: 30, mb: 120, measured: progress })
  const environment = status(chat, {
    state: 'running',
    stage: 'making its environment',
    progress: { source: 'unknown', stage: 'environment' },
  })
  expect(environment).toMatchObject({ progress: undefined, measured: undefined })
  const counted = { source: 'unknown' as const, stage: 'download', completed: 5e6, unit: 'bytes' as const }
  expect(status(chat, { state: 'running', progress: counted })).toMatchObject({
    progress: undefined,
    downloaded: 5,
    mb: 0,
  })
  expect(status(chat, { state: 'done', progress })).toMatchObject({ progress: undefined, running: false })
})
