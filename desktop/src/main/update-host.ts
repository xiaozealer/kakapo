import { app, BrowserWindow, session, shell } from 'electron'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { runInstaller } from './installer.ts'
import { type Identity, releasesPage, updateResource, UpdateError } from './manifest.ts'
import { type Action, updateView } from './update-view.ts'
import { Updates } from './updates.ts'

type Hooks = {
  zh: boolean
  /** Save and close Studio. False keeps it open and puts the update off. */
  release(): Promise<boolean>
  /** Show the setup window again after Studio closed but the installer could not finish. */
  resume(): void
  quit(): void
}

// In memory, with no cookies or cache. Redirects pass through the same check as the first request.
function updateFetch(): typeof fetch {
  const isolated = session.fromPartition('kakapo-updates', { cache: false })
  isolated.setUserAgent('Kakapo-Updater')
  isolated.setPermissionRequestHandler((_page, _permission, done) => done(false))
  isolated.webRequest.onBeforeRequest(({ url }, done) => done({ cancel: !updateResource(url) }))
  return isolated.fetch.bind(isolated) as typeof fetch
}

export function createUpdateHost(identity: Identity, { zh, release, resume, quit }: Hooks) {
  // Read now. On Linux the running program's own path changes once the package replaces it.
  const program = process.execPath
  const { platform } = process
  let win: BrowserWindow | undefined
  let applying = false
  const updates = new Updates({
    ...identity, folder: join(app.getPath('userData'), 'Updates'), platform, fetch: updateFetch(), changed: draw
  })

  function draw() {
    if (!win || win.isDestroyed()) return
    const view = updateView(updates.state, updates.tag, platform, zh)
    win.setTitle(view.title)
    win.setProgressBar(view.progress === null ? -1 : view.progress < 0 ? 2 : view.progress)
    win.webContents.send('update:view', view)
  }

  function show(focus = true) {
    if (win && !win.isDestroyed()) return focus ? win.show() : win.showInactive()
    const file = join(__dirname, '../renderer/update.html')
    const created = win = new BrowserWindow({
      width: 480, height: 420, minWidth: 420, minHeight: 300, show: false, autoHideMenuBar: true, maximizable: false,
      fullscreenable: false, backgroundColor: '#121917', webPreferences: {
        sandbox: true, nodeIntegration: false, contextIsolation: true, devTools: false,
        preload: join(__dirname, '../preload/index.js')
      }
    })
    const page = created.webContents
    page.setWindowOpenHandler(() => ({ action: 'deny' }))
    page.on('will-frame-navigate', event => event.preventDefault())
    page.ipc.on('update:action', (event, action) => {
      if (event.senderFrame === page.mainFrame && page.getURL() === pathToFileURL(file).href) act(action)
    })
    created.on('close', event => {
      // A download continues in the background and the window returns when it is ready.
      if (applying) return event.preventDefault()
      if (['confirm', 'latest', 'updated'].includes(updates.state.phase)) updates.reset()
    })
    created.once('closed', () => { if (win === created) win = undefined })
    void created.loadFile(file).then(() => {
      if (created.isDestroyed()) return
      draw()
      if (focus) created.show()
      else created.showInactive()
    }, () => {})
  }

  function act(action: Action) {
    if (applying) return
    // Only what the current view offers. A late click must not act on a state that has already changed.
    if (!updateView(updates.state, updates.tag, platform, zh).buttons.some(button => button.id === action)) return
    if (action === 'check') void updates.check(true)
    else if (action === 'download') void updates.download().then(() => { if (updates.state.phase === 'ready' || updates.state.error) show(false) })
    else if (action === 'cancel') updates.cancel()
    else if (action === 'install') void install()
    else if (action === 'show' && updates.packagePath) shell.showItemInFolder(updates.packagePath)
    else if (action === 'releases') void shell.openExternal(releasesPage).catch(() => {})
    else if (action === 'skip') { updates.skip(); win?.close() }
    else if (action === 'close') win?.close()
  }

  async function install() {
    applying = true
    let closed = false
    try {
      const { file, sha256 } = await updates.prepare()
      if (!await release()) throw new UpdateError('busy')
      closed = true
      updates.installing()
      await runInstaller(platform, file, sha256)
    } catch (error) {
      applying = false
      const code = error instanceof UpdateError ? error.code : 'installer'
      if (updates.state.phase === 'installing') updates.putOff(code)
      if (closed) resume()
      return show()
    }
    // The Windows installer opens the new version itself.
    if (platform === 'linux') app.relaunch({ execPath: program, args: [] })
    quit()
  }

  async function automatic() {
    if (!applying && await updates.automatic()) show(false)
  }

  return {
    get applying() { return applying },
    get previous() { return updates.previous },
    get preferences() { return updates.preferences },
    setPreferences: updates.setPreferences.bind(updates),
    show,
    status: () => ({ version: updates.tag.slice(1), ...updates.preferences }),
    async check() {
      show()
      if (!applying) await updates.check(true)
    },
    back() {
      if (applying) return show()
      updates.offerBack()
      show()
    },
    start() {
      if (updates.state.phase === 'updated' || updates.state.error) show(false)
      setTimeout(() => void automatic(), 15000).unref()
      setInterval(() => void automatic(), 3600 * 1000).unref()
    }
  }
}

export type UpdateHost = ReturnType<typeof createUpdateHost>

/** The editor may ask for the status, a check or a change of preferences. It cannot download, install or go back. */
export async function updateRequest(host: UpdateHost | undefined, request: any) {
  if (!host) return null
  if (request?.action === 'check') await host.check()
  else if (request?.action === 'preferences') {
    const { automatic, preview } = request
    if (typeof automatic !== 'boolean' || typeof preview !== 'boolean') throw Error('Invalid update preferences')
    host.setPreferences({ automatic, preview })
  } else if (request?.action !== 'status') throw Error('Invalid update request')
  return host.status()
}
