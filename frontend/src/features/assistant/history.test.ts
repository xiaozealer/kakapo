// The editor and the benchmark share one rule for when history follows a selection change.
import { readFileSync } from 'node:fs'
import { expect, it } from 'vitest'
import { carriesHistory } from './history'
import type { Context } from './protocol'

const contract: { name: string; from: Context; to: Context; carries: boolean }[] = JSON.parse(
  readFileSync(
    new URL('../../../../scripts/assistant_benchmark/history_contract.json', import.meta.url),
    'utf8',
  ),
)

it.each(contract)('$name', ({ from, to, carries }) => {
  expect(carriesHistory(from, to)).toBe(carries)
})
