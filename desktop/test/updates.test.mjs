import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash, generateKeyPairSync, sign } from 'node:crypto'
import { EventEmitter } from 'node:events'
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { installed, linuxScript, runInstaller } from '../src/main/installer.ts'
import { assetName, assetURL, compareTags, listURL, manifestName, readManifest, updateIdentity, updateResource } from '../src/main/manifest.ts'
import { updateView } from '../src/main/update-view.ts'
import { Updates } from '../src/main/updates.ts'

const pair = () => {
  const { publicKey, privateKey } = generateKeyPairSync('ed25519')
  return { key: publicKey.export({ format: 'der', type: 'spki' }).subarray(-32).toString('base64'), privateKey }
}
const { key, privateKey } = pair()
const sha = bytes => createHash('sha256').update(bytes).digest('hex')

function manifest(tag, body, { change = {}, signer = privateKey, platforms = ['win32', 'linux'] } = {}) {
  const assets = platforms.map(platform => ({ name: assetName(tag, platform), size: body.length, sha256: sha(body) }))
  const payload = Buffer.from(JSON.stringify({ schema: 1, tag, notes: 'Notes 更新 <b>x</b>', assets, ...change }))
  return JSON.stringify({ payload: payload.toString('base64'), signature: sign(null, payload, signer).toString('base64') })
}

/** A pretend GitHub. Each release may leave out or replace its manifest, and record what was asked for. */
function github(releases) {
  const asked = []
  const files = new Map()
  for (const [tag, { body = Buffer.from('package ' + tag), text = manifest(tag, body), served = body }] of Object.entries(releases)) {
    if (text) files.set(assetURL(tag, manifestName), text)
    for (const platform of ['win32', 'linux']) files.set(assetURL(tag, assetName(tag, platform)), served)
  }
  const list = Object.entries(releases).map(([tag, { draft = false, prerelease = tag.includes('-'), text }]) => ({
    tag_name: tag, draft, prerelease, assets: text === '' ? [] : [{ name: manifestName, state: 'uploaded' }]
  }))
  const fetch = async url => {
    asked.push(url)
    if (url === listURL) return Response.json(list)
    return files.has(url) ? new Response(files.get(url)) : new Response('', { status: 404 })
  }
  return { fetch, asked, files }
}

function setup(t, releases, options = {}) {
  const folder = options.folder ?? mkdtempSync(join(tmpdir(), 'Kakapo 更新 '))
  t.after(() => rmSync(folder, { recursive: true, force: true }))
  const server = github(releases)
  const states = []
  const create = (more = {}) => new Updates({
    key, tag: 'v0.5.6', platform: 'linux', folder, fetch: server.fetch, changed: state => states.push(state), ...options, ...more
  })
  return { folder, states, create, updates: create(), ...server }
}

test('tags follow release order, including previews that share an app version', () => {
  const order = ['v0.5.1-preview', 'v0.5.1-preview.2', 'v0.5.1-preview.10', 'v0.5.1', 'v0.5.2-rc.1', 'v0.5.2', 'v0.10.0', 'v1.0.0-1', 'v1.0.0-a']
  for (let i = 0; i < order.length; i++) for (let j = 0; j < order.length; j++)
    assert.equal(compareTags(order[i], order[j]), Math.sign(i - j), order[i] + ' ' + order[j])
  for (const bad of ['0.5.6', 'v0.5', 'v0.5.6-', 'v0.5.6/../x', 'v00.5.6', 'v0.5.6-a..b', 'v0.5.6\n']) assert.throws(() => compareTags(bad, 'v0.5.6'))
})

test('a build without a key has no updater, and a half-configured one does not build', () => {
  assert.equal(updateIdentity(undefined, undefined, '0.5.6'), null)
  assert.equal(updateIdentity('', 'v0.5.6', '0.5.6'), null)
  assert.deepEqual(updateIdentity(key, 'v0.5.6-preview.1', '0.5.6'), { key, tag: 'v0.5.6-preview.1' })
  for (const args of [[key, undefined], [key, 'v0.5.7'], [key, 'v0.5.60'], ['AAAA', 'v0.5.6'], [key + '\n', 'v0.5.6']])
    assert.throws(() => updateIdentity(...args, '0.5.6'), /KAKAPO_UPDATE/)
})

