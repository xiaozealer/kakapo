// Playwright partitions the tests. Give each shard its own server ports and traces.
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { fileURLToPath } from 'node:url'

const cli = fileURLToPath(import.meta.resolve('@playwright/test/cli'))
const firstPort = Number(process.env.KAKAPO_E2E_PORT ?? 18793)
const count = 4
const jobs = Array.from({ length: count }, (_, index) => {
  const shard = index + 1
  return spawn(process.execPath, [
    cli, 'test', ...process.argv.slice(2), '--workers=1',
    `--shard=${shard}/${count}`, `--output=test-results/shard-${shard}`,
  ], {
    stdio: 'inherit',
    env: { ...process.env, KAKAPO_E2E_PORT: String(firstPort + index * 2) },
  })
})

for (const signal of ['SIGINT', 'SIGTERM']) {
  process.once(signal, () => {
    for (const job of jobs) job.kill('SIGINT')
    process.exitCode = 1
  })
}
const results = await Promise.all(jobs.map(job => once(job, 'exit')))
if (results.some(([code]) => code !== 0)) process.exitCode = 1
