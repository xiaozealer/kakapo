import { createHash } from 'node:crypto'
import { createReadStream, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { open, rename, rm, statfs } from 'node:fs/promises'
import { join } from 'node:path'
import { assetURL, compareTags, type Identity, isPreview, listURL, manifestName, readManifest, type Release, UpdateError,
  validTag } from './manifest.ts'

export type Preferences = { automatic: boolean; preview: boolean }
export type State = {
  phase: 'idle' | 'checking' | 'latest' | 'available' | 'confirm' | 'downloading' | 'ready' | 'installing' | 'updated'
  release?: Release
  target?: string // the version to go back to, before its manifest is known
  back?: boolean
  received?: number
  error?: string
}
type Saved = Preferences & { checked: number; skipped?: string; previous?: string; pending?: { tag: string; from: string } }
type Options = Identity & { folder: string; platform: string; fetch: typeof fetch; changed(state: State): void; now?(): number }

const day = 24 * 3600 * 1000
const stall = 60000

/** Finds, verifies and keeps update packages. It never shows anything or runs an installer. */
export class Updates {
  state: State = { phase: 'idle' }
  #options: Options
  #saved: Saved = { automatic: true, preview: false, checked: 0 }
  #file: string
  #work?: AbortController
  #checking?: Promise<boolean>
  #manual = false

  constructor(options: Options) {
    this.#options = options
    this.#file = join(options.folder, 'updates.json')
    mkdirSync(options.folder, { recursive: true, mode: 0o700 })
    try {
      const { automatic, preview, checked, skipped, previous, pending } = JSON.parse(readFileSync(this.#file, 'utf8'))
      this.#saved = {
        automatic: automatic !== false, preview: preview === true, checked: Number.isFinite(checked) ? checked : 0,
        skipped: validTag(skipped) ? skipped : undefined, previous: validTag(previous) ? previous : undefined,
        pending: validTag(pending?.tag) && validTag(pending.from) ? pending : undefined
      }
    } catch { /* First launch, or settings that cannot be read. */ }
    this.#settle()
    this.#clean()
  }

  get tag() { return this.#options.tag }
  get preferences(): Preferences { return { automatic: this.#saved.automatic, preview: this.#saved.preview } }
  get previous() { return this.#saved.previous }
  get busy() { return ['checking', 'downloading', 'installing'].includes(this.state.phase) }
  get due() {
    const since = this.#now() - this.#saved.checked
    return this.#saved.automatic && !this.busy && (since >= day || since < 0)
  }

  setPreferences({ automatic, preview }: Preferences) {
    this.#save({ automatic, preview })
    const { phase } = this.state
    // Leaving previews withdraws one that was offered or downloaded, or is on its way. A check in progress sees the new
    // choice itself. An installation the user has confirmed goes on.
    if (phase === 'downloading' && !this.#wanted(this.state)) this.cancel()
    else if (!this.busy) this.#set(this.state)
    // Nobody is waiting for a daily check, so turning them off also stops the one that is running.
    if (!automatic && phase === 'checking' && !this.#manual) this.cancel()
  }

  reset() { if (!this.busy) this.#set({ phase: 'idle' }) }

  skip() {
    const { release, back } = this.state
    if (this.busy || !release || back) return
    this.#save({ skipped: release.tag })
    this.reset()
  }

  /** The daily check. True when there is something to tell the user, going by the preferences when it ends. */
  async automatic() {
    if (!this.due || !await this.check(false)) return false
    return this.#saved.automatic && ['available', 'ready'].includes(this.state.phase)
  }

  /** False if it failed or was stopped. Asking while a daily check is running turns that one into the user's own. */
  check(manual: boolean): Promise<boolean> {
    if (this.#checking) {
      if (manual && this.#work?.signal.aborted) return this.#checking.then(() => this.check(true))
      this.#manual ||= manual
      return this.#checking
    }
    if (this.busy) return Promise.resolve(false)
    this.#manual = manual
    return this.#checking = this.#check().finally(() => { this.#checking = undefined })
  }

  #check() {
    const { phase, release, back } = this.state
    const before: State = release && !back && (phase === 'ready' || phase === 'available') ? { phase, release } : { phase: 'idle' }
    return this.#run({ phase: 'checking' }, before, async signal => {
      let release
      let asked
      // The answer has to match the preferences now, not when the check began.
      do {
        asked = this.#question()
        release = await this.#newest(signal)
      } while (asked !== this.#question())
      signal.throwIfAborted()
      this.#save({ checked: this.#now() })
      this.#set(release ? { phase: this.#kept(release) ? 'ready' : 'available', release } : { phase: 'latest' })
    }, () => !this.#manual)
  }

  /** Going back is only ever to the version this copy was updated from. */
  offerBack() {
    if (!this.busy && this.previous) this.#set({ phase: 'confirm', back: true, target: this.previous })
  }

  async download() {
    const start = this.state
    if (start.phase !== 'available' && start.phase !== 'confirm') return
    await this.#run({ ...start, phase: 'downloading', received: 0, error: undefined }, { ...start, error: undefined }, async signal => {
      const release = start.release ?? await this.#manifest(start.target!, signal)
      if (!release) throw new UpdateError('missing')
      if (!this.#kept(release)) await this.#fetchPackage(release, signal, start)
      signal.throwIfAborted()
      this.#set({ phase: 'ready', back: start.back, release })
    })
  }

  cancel() { this.#work?.abort(new UpdateError('cancelled')) }

  /** Hash the file again just before it runs. It may have been waiting on disk since an earlier launch. */
  async prepare() {
    const { phase, release, back } = this.state
    if (phase !== 'ready' || !release) throw new UpdateError('missing')
    const file = this.#path(release)
    this.#set({ phase: 'installing', release, back })
    try {
      const hash = createHash('sha256')
      for await (const chunk of createReadStream(file)) hash.update(chunk)
      if (hash.digest('hex') === release.sha256) return { file, sha256: release.sha256 }
    } catch { /* A missing or unreadable file is handled as a damaged one. */ }
    try { rmSync(file, { force: true }) } catch { /* Downloading again replaces it. */ }
    this.#set({ phase: back ? 'confirm' : 'available', target: back ? release.tag : undefined, back, release, error: 'damaged' })
    throw new UpdateError('damaged')
  }

  /** Recorded before the installer starts, so the next launch can tell whether it worked. */
  installing() { this.#save({ pending: { tag: this.state.release!.tag, from: this.tag } }, true) }

  putOff(error: string) {
    const { release, back } = this.state
    this.#save({ pending: undefined })
    this.#set({ phase: 'ready', release, back, error })
  }

  get packagePath() { return this.state.release && this.#path(this.state.release) }

  #now() { return (this.#options.now ?? Date.now)() }
  #folder(tag: string) { return join(this.#options.folder, tag) }
  #path(release: Release) { return join(this.#folder(release.tag), release.name) }
  #question() { return `${this.#saved.preview} ${this.#manual}` }
  #wanted({ release, back }: State) { return !release || back || this.#saved.preview || !isPreview(release.tag) }

  /** Every state goes through here, including one restored after a cancelled download, so none can offer a preview that
   * the user has turned off. */
  #set(state: State) {
    const offered = state.phase === 'available' || state.phase === 'ready'
    this.state = !offered || this.#wanted(state) ? state : state.error ? { phase: 'idle', error: state.error } : { phase: 'idle' }
    this.#options.changed(this.state)
  }

  #save(change: Partial<Saved>, required = false) {
    this.#saved = { ...this.#saved, ...change }
    try {
      writeFileSync(this.#file + '.tmp', JSON.stringify(this.#saved), { mode: 0o600 })
      renameSync(this.#file + '.tmp', this.#file)
    } catch (error) {
      if (required) throw error
    }
  }

  #settle() {
    const { pending } = this.#saved
    if (!pending) return
    if (pending.tag !== this.tag) {
      this.state = { phase: 'idle', error: 'unfinished' }
      return this.#save({ pending: undefined })
    }
    const back = compareTags(pending.tag, pending.from) < 0
    // After going back, do not offer the version that was just left.
    this.#save(back ? { pending: undefined, previous: undefined, skipped: pending.from }
      : { pending: undefined, previous: pending.from })
    this.state = { phase: 'updated', back }
  }

  /** Keep the packages for this version, the one before it and newer ones. Drop the rest and partial downloads. */
  #clean() {
    try {
      for (const tag of readdirSync(this.#options.folder)) {
        if (!validTag(tag)) continue
        if (tag !== this.previous && compareTags(tag, this.tag) < 0) rmSync(this.#folder(tag), { recursive: true, force: true })
        else for (const name of readdirSync(this.#folder(tag))) {
          if (name.endsWith('.part')) rmSync(join(this.#folder(tag), name), { force: true })
        }
      }
    } catch { /* Windows may still hold the installer that just ran. The next launch tries again. */ }
  }

  #kept(release: Release) {
    try { return statSync(this.#path(release)).size === release.size } catch { return false }
  }

  async #run(during: State, before: State, task: (signal: AbortSignal) => Promise<void>, quiet = () => false) {
    const work = this.#work = new AbortController()
    this.#set(during)
    try {
      await task(work.signal)
      return true
    } catch (error) {
      const failure = work.signal.aborted ? work.signal.reason : error
      const code = failure instanceof UpdateError ? failure.code : 'network'
      this.#set(quiet() || code === 'cancelled' ? before : { ...before, error: code })
      return false
    } finally { this.#work = undefined }
  }

  async #request(url: string, signal: AbortSignal) {
    const response = await this.#options.fetch(url, {
      signal, credentials: 'omit', cache: 'no-store', headers: url === listURL ? { Accept: 'application/vnd.github+json' } : {}
    })
    if (response.status === 404) throw new UpdateError('missing')
    if (!response.ok || !response.body) throw new UpdateError('network')
    return response.body
  }

  /** Read a response up to a limit. Give up when nothing arrives for a minute, however long the whole takes. */
  async #read(url: string, limit: number, signal: AbortSignal, use: (chunk: Uint8Array) => unknown) {
    const quiet = new AbortController()
    const stop = () => quiet.abort(new UpdateError('network'))
    let timer = setTimeout(stop, stall)
    const both = AbortSignal.any([signal, quiet.signal])
    const aborted = new Promise<never>((_, reject) => both.addEventListener('abort', () => reject(both.reason), { once: true }))
    aborted.catch(() => {})
    let reader: ReadableStreamDefaultReader<Uint8Array> | undefined
    try {
      reader = (await Promise.race([this.#request(url, both), aborted])).getReader()
      for (let total = 0; ;) {
        const { done, value } = await Promise.race([reader.read(), aborted])
        if (done) return total
        clearTimeout(timer)
        timer = setTimeout(stop, stall)
        total += value.length
        if (total > limit) throw new UpdateError('damaged')
        await use(value)
      }
    } finally {
      clearTimeout(timer)
      void reader?.cancel().catch(() => {})
    }
  }

  async #text(url: string, limit: number, signal: AbortSignal) {
    const chunks: Uint8Array[] = []
    await this.#read(url, limit, signal, chunk => chunks.push(chunk))
    return Buffer.concat(chunks).toString('utf8')
  }

  async #manifest(tag: string, signal: AbortSignal) {
    const text = await this.#text(assetURL(tag, manifestName), 512 * 1024, signal)
    return readManifest(text, this.#options.key, tag, this.#options.platform)
  }

  async #newest(signal: AbortSignal) {
    let list
    try { list = JSON.parse(await this.#text(listURL, 16 * 1024 * 1024, signal)) }
    catch (error) { throw error instanceof SyntaxError ? new UpdateError('network') : error }
    if (!Array.isArray(list)) throw new UpdateError('network')
    const { preview, skipped } = this.#saved
    const tags = list.filter(release => release?.draft === false && validTag(release.tag_name)
      && (preview || release.prerelease === false && !isPreview(release.tag_name))
      && compareTags(release.tag_name, this.tag) > 0
      && Array.isArray(release.assets) && release.assets.some((asset: any) => asset?.name === manifestName && asset.state === 'uploaded'))
      .map(release => release.tag_name as string).sort((a, b) => compareTags(b, a))
    for (const tag of tags.slice(0, 5)) {
      // Never fall back to an older update because the newest was turned down.
      if (!this.#manual && tag === skipped) return null
      let release
      try { release = await this.#manifest(tag, signal) }
      catch (error) {
        // The manifest is withdrawn while a published release is rebuilt.
        if (error instanceof UpdateError && error.code === 'missing') continue
        throw error
      }
      if (release) return release
    }
    return null
  }

  async #fetchPackage(release: Release, signal: AbortSignal, start: State) {
    const folder = this.#folder(release.tag)
    mkdirSync(folder, { recursive: true, mode: 0o700 })
    const disk = await statfs(folder)
    // The installer removes the old version before unpacking the new one, so running out of space there would be worse.
    if (disk.bavail * disk.bsize < release.size * 5) throw new UpdateError('space')
    const file = this.#path(release)
    const part = file + '.part'
    const output = await open(part, 'w', 0o600)
    try {
      const hash = createHash('sha256')
      let received = 0
      let shown = 0
      this.#set({ ...start, phase: 'downloading', release, received, error: undefined })
      await this.#read(assetURL(release.tag, release.name), release.size, signal, async chunk => {
        hash.update(chunk)
        await output.writeFile(chunk)
        received += chunk.length
        if (this.#now() - shown < 200) return
        shown = this.#now()
        this.#set({ ...start, phase: 'downloading', release, received, error: undefined })
      })
      if (received !== release.size || hash.digest('hex') !== release.sha256) throw new UpdateError('damaged')
      await output.sync()
      await output.close()
      await rename(part, file)
    } catch (error) {
      await output.close().catch(() => {})
      await rm(part, { force: true }).catch(() => {})
      throw (error as NodeJS.ErrnoException)?.code === 'ENOSPC' ? new UpdateError('space') : error
    }
  }
}