test('a manifest must be signed by the pinned key and describe exactly the requested release', () => {
  const body = Buffer.from('app')
  const read = (text, platform = 'win32') => readManifest(text, key, 'v0.5.7', platform)
  const good = manifest('v0.5.7', body)
  assert.deepEqual(read(good), { tag: 'v0.5.7', notes: 'Notes 更新 <b>x</b>', name: 'Kakapo-v0.5.7-Windows-x64-Desktop-Experimental.exe', size: 3, sha256: sha(body) })
  assert.equal(read(manifest('v0.5.7', body, { platforms: ['win32'] }), 'linux'), null)

  const outer = JSON.parse(good)
  const altered = Buffer.from(outer.payload, 'base64').toString().replace('"size":3', '"size":4')
  for (const text of [manifest('v0.5.7', body, { signer: pair().privateKey }), '', 'null', '[]', '{}',
    JSON.stringify({ ...outer, payload: Buffer.from(altered).toString('base64') }), JSON.stringify({ ...outer, payload: outer.payload + '\n' }),
    JSON.stringify({ ...outer, signature: '' }), JSON.stringify({ ...outer, signature: [outer.signature] })])
    assert.throws(() => read(text), { code: 'signature' })

  const asset = { name: 'a', size: 1, sha256: '0'.repeat(64) }
  for (const change of [{ schema: 2 }, { tag: 'v0.5.6' }, { notes: null }, { notes: 'x'.repeat(65537) }, { assets: [] }, { assets: {} },
    { assets: [asset, asset] }, ...[{ name: '../a' }, { size: 0 }, { size: '1' }, { size: 2 ** 33 }, { sha256: 'F'.repeat(64) }]
      .map(part => ({ assets: [{ ...asset, ...part }] }))])
    assert.throws(() => read(manifest('v0.5.7', body, { change })), { code: 'manifest' }, JSON.stringify(change).slice(0, 80))
})

test('requests stay on this repository and the hosts GitHub redirects its files to', () => {
  for (const url of [listURL, assetURL('v0.5.7', manifestName), 'https://release-assets.githubusercontent.com/a?b=c']) assert.equal(updateResource(url), true)
  for (const url of ['http://release-assets.githubusercontent.com/a', 'https://github.com/other/kakapo/releases/download/v1/a', 'https://api.github.com/user',
    'https://github.com/xiaozealer/kakapo/releases/download/../../../../other/a', 'https://x@github.com/xiaozealer/kakapo/releases/download/v1/a',
    'https://raw.githubusercontent.com/a', 'https://github.com:444/xiaozealer/kakapo/releases/download/v1/a', 'file:///etc/passwd', 'x']) assert.equal(updateResource(url), false, url)
})

test('stable users see the newest final release and previews need opting in', async t => {
  const { updates, create } = setup(t, { 'v0.5.8-preview.1': {}, 'v0.5.7': {}, 'v0.5.6': {}, 'v0.5.5': {} })
  await updates.check(true)
  assert.equal(updates.state.phase, 'available')
  assert.equal(updates.state.release.tag, 'v0.5.7')
  updates.setPreferences({ automatic: false, preview: true })
  await updates.check(true)
  assert.equal(updates.state.release.tag, 'v0.5.8-preview.1')
  assert.deepEqual(create().preferences, { automatic: false, preview: true })
  updates.setPreferences({ automatic: false, preview: false })
  assert.equal(updates.state.phase, 'idle')
})

test('a changed GitHub flag cannot make a preview stable, and drafts and older versions are never offered', async t => {
  const { updates } = setup(t, { 'v0.5.7-preview.1': { prerelease: false }, 'v0.5.7': { prerelease: true }, 'v0.6.0': { draft: true }, 'v0.5.5': {} })
  await updates.check(true)
  assert.equal(updates.state.phase, 'latest')
})

