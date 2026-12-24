import assert from 'node:assert/strict'
import { once } from 'node:events'
import { existsSync } from 'node:fs'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { connect } from 'node:tls'
import { bundledLaunch, localLaunch, startBackend } from '../src/main/backend.ts'
import { matchesPin } from '../src/main/policy.ts'

const installation = process.env.KAKAPO_TEST_INSTALLATION
const resources = process.env.KAKAPO_TEST_RESOURCES
const { version } = JSON.parse(await readFile(new URL('../package.json', import.meta.url), 'utf8'))

async function health(endpoint, token) {
  const { hostname, port, host } = new URL(endpoint.origin)
  assert.equal(hostname, '127.0.0.1')
  // The pipe authenticates this self-signed leaf. Check it before writing any request bytes.
  const socket = connect({ host: hostname, port: Number(port), rejectUnauthorized: false })
  socket.setTimeout(10000, () => socket.destroy(new Error('Studio health check timed out')))
  try {
    await once(socket, 'secureConnect')
    assert.ok(matchesPin(hostname, socket.getPeerX509Certificate().toString(), endpoint.fingerprint), 'Wrong Studio certificate')
    const credential = token ? 'X-Kakapo-Desktop: ' + token + '\r\n' : ''
    socket.write('GET /api/health HTTP/1.1\r\nHost: ' + host + '\r\n' + credential + 'Connection: close\r\n\r\n')
    let reply = ''
    for await (const chunk of socket) reply += chunk
    return Number(reply.split(' ', 2)[1])
  } finally {
    socket.destroy()
  }
}

test('real Studio accepts one owner, releases its workspace and rotates credentials on restart', {
  skip: resources || installation ? false : 'Set KAKAPO_TEST_RESOURCES or KAKAPO_TEST_INSTALLATION to run Studio',
  timeout: 120000
}, async () => {
  const workspace = await mkdtemp(join(tmpdir(), 'Kakapo Studio 鸮 '))
  const children = []
  const env = process.env
  function launch() {
    const plan = resources ? bundledLaunch(resources, workspace) : localLaunch(installation, workspace)
    const child = startBackend(plan, version)
    children.push(child)
    return child
  }
  try {
    // Do not import a developer's local models or shared caches into the test library.
    process.env = {
      ...env, KAKAPO_MODELS: join(workspace, 'work', 'models'), KAKAPO_RUNTIMES: join(workspace, 'runtimes'),
      XDG_CACHE_HOME: join(workspace, 'cache'), HF_HOME: join(workspace, 'hf'), HF_HUB_OFFLINE: '1',
      HF_HUB_CACHE: join(workspace, 'hf', 'hub'), TORCH_HOME: join(workspace, 'torch')
    }
    const attempts = [launch(), launch()]
    const results = await Promise.allSettled(attempts.map(child => child.ready))
    const winners = results.filter(result => result.status === 'fulfilled')
    assert.equal(winners.length, 1, results.map(result => result.reason?.message).join(' '))
    const winner = results.indexOf(winners[0])
    const owner = attempts[winner]
    const endpoint = winners[0].value
    assert.match(results[1 - winner].reason.message, /another studio.*workspace/i)
    await attempts[1 - winner].exited
    owner.ping()
    assert.equal(await health(endpoint), 401)
    assert.equal(await health(endpoint, 'a'.repeat(64)), 401)
    assert.equal(await health(endpoint, owner.token), 200)
    await owner.stop()
    assert.equal(existsSync(join(workspace, 'work', 'studio.pid')), false)

    const replacement = launch()
    const fresh = await replacement.ready
    assert.notEqual(fresh.fingerprint, endpoint.fingerprint)
    await assert.rejects(health({ ...fresh, fingerprint: endpoint.fingerprint }, owner.token), /Wrong Studio certificate/)
    assert.equal(await health(fresh, owner.token), 401)
    assert.equal(await health(fresh, replacement.token), 200)
  } finally {
    process.env = env
    await Promise.all(children.map(child => child.stop()))
    await rm(workspace, { recursive: true, force: true })
  }
})
