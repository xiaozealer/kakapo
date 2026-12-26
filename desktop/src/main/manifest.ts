import { createPublicKey, verify } from 'node:crypto'

// What a release has to prove before this app downloads or runs any of it. No Electron imports, so tests and the build
// configuration can use the same rules.
export type Release = { tag: string; notes: string; name: string; size: number; sha256: string }
export type Identity = { key: string; tag: string }
export const manifestName = 'kakapo-update.json'
const maxAsset = 4 * 1024 ** 3

export class UpdateError extends Error {
  code: string
  constructor(code: string) { super(code); this.code = code }
}

const tagPattern = /^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z][0-9A-Za-z-]*(?:\.[0-9A-Za-z-]+)*))?$/
export const validTag = (tag: unknown): tag is string => typeof tag === 'string' && tag.length <= 64 && tagPattern.test(tag)
export const isPreview = (tag: string) => tag.includes('-')

/** Semver precedence: a preview comes before its final release, and preview.10 after preview.9. */
export function compareTags(a: string, b: string) {
  const [x, y] = [a, b].map(tag => {
    const match = validTag(tag) && tagPattern.exec(tag)
    if (!match) throw Error('Invalid version tag')
    return { core: match.slice(1, 4), suffix: match[4]?.split('.') }
  })
  const numbers = (m: string, n: string) => m.length - n.length || (m < n ? -1 : m > n ? 1 : 0)
  for (let i = 0; i < 3; i++) {
    const order = numbers(x.core[i], y.core[i])
    if (order) return Math.sign(order)
  }
  if (!x.suffix || !y.suffix) return Number(!x.suffix) - Number(!y.suffix)
  for (let i = 0; i < Math.max(x.suffix.length, y.suffix.length); i++) {
    const [m, n] = [x.suffix[i], y.suffix[i]]
    if (m === undefined || n === undefined) return m === undefined ? -1 : 1
    const [p, q] = [m, n].map(part => /^\d+$/.test(part))
    const strip = (part: string) => part.replace(/^0+(?=\d)/, '')
    const order = p && q ? numbers(strip(m), strip(n)) : p !== q ? (p ? -1 : 1) : m < n ? -1 : m > n ? 1 : 0
    if (order) return Math.sign(order)
  }
  return 0
}

function decode(value: unknown) {
  if (typeof value !== 'string') throw new UpdateError('signature')
  const bytes = Buffer.from(value, 'base64')
  if (bytes.toString('base64') !== value) throw new UpdateError('signature')
  return bytes
}

function publicKey(key: string) {
  const raw = decode(key)
  if (raw.length !== 32) throw new UpdateError('signature')
  // The fixed SubjectPublicKeyInfo prefix for a raw Ed25519 key.
  return createPublicKey({ key: Buffer.concat([Buffer.from('302a300506032b6570032100', 'hex'), raw]), format: 'der', type: 'spki' })
}

/** The build's pinned key and release tag. The app version alone cannot tell two previews apart. */
export function updateIdentity(key: string | undefined, tag: string | undefined, version: string): Identity | null {
  if (!key) return null
  try { publicKey(key) } catch { throw Error('KAKAPO_UPDATE_PUBLIC_KEY must be a raw 32-byte Ed25519 key in base64.') }
  if (!validTag(tag)) throw Error('Set KAKAPO_UPDATE_TAG to the release tag when KAKAPO_UPDATE_PUBLIC_KEY is set.')
  if (tag !== 'v' + version && !tag.startsWith('v' + version + '-'))
    throw Error(`KAKAPO_UPDATE_TAG ${tag} does not match version ${version} in package.json.`)
  return { key, tag }
}

export function assetName(tag: string, platform: string) {
  const suffix = { win32: 'Windows-x64-Desktop-Experimental.exe', linux: 'Linux-x86_64-Desktop-Experimental.deb' }[platform]
  if (!suffix) throw Error('No desktop package for ' + platform)
  return `Kakapo-${tag}-${suffix}`
}

/** Check the signature over the exact payload bytes, then read this platform's file. Null if it has none. */
export function readManifest(text: string, key: string, tag: string, platform: string): Release | null {
  let bytes
  try {
    const outer = JSON.parse(text)
    bytes = decode(outer?.payload)
    const signature = decode(outer.signature)
    if (signature.length !== 64 || !verify(null, bytes, publicKey(key), signature)) throw 0
  } catch { throw new UpdateError('signature') }
  let payload
  try { payload = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes)) }
  catch { throw new UpdateError('manifest') }
  const assets = payload?.assets
  const sound = payload?.schema === 1 && payload.tag === tag && typeof payload.notes === 'string'
    && payload.notes.length <= 65536 && Array.isArray(assets) && assets.length > 0 && assets.length <= 50
    && assets.every(asset => typeof asset?.name === 'string' && /^[A-Za-z0-9._-]{1,200}$/.test(asset.name)
      && Number.isSafeInteger(asset.size) && asset.size > 0 && asset.size <= maxAsset
      && typeof asset.sha256 === 'string' && /^[0-9a-f]{64}$/.test(asset.sha256))
    && new Set(assets.map(asset => asset.name)).size === assets.length
  if (!sound) throw new UpdateError('manifest')
  const asset = assets.find(({ name }: { name: string }) => name === assetName(tag, platform))
  return asset ? { tag, notes: payload.notes, name: asset.name, size: asset.size, sha256: asset.sha256 } : null
}

const repository = 'xiaozealer/kakapo'
export const listURL = `https://api.github.com/repos/${repository}/releases?per_page=50`
export const releasesPage = `https://github.com/${repository}/releases`
export const assetURL = (tag: string, name: string) => `${releasesPage}/download/${tag}/${name}`

/** Requests and redirects the updater may make. GitHub serves release files from its own storage hosts. */
export function updateResource(url: string) {
  try {
    const { protocol, host, pathname, username, password } = new URL(url)
    return protocol === 'https:' && !username && !password && (host === 'api.github.com' && url === listURL
      || host === 'github.com' && pathname.startsWith(`/${repository}/releases/download/`)
      || host === 'release-assets.githubusercontent.com' || host === 'objects.githubusercontent.com')
  } catch { return false }
}
