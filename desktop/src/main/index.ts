import { app, BrowserWindow, dialog, Menu, powerMonitor } from 'electron'
import { mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { localLaunch, startBackend, wslLaunch } from './backend.ts'
import { smokeTest } from './smoke.ts'
import { createStudio, flush } from './studio.ts'

type Selection = { mode: 'wsl' | 'native'; installation: string; workspace: string; distro: string; user: string }
const smoke = process.argv.includes('--smoke-test')
const scratch = smoke ? mkdtempSync(join(tmpdir(), 'Kakapo preview 音频 ')) : ''
if (smoke) {
  app.setPath('userData', scratch)
  Object.assign(process.env, {
    HF_HUB_OFFLINE: '1', HF_HOME: join(scratch, 'hf'), HF_HUB_CACHE: join(scratch, 'hf', 'hub'),
    KAKAPO_MODELS: join(scratch, 'work', 'models'), KAKAPO_RUNTIMES: join(scratch, 'runtimes')
  })
}
const locationFile = join(app.getPath('userData'), 'last-workspace.json')
let setup: BrowserWindow
let studio: BrowserWindow | undefined
let backend: ReturnType<typeof startBackend> | undefined
let editorReady = false
let ending = false
let saving = false
let zh = false

async function exit(code = 0) {
  if (ending) return
  ending = true
  studio?.destroy()
  setup?.destroy()
  await backend?.stop()
  app.exit(code)
}

async function closeStudio(win: BrowserWindow, origin: string) {
  if (saving || ending) return
  saving = true
  try {
    const saved = await flush(win, origin)
    if (win.isDestroyed() || saved === false) return
    if (saved === undefined) {
      const { response } = await dialog.showMessageBox(win, {
        message: zh ? '未收到保存确认。仍然退出可能丢失更改。' : 'Studio did not confirm the save. Quitting could lose edits.',
        buttons: zh ? ['继续编辑', '强制退出'] : ['Keep editing', 'Quit anyway'], cancelId: 0, defaultId: 0
      })
      if (response !== 1) return
    }
    await exit()
  } finally { saving = false }
}

function status(busy: boolean, error = '') {
  let previous
  if (!busy && !error) {
    try { previous = JSON.parse(readFileSync(locationFile, 'utf8')) } catch { /* first launch */ }
  }
  setup.webContents.send('setup:status', { busy, error, previous })
  if (!smoke) setup.show()
}

async function recover(owner: typeof backend, reason: string) {
  if (ending || backend !== owner) return
  editorReady = false
  backend = undefined
  const win = studio
  studio = undefined
  win?.destroy()
  await owner?.stop()
  if (ending) return
  if (smoke) {
    console.error(reason)
    return exit(1)
  }
  status(false, reason)
}

async function open(selection: Selection) {
  if (backend || ending) return
  status(true)
  let owner: ReturnType<typeof startBackend> | undefined
  try {
    const { mode, workspace, installation, distro, user } = selection
    if (mode === 'wsl' && process.platform !== 'win32') throw Error('WSL2 requires Windows.')
    const plan = mode === 'wsl'
      ? wslLaunch(distro, user, installation, workspace, process.env.SystemRoot || 'C:\\Windows')
      : localLaunch(installation, workspace)
    if (!smoke && process.platform === 'win32' && mode === 'native' &&
        plan.workspace.toLowerCase() === realpathSync.native(installation).toLowerCase())
      throw Error('Select a separate native Windows test workspace.')
    owner = backend = startBackend(plan, app.getVersion())
    const endpoint = await owner.ready
    if (ending) return
    const win: BrowserWindow = studio = createStudio(endpoint, owner.token, zh)
    const page = win.webContents
    let offline = false
    let prompting = false
    const stopped = zh ? '工作室已停止。重新打开工作区可恢复已保存的草稿。' : 'Studio stopped unexpectedly. Reopen your workspace to recover saved drafts.'
    async function disconnected() {
      if (ending || prompting || backend !== owner) return
      if (!editorReady) return recover(owner, stopped)
      offline = prompting = true
      // Keep the renderer available for copying or exporting unacknowledged text.
      const { response } = await dialog.showMessageBox(win, {
        type: 'warning', message: stopped,
        detail: zh ? '保留窗口以复制未保存的文本。返回设置将关闭此窗口。' :
          'Keep the window open to copy unsaved text. Returning to setup will close it.',
        buttons: zh ? ['保留窗口', '返回设置'] : ['Keep window open', 'Return to setup'], defaultId: 0, cancelId: 0
      })
      prompting = false
      if (response === 1) await recover(owner, stopped)
    }
    void owner.exited.then(disconnected)
    page.once('render-process-gone', () => void recover(owner, zh ? '编辑器已停止。' : 'The editor closed unexpectedly. Reopen to recover saved drafts.'))
    win.on('close', event => {
      event.preventDefault()
      if (offline) void disconnected()
      else void closeStudio(win, endpoint.origin)
    })
    await win.loadURL(endpoint.origin + '/')
    if (ending || win.isDestroyed()) return
    const mounted = await page.executeJavaScript(`(async () => {
      for (let i = 0; i < 150 && !document.getElementById('studio-settings'); i++)
        await new Promise(resolve => setTimeout(resolve, 100))
      return !!document.getElementById('studio-settings') && !!window.kakapoDesktop && !!desktopState
    })()`)
    if (!mounted) throw Error('Could not open the editor. Check the installation and preserve work/desktop-state.json for recovery.')
    if (smoke) {
      await smokeTest(win, endpoint.origin, scratch)
      return exit()
    }
    // Prefill only. A saved path never authorizes starting an executable on its own.
    try { writeFileSync(locationFile, JSON.stringify(selection), { mode: 0o600 }) } catch { /* optional */ }
    editorReady = true
    setup.hide()
    win.show()
  } catch (error) {
    await recover(owner, error instanceof Error ? error.message : 'Could not open Studio.')
  }
}

async function start() {
  zh = app.getLocale().startsWith('zh')
  Menu.setApplicationMenu(Menu.buildFromTemplate([{ role: 'editMenu' }, { role: 'windowMenu' }]))
  setup = new BrowserWindow({
    width: 570, height: 640, minWidth: 480, minHeight: 570, autoHideMenuBar: true, show: false,
    backgroundColor: '#121917', webPreferences: {
      sandbox: true, nodeIntegration: false, contextIsolation: true, devTools: false,
      preload: join(__dirname, '../preload/index.js')
    }
  })
  const page = setup.webContents
  const file = join(__dirname, '../renderer/index.html')
  const trusted = (event: Electron.IpcMainEvent | Electron.IpcMainInvokeEvent) =>
    event.senderFrame === page.mainFrame && page.getURL() === pathToFileURL(file).href
  page.setWindowOpenHandler(() => ({ action: 'deny' }))
  page.on('will-frame-navigate', event => event.preventDefault())
  page.ipc.handle('setup:browse', async event => {
    if (!trusted(event) || backend) return
    const result = await dialog.showOpenDialog(setup, { properties: ['openDirectory'] })
    return result.filePaths[0]
  })
  page.ipc.on('setup:start', (event, selection) => {
    if (trusted(event) && !smoke) void open(selection)
  })
  setup.on('close', event => {
    event.preventDefault()
    if (editorReady && studio) studio.close()
    else void exit()
  })
  powerMonitor.on('resume', () => backend?.ping())
  await setup.loadFile(file)
  if (smoke) {
    if (!await page.executeJavaScript("!!window.kakapoSetup && !window.kakapoDesktop && !!document.forms[0].onsubmit"))
      throw Error('Setup page did not initialize.')
    const installation = process.env.KAKAPO_TEST_INSTALLATION || join(app.getAppPath(), '..')
    return open({ mode: 'native', installation, workspace: scratch, user: '', distro: '' })
  }
  status(false)
}

if (!app.requestSingleInstanceLock()) app.exit(smoke ? 1 : 0)
else {
  app.on('second-instance', () => {
    const active = editorReady && studio ? studio : setup
    if (!active) return
    if (active.isMinimized()) active.restore()
    active.show()
    active.focus()
  })
  app.on('before-quit', event => {
    if (ending) return
    event.preventDefault()
    if (editorReady && studio) studio.close()
    else void exit()
  })
  app.on('window-all-closed', () => {})
  app.whenReady().then(start).catch(error => { console.error(error.message); void exit(1) })
  if (smoke) {
    setTimeout(() => void exit(1), 120000).unref()
    app.once('quit', () => rmSync(scratch, { recursive: true, force: true, maxRetries: 2 }))
  }
}
