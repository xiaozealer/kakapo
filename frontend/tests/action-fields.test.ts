import { expect, test } from 'vitest'
import {
  additions,
  choices,
  defaults,
  scalar,
  valid,
  type Action,
  type Catalogue,
  type Value,
} from '../src/actions/registry'

const action: Action = {
  id: 'parameters',
  group: 'editor',
  scope: 'clip',
  next: ['another'],
  label: 'Test',
  description: '',
  mode: 'chain',
  transaction: '',
  needs_message: false,
  parameters: {
    required: ['batch'],
    properties: {
      batch: { type: 'integer', enum: [1, 2, 4] },
      reset: { type: 'boolean', const: false },
      pan: { type: 'number', minimum: -1, maximum: 1 },
      preset: { type: 'integer', const: 0 },
      bands: { type: 'array', items: { type: 'number', enum: [0, 3, 7] }, minItems: 1, maxItems: 2 },
      layers: { type: 'array', items: { type: 'string', enum: ['speech', 'bg'] }, maxItems: 2 },
    },
  },
}

test('numeric and boolean fields keep scalar types across select, validation and JSON', () => {
  const { batch, reset, preset, bands } = action.parameters.properties
  const s = defaults(action)
  expect(s).toEqual({ op: 'parameters', reset: false, preset: 0 })
  expect(choices(reset)).toEqual([false])
  expect(choices(preset)).toEqual([0])
  expect(valid(action, s)).toBe(false)
  s.batch = scalar(batch, '4')
  s.bands = [scalar(bands.items!, '3'), scalar(bands.items!, '0')]
  expect(valid(action, s)).toBe(true)
  expect(JSON.parse(JSON.stringify(s))).toMatchObject({ batch: 4, bands: [3, 0] })
  const invalid: Record<string, Value>[] = [
    { batch: '4' },
    { batch: 5 },
    { pan: 1.2 },
    { pan: NaN },
    { bands: [1] },
    { bands: [0, 3, 7] },
    { bands: ['3'] },
    { reset: true },
    { layers: ['music'] },
    { preset: 1 },
    { op: 'different' },
  ]
  for (const bad of invalid) expect(valid(action, { ...s, ...bad })).toBe(false)
})

test('the server supplies legal successors, including for dynamically registered actions', () => {
  const other = { ...action, id: 'another', next: [] }
  const catalogue: Catalogue = { actions: [action, other], pending: [], revision: 'v1', max_steps: 2 }
  expect(additions(catalogue, [action])).toEqual([other])
  expect(additions(catalogue, [other])).toEqual([])
  expect(additions(catalogue, [action, action])).toEqual([])
  const original = { ...action, preset: { layers: ['speech'] } }
  const fresh = defaults(original)
  ;(fresh.layers as string[]).push('bg')
  expect(original.preset.layers).toEqual(['speech'])
})
