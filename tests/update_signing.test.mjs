import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createHash, generateKeyPairSync } from 'node:crypto'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { spawnSync } from 'node:child_process'
import { signedFiles } from '../.github/scripts/sign_updates.mjs'
import { assetName, readManifest } from '../desktop/src/main/manifest.ts'

const { publicKey, privateKey } = generateKeyPairSync('ed25519')
const pem = privateKey.export({format: 'pem', type: 'pkcs8'})
const key = Buffer.from(publicKey.export({format: 'jwk'}).x, 'base64url').toString('base64')
const dmg = Buffer.from('disk image')
const digest = data => createHash('sha256').update(data).digest('hex')
const expected = {mac: digest(dmg), win32: digest('exe'), linux: digest('deb')}

function release(tag) {
  const assets = Object.entries(expected).map(([os, hash]) => ({
    name: os === 'mac' ? 'Kakapo-' + tag + '-macOS-arm64.dmg' : assetName(tag, os),
    size: os === 'mac' ? dmg.length : 3,
    digest: 'sha256:' + hash, state: 'uploaded'
  }))
  return {assets, tag_name: tag, body: 'Test & <notes> 🦜', prerelease: tag.includes('-'), draft: false}
}

for (const tag of ['v1.0.0-preview', 'v1.0.0-preview.2', 'v1.0.0']) {
  test('release signing matches both desktop readers for ' + tag, () => {
    const {manifest, appcast} = signedFiles(release(tag), tag, expected, dmg, pem, key)
    for (const os of ['win32', 'linux']) {
      const asset = readManifest(manifest, key, tag, os)
      assert.equal(asset.sha256, expected[os])
      assert.equal(asset.notes, release(tag).body)
    }
    assert.match(appcast, /Test &amp; &lt;notes&gt; 🦜/)
    assert.equal(appcast.includes('<sparkle:channel>preview'), tag.includes('-'))
    assert.throws(() => readManifest(manifest, key, 'v2.0.0', 'linux'), /manifest/)
    const envelope = JSON.parse(manifest)
    envelope.payload = Buffer.from('{}').toString('base64')
    assert.throws(() => readManifest(JSON.stringify(envelope), key, tag, 'linux'), /signature/)
  })
}

test('refuse unpublished, mixed, incomplete and modified releases', () => {
  const tag = 'v1.2.3'
  const data = release(tag)
  const sign = fields => signedFiles({...data, ...fields}, tag, expected, dmg, pem, key)
  assert.throws(() => sign({draft: true}))
  assert.throws(() => sign({prerelease: true}))
  assert.throws(() => sign({assets: data.assets.slice(1)}))
  assert.throws(() => sign({assets: [...data.assets, data.assets[1]]}))
  assert.throws(() => signedFiles(data, tag, expected, dmg, pem, 'wrong'))
  assert.throws(() => signedFiles(data, tag, expected, Buffer.from('changed'), pem, key))
  data.assets[1].digest = 'sha256:' + expected.linux
  assert.throws(() => sign({}))
})

const sparkle = process.env.SPARKLE_BIN
test('Sparkle verifies both the appcast and the DMG', {skip: !sparkle}, t => {
  const tag = 'v1.2.3-preview.4'
  const {appcast} = signedFiles(release(tag), tag, expected, dmg, pem, key)
  const dir = mkdtempSync(join(tmpdir(), 'test-kakapo-'))
  t.after(() => rmSync(dir, {recursive: true, force: true}))
  const xml = join(dir, 'feed.xml'), image = join(dir, 'Kakapo.dmg')
  const input = Buffer.from(privateKey.export({format: 'jwk'}).d, 'base64url').toString('base64')
  const verify = (...args) => spawnSync(join(sparkle, 'sign_update'), ['--ed-key-file', '-', '--verify', ...args], {input}).status
  writeFileSync(xml, appcast)
  writeFileSync(image, dmg)
  const signature = appcast.match(/sparkle:edSignature="([^"]+)"/)[1]
  assert.equal(verify(xml), 0)
  assert.equal(verify(image, signature), 0)
  writeFileSync(xml, appcast.replace('Test', 'Edit'))
  assert.notEqual(verify(xml), 0)
})
