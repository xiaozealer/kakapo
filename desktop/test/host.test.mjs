import assert from 'node:assert/strict'
import { test } from 'node:test'
import { endpoint, localLaunch, wslLaunch } from '../src/main/backend.ts'
import { allowedResource, approvedLink, owned } from '../src/main/policy.ts'

const origin = 'https://127.0.0.1:53771'
test('only owned HTTPS requests get credentials and local media may use blob URLs', () => {
  for (const path of ['/', '/audio?path=sample.wav', '/api/events', '/next/assets/app.js']) {
    assert.equal(owned(origin + path, origin), true)
  }
  for (const url of ['http://127.0.0.1:53771/', 'https://127.0.0.1:53772/', 'https://localhost:53771/',
    'https://127.0.0.1:53771@evil.invalid', 'https://foo@127.0.0.1:53771', 'file:///tmp/track', 'bad url']) {
    assert.equal(allowedResource(url, origin), false)
  }
  assert.equal(allowedResource('blob:' + origin + '/123', origin), true)
  assert.equal(owned('blob:' + origin + '/123', origin), false)
  assert.equal(allowedResource('blob:https://example.org/id', origin), false)
})

test('external links only allow the project and model host over HTTPS', () => {
  assert.equal(approvedLink('https://github.com/xiaozealer/kakapo/releases'), true)
  assert.equal(approvedLink('https://huggingface.co/org/name'), true)
  for (const url of ['blob:https://huggingface.co/123', 'https://github.com/xiaozealer/kakapo-evil',
    'javascript:alert(1)', 'https://huggingface.co.evil.invalid/', 'file:///tmp/hello']) {
    assert.equal(approvedLink(url), false)
  }
})

test('WSL paths are literal arguments with pinned distribution, user, guest Python and workspace', () => {
  const path = '/home/me/音频 $(echo hello)'
  const plan = wslLaunch('Ubuntu-24.04', 'me', '/home/me/Kakapo v2', path, 'C:\\Windows')
  assert.equal(plan.program, 'C:\\Windows\\System32\\wsl.exe')
  assert.deepEqual(plan.args, ['--distribution', 'Ubuntu-24.04', '--user', 'me', '--cd', path, '--exec',
    '/usr/bin/env', 'KAKAPO_WORKSPACE=' + path, '/home/me/Kakapo v2/.venv/bin/python',
    '-I', '-B', '-m', 'kakapo.studio.desktop_host', '--require-wsl2'])
  for (const override of [{ distro: '-d' }, { user: 'root' }, { user: '--exec' }, { path: '/mnt/c/test' },
    { path: '~/Kakapo' }, { path: '/home/alice/../bob' }, { path: '/home/me\n' }]) {
    assert.throws(() => wslLaunch(override.distro ?? 'Ubuntu', override.user ?? 'me', '/opt/app', override.path ?? path, 'C:\\Windows'))
  }
  assert.throws(() => localLaunch('.', '.'))
})

test('startup rejects wrong protocol, workspace, version, fingerprint and ambiguous ports', () => {
  const frame = { type: 'ready', version: '0.4.0', port: 53771, protocol: 1, workspace: '/tmp/test', fingerprint: '1'.repeat(64) }
  const parse = overrides => endpoint(JSON.stringify({ ...frame, ...overrides }), frame.workspace, frame.version)
  assert.equal(parse({}).origin, origin)
  for (const fields of [{ protocol: 2 }, { type: 'other' }, { version: 'old' }, { workspace: '/tmp/other' },
    { port: -1 }, { port: 0 }, { port: '443' }, { port: 65536 }, { fingerprint: 'f' }]) {
    assert.throws(() => parse(fields))
  }
  assert.throws(() => parse({ type: 'error', message: 'Another Studio' }), /Another Studio/)
})
