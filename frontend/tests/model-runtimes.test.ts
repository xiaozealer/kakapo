import { expect, test } from 'vitest'
import type { ChatSnapshot } from '../src/features/models/catalog'
import {
  downloadRequest,
  recommendedRuntime,
  runtimeChoices,
  runtimeName,
  settingUp,
} from '../src/features/models/runtimes'
import { messages } from '../src/locales/messages'

const snapshot: ChatSnapshot = {
  repo: 'example/vision-chat',
  revision: 'b'.repeat(40),
  licence: 'apache-2.0',
  size: 900000000,
  installed: false,
  chat: true,
  runtime: 'mlx-vlm',
}

test('a download without a chosen runtime sends what it always sent', () => {
  expect(downloadRequest(snapshot)).toEqual({ repo: snapshot.repo, revision: snapshot.revision })
  // choosing the selected runtime again is no change either
  expect(downloadRequest(snapshot, 'mlx-vlm')).toEqual({ repo: snapshot.repo, revision: snapshot.revision })
  expect(downloadRequest(snapshot, 'mlx-lm')).toEqual({
    repo: snapshot.repo,
    revision: snapshot.revision,
    runtime: 'mlx-lm',
  })
})

test('choices keep the server order, recommended first, and always include the selected runtime', () => {
  expect(runtimeChoices(snapshot)).toEqual(['mlx-vlm'])
  expect(runtimeChoices({ ...snapshot, runtimes: [] })).toEqual(['mlx-vlm'])
  expect(runtimeChoices({ ...snapshot, runtimes: ['mlx-vlm', 'mlx-lm', 'mlx-lm'] })).toEqual([
    'mlx-vlm',
    'mlx-lm',
  ])
  expect(runtimeChoices({ ...snapshot, runtime: 'torch', runtimes: ['mlx-vlm', 'mlx-lm'] })).toEqual([
    'torch',
    'mlx-vlm',
    'mlx-lm',
  ])
  expect(recommendedRuntime({ ...snapshot, runtime: 'mlx-lm', runtimes: ['mlx-vlm', 'mlx-lm'] })).toBe(
    'mlx-vlm',
  )
  expect(recommendedRuntime(snapshot)).toBe('mlx-vlm')
})

test('runtimes have display names and every new label is translated', () => {
  expect(['mlx', 'mlx-lm', 'MLX-VLM', 'torch', 'llama.cpp'].map(runtimeName)).toEqual([
    'MLX',
    'MLX-LM',
    'MLX-VLM',
    'PyTorch',
    'llama.cpp',
  ])
  for (const key of [
    'hubRuntime',
    'hubRuntimeFor',
    'hubRecommended',
    'modelRuntime',
    'hubSetup',
  ] as const) {
    expect(messages.zh[key]).not.toBe(messages.en[key])
    for (const lang of ['en', 'zh'] as const) {
      const holes = messages.en[key].match(/\{\w+\}/g) ?? []
      expect(messages[lang][key].match(/\{\w+\}/g) ?? []).toEqual(holes)
    }
  }
})

test('a transfer is setting up a runtime only in its setup phase with a runtime ID', () => {
  expect(settingUp({ phase: 'setup', runtime: 'mlx-lm' })).toBe('mlx-lm')
  expect(settingUp({ phase: 'download', runtime: 'mlx-lm' })).toBe('')
  expect(settingUp({ phase: 'setup' })).toBe('')
  expect(settingUp({})).toBe('')
})