test('a preview moves to the next preview and to the final release', async t => {
  const releases = { 'v0.5.6-preview.2': {}, 'v0.5.6-preview.3': {} }
  const { updates } = setup(t, releases, { tag: 'v0.5.6-preview.2' })
  updates.setPreferences({ automatic: true, preview: true })
  await updates.check(true)
  assert.equal(updates.state.release.tag, 'v0.5.6-preview.3')
  const final = setup(t, { ...releases, 'v0.5.6': {} }, { tag: 'v0.5.6-preview.2' })
  await final.updates.check(true)
  assert.equal(final.updates.state.release.tag, 'v0.5.6')
})

test('unfinished releases are passed over but a bad signature stops the check', async t => {
  const body = Buffer.from('x')
  const building = setup(t, { 'v0.6.1': { text: '' }, 'v0.6.0': { text: manifest('v0.6.0', body, { platforms: ['win32'] }) }, 'v0.5.7': {} })
  building.files.delete(assetURL('v0.6.1', manifestName))
  await building.updates.check(true)
  assert.equal(building.updates.state.release.tag, 'v0.5.7')
  const forged = setup(t, { 'v0.6.0': { text: manifest('v0.6.0', body, { signer: pair().privateKey }) }, 'v0.5.7': {} })
  await forged.updates.check(true)
  assert.deepEqual(forged.updates.state, { phase: 'idle', error: 'signature' })
  // An older signed manifest served for a newer release is a replay.
  const replayed = setup(t, { 'v0.6.0': { text: manifest('v0.5.5', body) } })
  await replayed.updates.check(true)
  assert.equal(replayed.updates.state.error, 'manifest')
})

test('automatic checks run daily, stay quiet about failures and respect a skipped version', async t => {
  let now = 1e12
  const { updates, create, asked } = setup(t, { 'v0.5.7': {} }, { now: () => now })
  assert.equal(updates.due, true)
  await updates.check(false)
  assert.equal(updates.due, false)
  updates.skip()
  now += 24 * 3600 * 1000
  assert.equal(updates.due, true)
  await updates.check(false)
  assert.equal(updates.state.phase, 'latest')
  await updates.check(true)
  assert.equal(updates.state.phase, 'available')
  now -= 48 * 3600 * 1000
  assert.equal(updates.due, true, 'a clock set back does not stop checks')
  updates.setPreferences({ automatic: false, preview: false })
  assert.equal(updates.due, false)
  const count = asked.length
  const offline = create({ fetch: async () => { throw Error('offline') } })
  await offline.check(false)
  assert.deepEqual(offline.state, { phase: 'idle' })
  await offline.check(true)
  assert.deepEqual(offline.state, { phase: 'idle', error: 'network' })
  assert.equal(asked.length, count)
})

test('nothing is downloaded before it is asked for, and the file is checked again before it runs', async t => {
  const body = Buffer.alloc(300000, 'k')
  const { updates, asked, states } = setup(t, { 'v0.5.7': { body } })
  await updates.download()
  assert.equal(asked.length, 0)
  await updates.check(true)
  assert.deepEqual(asked, [listURL, assetURL('v0.5.7', manifestName)])
  await updates.download()
  assert.equal(updates.state.phase, 'ready')
  assert.ok(states.some(state => state.phase === 'downloading' && state.release))
  assert.deepEqual(readFileSync(updates.packagePath), body)
  // The next check finds the file and does not download it again.
  await updates.check(true)
  assert.equal(updates.state.phase, 'ready')
  const { file, sha256 } = await updates.prepare()
  assert.equal(sha256, sha(body))
  updates.putOff('busy')
  assert.equal(updates.state.phase, 'ready')
  assert.equal(updates.state.error, 'busy')

  writeFileSync(file, Buffer.alloc(body.length, 'x'))
  await assert.rejects(updates.prepare(), { code: 'damaged' })
  assert.equal(existsSync(file), false)
  assert.equal(updates.state.phase, 'available')
  await updates.download()
  assert.equal(updates.state.phase, 'ready')
})

