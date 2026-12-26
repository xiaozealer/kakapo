// Two real packages on a disposable Actions runner. Only the release server and the Linux
// authorization prompt are substituted. Never use production keys or publish these versions.
import assert from 'node:assert/strict'
import { execFileSync, spawn } from 'node:child_process'
import { createHash, generateKeyPairSync, sign } from 'node:crypto'
import { appendFileSync, createReadStream, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { Readable } from 'node:stream'
import { assetName, assetURL, listURL, manifestName } from '../src/main/manifest.ts'
import { Updates } from '../src/main/updates.ts'
import { runInstaller } from '../src/main/installer.ts'

const { platform } = process
const { RUNNER_TEMP, GITHUB_ENV, KAKAPO_UPDATE_PUBLIC_KEY: key } = process.env
assert(process.env.GITHUB_ACTIONS === 'true' && RUNNER_TEMP && GITHUB_ENV)
assert(['linux', 'win32'].includes(platform))
const base = join(RUNNER_TEMP, 'kakapo-upgrade-test')
const temporary = join(base, 'test.pem')
const pkg = 'desktop/package.json'
const original = JSON.parse(readFileSync(pkg, 'utf8')).version
const next = original.replace(/\d+$/, n => String(Number(n) + 1))
const [first, second] = ['v' + original, 'v' + next]
const action = process.argv[2]
if (action === '--init') {
  mkdirSync(base, { mode: 0o700 })
  const { privateKey, publicKey } = generateKeyPairSync('ed25519')
  writeFileSync(temporary, privateKey.export({ type: 'pkcs8', format: 'pem' }), { flag: 'wx', mode: 0o600 })
  const pub = Buffer.from(publicKey.export({ format: 'jwk' }).x, 'base64url').toString('base64')
  appendFileSync(GITHUB_ENV, 'KAKAPO_UPDATE_PUBLIC_KEY=' + pub + '\nKAKAPO_UPDATE_TAG=' + first + '\n')
} else if (action === '--build') {
  // Bump only this runner's source copy, including the version the embedded Python reports.
  const originals = new Map()
  try {
    for (const [file, prefix] of [[pkg, '"version": '], ['pyproject.toml', 'version = '], ['src/kakapo/__init__.py', '__version__ = ']]) {
      const before = readFileSync(file, 'utf8')
      originals.set(file, before)
      const after = before.replace(prefix + JSON.stringify(original), prefix + JSON.stringify(next))
      assert.notEqual(after, before, file)
      writeFileSync(file, after)
    }
    const args = platform === 'win32' ? ['--win', 'nsis'] : ['--linux', 'deb']
    execFileSync('npm', ['run', 'package', '--', ...args, '--x64'], {
      cwd: 'desktop', stdio: 'inherit', shell: platform === 'win32', env: { ...process.env, KAKAPO_UPDATE_TAG: second }
    })
  } finally {
    for (const [file, data] of originals) writeFileSync(file, data)
  }
} else {
  assert(action === undefined || action === '--back' || action === '--verify')
  const files = new Map()
  const list = []
  for (const tag of [first, second]) {
    const filter = platform === 'win32' ? /Setup.*\.exe$/ : /_amd64\.deb$/
    const matches = readdirSync('desktop/dist').filter(n => filter.test(n) && n.includes(tag.slice(1)))
    assert.equal(matches.length, 1, JSON.stringify(matches))
    const path = join('desktop/dist', matches[0])
    const hash = createHash('sha256')
    for await (const chunk of createReadStream(path)) hash.update(chunk)
    const name = assetName(tag, platform)
    const assets = [{ name, sha256: hash.digest('hex'), size: statSync(path).size }]
    const payload = Buffer.from(JSON.stringify({ schema: 1, tag, notes: 'Local test', assets }))
    const signature = sign(null, payload, readFileSync(temporary)).toString('base64')
    files.set(assetURL(tag, manifestName), () => Response.json({ payload: payload.toString('base64'), signature }))
    files.set(assetURL(tag, name), () => new Response(Readable.toWeb(createReadStream(path))))
    list.push({ tag_name: tag, draft: false, prerelease: false, assets: [{ name: manifestName, state: 'uploaded' }] })
  }
  files.set(listURL, () => Response.json(list))
  const back = action === '--back'
  // Use the installed app's profile. Only the installed executable may settle a pending update.
  const root = platform === 'win32' ? process.env.APPDATA : process.env.XDG_CONFIG_HOME
  const folder = join(root, 'kakapo-desktop', 'Updates')
  if (action) {
    const saved = JSON.parse(readFileSync(join(folder, 'updates.json'), 'utf8'))
    assert.equal(saved.pending, undefined, 'The installed app did not finish its update')
    assert.equal(saved.automatic, false)
    if (back) assert.equal(saved.previous, first)
    else assert.equal(saved.skipped, second)
  }
  const updates = new Updates({
    tag: back ? second : first, platform, key, folder,
    fetch: async url => files.get(url)(), changed: state => console.log(state.phase, state.error ?? '')
  })
  if (action === '--verify') {
    assert.equal(updates.previous, undefined)
    console.log('Confirmed rollback to ' + first)
  } else {
    if (back) {
      assert.equal(updates.previous, first)
      updates.offerBack()
    } else {
      updates.setPreferences({ automatic: false, preview: false })
      assert(await updates.check(true))
    }
    await updates.download()
    assert.equal(updates.state.phase, 'ready')
    assert.equal(updates.state.release.tag, back ? first : second)
    const { file, sha256 } = await updates.prepare()
    updates.installing()
    console.log('Installing verified package ' + file)
    if (platform === 'linux') {
      // Hosted runners have passwordless sudo and no desktop polkit agent.
      await runInstaller(platform, file, sha256, (command, args, options) => {
        assert.equal(command, '/usr/bin/pkexec')
        return spawn('sudo', ['-n', ...args], { ...options, stdio: 'inherit' })
      })
    } else {
      await runInstaller(platform, file, sha256)
    }
  }
}
