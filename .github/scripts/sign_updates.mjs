// Run on protected main after every installer has been promoted. Only this step gets the signing key.
import { createHash, createPrivateKey, createPublicKey, sign } from 'node:crypto'
import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { pathToFileURL } from 'node:url'
import assert from 'node:assert/strict'

const project = 'xiaozealer/kakapo'
const channel = /^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-preview(?:\.([1-9]\d*))?)?$/
const xml = s => s.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;')

export function signedFiles(release, tag, expected, dmg, privatePEM, pinned) {
  const parts = channel.exec(tag)
  assert(parts && tag.length <= 64 && parts[0] === tag && release.tag_name === tag && !release.draft, 'Unexpected version')
  const preview = tag.includes('-')
  assert.equal(preview, release.prerelease, 'Release channel mismatch')
  const key = createPrivateKey(privatePEM)
  assert.equal(key.asymmetricKeyType, 'ed25519')
  const raw = createPublicKey(key).export({format: 'jwk'}).x
  assert(Buffer.from(raw, 'base64url').toString('base64') === pinned, 'Update signing key mismatch')
  const signature = bytes => sign(null, bytes, key).toString('base64')
  const prefix = 'Kakapo-' + tag + '-'
  const assets = [
    ['mac', 'macOS-arm64.dmg'], ['win32', 'Windows-x64-Desktop-Experimental.exe'],
    ['linux', 'Linux-x86_64-Desktop-Experimental.deb']
  ].map(([platform, suffix]) => {
    const name = prefix + suffix
    const matches = release.assets.filter(asset => asset.name === name)
    assert.equal(matches.length, 1, 'Missing or duplicate ' + name)
    const asset = matches[0]
    const sha256 = expected[platform]
    assert(/^[a-f0-9]{64}$/.test(sha256) && asset.digest === 'sha256:' + sha256, 'Unexpected build digest ' + name)
    assert(asset.state === 'uploaded' && Number.isSafeInteger(asset.size) && asset.size > 0 && asset.size <= 2**32)
    return {name, size: asset.size, sha256}
  })
  const mac = assets[0]
  assert.equal(createHash('sha256').update(dmg).digest('hex'), mac.sha256)
  assert.equal(dmg.length, mac.size)
  const notes = (release.body || '').replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]/g,'').slice(0, 16000)
  const bytes = Buffer.from(JSON.stringify({schema: 1, tag, notes, assets}))
  const manifest = JSON.stringify({payload: bytes.toString('base64'), signature: signature(bytes)})
  const version = parts.slice(1,4).join('.') + (preview ? 'b' + (parts[4] || '0') : '')
  // Sparkle signs the exact UTF-8 bytes preceding the signature comment. The macOS test
  // verifies both the XML and enclosure with the pinned Sparkle sign_update tool.
  const feed = Buffer.from([
    '<?xml version="1.0" encoding="utf-8"?>',
    '<rss version="2.0" xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle"><channel>',
    '<title>Kakapo</title><sparkle:bundleIdentifier>dev.kakapo.studio</sparkle:bundleIdentifier>',
    '<item><title>Kakapo ' + tag + '</title>',
    '<sparkle:version>' + version + '</sparkle:version>',
    '<sparkle:shortVersionString>' + tag.slice(1) + '</sparkle:shortVersionString>',
    preview ? '<sparkle:channel>preview</sparkle:channel>' : '',
    '<sparkle:minimumSystemVersion>12.0</sparkle:minimumSystemVersion>',
    '<description sparkle:format="plain-text">' + xml(notes) + '</description>',
    '<enclosure url="https://github.com/' + project + '/releases/download/' + tag + '/' + mac.name +
      '" length="' + mac.size + '" type="application/octet-stream" sparkle:edSignature="' + signature(dmg) + '" />',
    '</item></channel></rss>'
  ].join('\n'))
  return {manifest, appcast: feed.toString() + '<!-- sparkle-signatures:\nedSignature: ' +
    signature(feed) + '\nlength: ' + feed.length + '\n-->\n'}
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const {TAG, RELEASE_ID, GITHUB_REPOSITORY, KAKAPO_UPDATE_PUBLIC_KEY, MAC, WINDOWS, LINUX} = process.env
  const pem = process.env.KAKAPO_UPDATE_PRIVATE_KEY
  delete process.env.KAKAPO_UPDATE_PRIVATE_KEY
  assert(GITHUB_REPOSITORY === project && channel.test(TAG) && /^\d+$/.test(RELEASE_ID))
  const gh = (...args) => execFileSync('gh', args, {encoding: 'utf8'})
  const release = JSON.parse(gh('api', 'repos/' + project + '/releases/' + RELEASE_ID))
  const name = 'Kakapo-' + TAG + '-macOS-arm64.dmg'
  gh('release', 'download', TAG, '--pattern', name, '-R', project)
  const {manifest, appcast} = signedFiles(release, TAG, {mac: MAC, win32: WINDOWS, linux: LINUX},
    readFileSync(name), pem, KAKAPO_UPDATE_PUBLIC_KEY)
  writeFileSync('kakapo-update.json', manifest)
  writeFileSync('kakapo-appcast.xml', appcast)
  gh('release', 'upload', TAG, 'kakapo-appcast.xml', 'kakapo-update.json', '--clobber', '-R', project)
}