test('a wrong, short or oversized download leaves nothing behind', async t => {
  const body = Buffer.from('expected')
  for (const served of ['replaced', 'short', 'much longer than expected']) {
    const { updates, folder } = setup(t, { 'v0.5.7': { body, served } })
    await updates.check(true)
    await updates.download()
    assert.equal(updates.state.phase, 'available')
    assert.equal(updates.state.error, 'damaged')
    assert.deepEqual(readdirSync(join(folder, 'v0.5.7')), [])
  }
})

test('cancelling stops a stuck download and offers it again', async t => {
  const { updates, folder, create, fetch } = setup(t, { 'v0.5.7': {} })
  const stuck = create({
    fetch: async url => url.endsWith('.deb') ? new Response(new ReadableStream({ start: c => c.enqueue(new Uint8Array(3)) })) : fetch(url)
  })
  await stuck.check(true)
  const done = stuck.download()
  while (stuck.state.received !== 3) await new Promise(resolve => setImmediate(resolve))
  assert.equal(stuck.busy, true)
  stuck.cancel()
  await done
  assert.equal(stuck.state.phase, 'available')
  assert.equal(stuck.state.error, undefined)
  assert.deepEqual(readdirSync(join(folder, 'v0.5.7')), [])
  assert.equal(updates.state.phase, 'idle')
})

/** Holds back requests for one kind of file until released, to act while a check or download is under way. */
function gate(fetch, ending) {
  let open, reached
  const waiting = new Promise(resolve => { reached = resolve })
  const opened = new Promise(resolve => { open = resolve })
  return { open, waiting, fetch: async (url, options) => {
    if (url.endsWith(ending)) { reached(); await opened }
    return fetch(url, options)
  } }
}

test('turning previews off withdraws one that is being checked, downloaded or was cancelled', async t => {
  const releases = { 'v0.5.8-preview.1': {}, 'v0.5.7': {} }
  const { create, fetch, folder } = setup(t, releases)
  const on = { automatic: true, preview: true }
  const off = { automatic: true, preview: false }
  for (const held of ['per_page=50', manifestName]) {
    const slow = gate(fetch, held)
    const updates = create({ fetch: slow.fetch })
    updates.setPreferences(on)
    const checked = updates.check(true)
    await slow.waiting
    updates.setPreferences(off)
    slow.open()
    assert.equal(await checked, true)
    assert.equal(updates.state.release.tag, 'v0.5.7', 'the check answers for stable releases instead')
  }

  // Cancelling a check or download must not bring back a preview offered before the change.
  for (const act of ['check', 'download']) for (const cancel of [false, true]) {
    const slow = gate(fetch, act === 'check' ? 'none' : '.deb')
    const states = []
    const updates = create({ fetch: slow.fetch, changed: state => states.push(state) })
    updates.setPreferences(on)
    await updates.check(true)
    assert.equal(updates.state.release.tag, 'v0.5.8-preview.1')
    const work = updates[act](true)
    if (act === 'download') await slow.waiting
    if (cancel && act === 'download') updates.cancel()
    states.length = 0
    updates.setPreferences(off)
    if (cancel) updates.cancel()
    await work
    slow.open()
    if (cancel || act === 'download') assert.deepEqual(updates.state, { phase: 'idle' }, act + cancel)
    assert.ok(!states.some(state => ['available', 'ready'].includes(state.phase) && state.release.tag.includes('-')))
  }
  assert.deepEqual(readdirSync(join(folder, 'v0.5.8-preview.1')), [])
})

test('turning previews off leaves a stable download and a step back alone', async t => {
  const { create, fetch, folder } = setup(t, { 'v0.5.7': {}, 'v0.5.6-preview.1': {} })
  writeFileSync(join(folder, 'updates.json'), '{"preview":true,"previous":"v0.5.6-preview.1"}')
  for (const back of [false, true]) {
    const slow = gate(fetch, '.deb')
    const updates = create({ fetch: slow.fetch })
    updates.setPreferences({ automatic: true, preview: true })
    if (back) updates.offerBack()
    else await updates.check(true)
    const work = updates.download()
    await slow.waiting
    updates.setPreferences({ automatic: true, preview: false })
    slow.open()
    await work
    assert.equal(updates.state.phase, 'ready')
    assert.equal(updates.state.release.tag, back ? 'v0.5.6-preview.1' : 'v0.5.7')
  }
})

test('turning daily checks off silences the one that is running, unless the user is waiting for it', async t => {
  const { create, fetch } = setup(t, { 'v0.5.7': {} })
  const run = async act => {
    const slow = gate(fetch, manifestName)
    const updates = create({ fetch: slow.fetch, now: () => Date.now() + 1e9 * run.days++ })
    updates.setPreferences({ automatic: true, preview: false })
    const notice = updates.automatic()
    await slow.waiting
    const manual = act(updates)
    slow.open()
    return { notice: await notice, manual: await manual, phase: updates.state.phase, updates }
  }
  run.days = 1
  assert.equal((await run(() => {})).notice, true)
  const off = updates => updates.setPreferences({ automatic: false, preview: false })
  const stopped = await run(off)
  assert.deepEqual([stopped.notice, stopped.phase], [false, 'idle'])
  assert.equal(await stopped.updates.automatic(), false)
  // A check the user asked for goes on and reports in its own window, whichever came first.
  for (const act of [updates => { const asked = updates.check(true); off(updates); return asked }, updates => { off(updates); return updates.check(true) }]) {
    const joined = await run(act)
    assert.deepEqual([joined.notice, joined.manual, joined.phase], [false, true, 'available'])
  }
})

test('after an update the previous version stays available, and only that one', async t => {
  const releases = { 'v0.5.7': {}, 'v0.5.6': {}, 'v0.5.5': {} }
  const { updates, create, folder } = setup(t, releases)
  updates.offerBack()
  assert.equal(updates.state.phase, 'idle')
  mkdirSync(join(folder, 'v0.5.4'))
  mkdirSync(join(folder, 'v0.5.6'))
  await updates.check(true)
  await updates.download()
  await updates.prepare()
  updates.installing()

  const next = create({ tag: 'v0.5.7' })
  assert.deepEqual(next.state, { phase: 'updated', back: false })
  assert.equal(next.previous, 'v0.5.6')
  assert.deepEqual(readdirSync(folder).sort(), ['updates.json', 'v0.5.6', 'v0.5.7'])
  next.offerBack()
  assert.deepEqual(next.state, { phase: 'confirm', back: true, target: 'v0.5.6' })
  await next.download()
  assert.equal(next.state.phase, 'ready')
  assert.equal(next.state.release.tag, 'v0.5.6')
  await next.prepare()
  next.installing()

  const returned = create()
  assert.deepEqual(returned.state, { phase: 'updated', back: true })
  assert.equal(returned.previous, undefined)
  await returned.check(false)
  assert.equal(returned.state.phase, 'latest', 'the version just left is not offered again')
})

test('an interrupted installation is reported once and the current version stays', async t => {
  const { updates, create } = setup(t, { 'v0.5.7': {} })
  await updates.check(true)
  await updates.download()
  await updates.prepare()
  updates.installing()
  assert.deepEqual(create().state, { phase: 'idle', error: 'unfinished' })
  assert.deepEqual(create().state, { phase: 'idle' })
})

test('damaged settings fall back to stable daily checks and never name another version', t => {
  const folder = mkdtempSync(join(tmpdir(), 'Kakapo settings '))
  for (const text of ['{', '[]', 'null', '{"previous":"../x","pending":{"tag":"v9"},"preview":"yes","checked":"now"}']) {
    writeFileSync(join(folder, 'updates.json'), text)
    const { updates } = setup(t, {}, { folder })
    assert.deepEqual(updates.preferences, { automatic: true, preview: false })
    assert.equal(updates.previous, undefined)
    assert.equal(updates.due, true)
  }
})

test('installed copies are recognised by the names electron-builder gives them', () => {
  const root = new URL('../', import.meta.url)
  const { name, build } = JSON.parse(readFileSync(new URL('package.json', root), 'utf8'))
  const { productName } = build
  // Neither package overrides its program, folder or package name, which would change the paths below.
  for (const options of [build, build.win, build.nsis, build.linux, build.deb]) {
    for (const key of ['executableName', 'packageName', 'uninstallDisplayName', 'perMachine']) assert.equal(options[key], undefined)
  }
  // Checked against the installer's own template where the packaging tools are installed. The main CI job has only Node.
  const template = new URL('node_modules/app-builder-lib/templates/nsis/common.nsh', root)
  if (existsSync(template)) assert.ok(readFileSync(template, 'utf8').includes('!define UNINSTALL_FILENAME "Uninstall ${PRODUCT_FILENAME}.exe"'))
  const seen = []
  const record = path => seen.push(path.replaceAll('\\', '/')) > 0
  assert.equal(installed('win32', 'x64', `C:/Kakapo/${productName}.exe`, {}, record), true)
  assert.equal(installed('linux', 'x64', `/opt/${productName}/${name}`, {}, record), true)
  assert.deepEqual(seen, [`C:/Kakapo/Uninstall ${productName}.exe`, `/var/lib/dpkg/info/${name}.list`])
})

test('only installed x64 packages update themselves', () => {
  const windows = 'C:/Users/鸮/AppData/Local/Programs/kakapo-desktop/Kakapo Preview.exe'
  const linux = '/opt/Kakapo Preview/kakapo-desktop'
  assert.equal(installed('win32', 'x64', windows, {}, path => path.replaceAll('\\', '/').endsWith('kakapo-desktop/Uninstall Kakapo Preview.exe')), true)
  assert.equal(installed('win32', 'x64', windows, {}, () => false), false)
  assert.equal(installed('linux', 'x64', linux, {}, path => path === '/var/lib/dpkg/info/kakapo-desktop.list'), true)
  assert.equal(installed('linux', 'x64', linux, { APPIMAGE: '/tmp/Kakapo.AppImage' }, () => true), false)
  assert.equal(installed('linux', 'x64', '/home/me/linux-unpacked/kakapo-desktop', {}, () => true), false)
  assert.equal(installed('linux', 'arm64', linux, {}, () => true), false)
  assert.equal(installed('darwin', 'x64', '/Applications/Kakapo.app', {}, () => true), false)
})

test('installers start without a shell and report how they ended', async () => {
  const start = (platform, event, value) => {
    const calls = []
    const done = runInstaller(platform, join('/tmp', 'a b.pkg'), 'f'.repeat(64), (...args) => {
      calls.push(args)
      const child = Object.assign(new EventEmitter(), { unref() {} })
      setImmediate(() => child.emit(event, value))
      return child
    })
    return done.then(() => calls[0], error => error.code)
  }
  const [program, args, options] = await start('win32', 'spawn')
  assert.equal(program, join('/tmp', 'a b.pkg'))
  assert.deepEqual(args, ['/S', '--updated', '--force-run'])
  assert.equal(options.shell, false)
  assert.equal(options.detached, true)
  assert.equal(await start('win32', 'error', Error('blocked')), 'installer')
  const linux = await start('linux', 'close', 0)
  assert.equal(linux[0], '/usr/bin/pkexec')
  assert.deepEqual(linux[1].slice(-2), [join('/tmp', 'a b.pkg'), 'f'.repeat(64)])
  for (const [code, error] of [[126, 'declined'], [127, 'permission'], [90, 'damaged'], [91, 'installer'], [null, 'installer']])
    assert.equal(await start('linux', 'close', code), error)
  assert.equal(await start('linux', 'error', Error('no pkexec')), 'permission')
})

test('the Linux script installs only its own verified copy', { skip: process.platform === 'win32' }, t => {
  const tmp = mkdtempSync(join(tmpdir(), "Kakapo '$(touch x) "))
  t.after(() => rmSync(tmp, { recursive: true, force: true }))
  const file = join(tmp, 'a b.deb')
  const log = join(tmp, 'log')
  writeFileSync(file, 'package')
  // apt-get is replaced. It records what it was given and that the copy could be read.
  writeFileSync(join(tmp, 'apt-get'), '#!/bin/sh\nfor last; do :; done\nprintf "%s\\n" "$@" > "$LOG"\ncat "$last" >> "$LOG"\nexit "${APT:-0}"\n')
  if (spawnSync('sh', ['-c', 'command -v sha256sum']).status)
    writeFileSync(join(tmp, 'sha256sum'), '#!/bin/sh\nexec shasum -a 256 "$@"\n', { mode: 0o755 })
  chmodSync(join(tmp, 'apt-get'), 0o755)
  const run = (hash, env = {}) => spawnSync('/bin/sh', ['-c', linuxScript, 'kakapo-update', file, hash],
    { cwd: tmp, env: { ...process.env, LOG: log, ...env, PATH: tmp + ':' + process.env.PATH }, encoding: 'utf8' })
  assert.equal(run('0'.repeat(64)).status, 90)
  assert.equal(existsSync(log), false)
  const result = run(sha('package'))
  assert.equal(result.status, 0, result.stderr)
  const lines = readFileSync(log, 'utf8').split('\n')
  assert.ok(lines.includes('--reinstall') && lines.includes('--allow-downgrades'))
  assert.equal(lines.at(-1), 'package')
  const copy = lines.at(-2)
  assert.match(copy, /^\/var\/tmp\/kakapo-update\.\w+\/kakapo\.deb$/)
  assert.equal(existsSync(copy), false, 'the copy is removed')
  assert.equal(run(sha('package'), { APT: '100' }).status, 91)
  assert.equal(existsSync(join(tmp, 'x')), false)
})

test('every step is explained in both languages and offers a way out', () => {
  const release = { tag: 'v0.5.7', notes: 'Notes', name: 'n', size: 2e8, sha256: '' }
  const states = [{ phase: 'idle' }, { phase: 'checking' }, { phase: 'latest' }, { phase: 'available', release }, { phase: 'confirm', back: true, target: 'v0.5.5' },
    { phase: 'downloading', release, received: 5e7 }, { phase: 'ready', release }, { phase: 'ready', back: true, release }, { phase: 'updated' },
    ...['network', 'signature', 'manifest', 'missing', 'damaged', 'space', 'busy', 'declined', 'permission', 'installer', 'unfinished', 'other']
      .map(error => ({ phase: 'ready', release, error }))]
  for (const state of states) {
    const [en, zh] = [false, true].map(chinese => updateView(state, 'v0.5.6', 'linux', chinese))
    assert.ok(en.title && zh.title && en.title !== zh.title)
    assert.match(zh.title + zh.detail, /[\u4e00-\u9fff]/)
    assert.doesNotMatch(en.title + en.detail + en.buttons.map(button => button.label), /[\u4e00-\u9fff]|undefined/)
    assert.deepEqual(en.buttons.map(button => button.id), zh.buttons.map(button => button.id))
    assert.ok(en.buttons.some(button => ['close', 'cancel'].includes(button.id)))
  }
  assert.equal(updateView({ phase: 'downloading', release, received: 5e7 }, 'v0.5.6', 'win32', false).progress, 0.25)
  assert.match(updateView({ phase: 'ready', release }, 'v0.5.6', 'linux', false).detail, /password/)
  assert.doesNotMatch(updateView({ phase: 'ready', release }, 'v0.5.6', 'win32', false).detail, /password/)
  assert.deepEqual(updateView({ phase: 'installing', release }, 'v0.5.6', 'win32', false).buttons, [])
})
