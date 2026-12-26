import { app, BrowserWindow, dialog, Menu, powerMonitor, shell } from 'electron'
import { mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { bundledLaunch, localLaunch, startBackend } from './backend.ts'
import { installed } from './installer.ts'
import { type Identity, releasesPage } from './manifest.ts'
import { captureSetup, smokeTest } from './smoke.ts'
import { canRestart, createStudio, flush } from './studio.ts'
import { createUpdateHost, type UpdateHost, updateRequest } from './update-host.ts'

// Set by the build. Null unless the release pinned an update key.
declare const __UPDATE_IDENTITY__: Identity | null

type Selection = { mode: 'native'; installation: string; workspace: string }
  | { mode: 'bundled'; workspace: string }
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
const defaultWorkspace = app.isPackaged ? join(app.getPath('userData'), 'Workspace') : ''
let setup: BrowserWindow
let studio: BrowserWindow | undefined
let studioOrigin = ''
let updates: UpdateHost | undefined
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

/** Give up the workspace and the bundled Python so an installer can replace them. Only once the editor has saved. */
async function releaseForUpdate() {
  if (ending || saving) return false
  const owner = backend
  const win = studio
  if (!owner) return true
  if (!editorReady || !win) return false
  saving = true
  try {
    if (!await canRestart(win, studioOrigin) || ending || backend !== owner) return false
    editorReady = false
    backend = studio = undefined
    win.destroy()
    await owner.stop()
    return true
  } finally { saving = false }
}

function setMenu() {
  const t = (en: string, cn: string) => zh ? cn : en
  const preferences = updates?.preferences
  function toggle(name: 'automatic' | 'preview') {
    updates!.setPreferences({ ...preferences!, [name]: !preferences![name] })
    setMenu()
  }
  const releases = () => void shell.openExternal(releasesPage).catch(() => {})
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    { role: 'editMenu' }, { role: 'windowMenu' },
    { role: 'help', submenu: preferences ? [
      { label: t('Check for Updates…', '检查更新…'), click: () => void updates!.check() },
      { label: t('Check Automatically Every Day', '每天自动检查'), type: 'checkbox', checked: preferences.automatic, click: () => toggle('automatic') },
      { label: t('Include Preview Versions', '包括预览版本'), type: 'checkbox', checked: preferences.preview, click: () => toggle('preview') },
      ...(updates!.previous ? [{ label: t(`Go Back to ${updates!.previous}…`, `恢复到 ${updates!.previous}…`), click: () => updates!.back() }] : []),
      { type: 'separator' }, { label: t('Kakapo Releases', 'Kakapo 发布页面'), click: releases }
    ] : [{ label: t('Kakapo Releases', 'Kakapo 发布页面'), click: releases }] }
  ]))
}

function status(busy: boolean, error = '') {
  let previous
  if (!busy && !error) {
    try { previous = JSON.parse(readFileSync(locationFile, 'utf8')) } catch { /* first launch */ }
  }
  setup.webContents.send('setup:status', { busy, error, previous, defaultWorkspace, updates: updates && { back: updates.previous } })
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

function launchPlan(selection: Selection) {
  const { mode, workspace } = selection
  if (mode === 'bundled') {
    if (!app.isPackaged) throw Error('The bundled editor requires a packaged app.')
    if (workspace === defaultWorkspace) mkdirSync(workspace, { recursive: true, mode: 0o700 })
    return bundledLaunch(process.resourcesPath, workspace)
  }
  const { installation } = selection
  if (mode !== 'native') throw Error('Unknown editor mode.')
  const plan = localLaunch(installation, workspace)
  if (!smoke && process.platform === 'win32' &&
      plan.workspace.toLowerCase() === realpathSync.native(installation).toLowerCase())
    throw Error('Select a separate native Windows test workspace.')
  return plan
}

async function open(selection: Selection) {
  if (backend || ending || updates?.applying) return
  status(true)
  let owner: ReturnType<typeof startBackend> | undefined
  try {
    const plan = launchPlan(selection)
    if (smoke) console.log('Starting Studio with ' + selection.mode + ' editor.')
    owner = backend = startBackend(plan, app.getVersion())
    const endpoint = await owner.ready
    if (smoke) console.log('Studio backend ready.')
    if (ending) return
    studioOrigin = endpoint.origin
    const win: BrowserWindow = studio = createStudio(endpoint, owner.token, zh, async request => {
      const result = await updateRequest(updates, request)
      setMenu()
      return result
    })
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
      await smokeTest(win, endpoint.origin, plan.workspace)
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
  const eligible = app.isPackaged && __UPDATE_IDENTITY__ && installed(process.platform, process.arch, process.execPath)
  if (smoke && process.env.KAKAPO_EXPECT_UPDATER === '1' && !eligible)
    throw Error('The installer did not produce an updatable desktop app.')
  if (!smoke && eligible && __UPDATE_IDENTITY__)
    updates = createUpdateHost(__UPDATE_IDENTITY__, {
      zh, release: releaseForUpdate, resume: () => status(false), quit: () => void exit()
    })
  setMenu()
  // The AppImage launcher adds this switch where Linux blocks the sandbox, as Ubuntu 24.04 does. The .deb has permission.
  if (app.commandLine.hasSwitch('no-sandbox')) {
    if (smoke) throw Error('Chromium started without its sandbox.')
    const { response } = await dialog.showMessageBox({
      type: 'warning', message: zh ? 'Kakapo 的安全沙盒未启用' : "Kakapo's security sandbox is off",
      detail: zh ? '此系统不允许 AppImage 使用沙盒。请改用 .deb 安装包以启用沙盒。您也可以继续，但编辑器窗口的保护会减少。' :
        'This system does not let the AppImage use the sandbox. Install the .deb package to turn it on. You can continue without it, but the editor window will have less protection.',
      buttons: zh ? ['退出', '不使用沙盒继续'] : ['Quit', 'Continue without sandbox'], defaultId: 0, cancelId: 0
    })
    if (response !== 1) return exit()
  }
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
    if (!trusted(event)) return
    if (smoke && (!app.isPackaged || selection?.mode !== 'bundled' || selection.workspace !== defaultWorkspace))
      return void exit(1)
    void open(selection)
  })
  page.ipc.on('setup:update', (event, action) => {
    if (!trusted(event)) return
    if (action === 'check') void updates?.check()
    else if (action === 'back') updates?.back()
  })
  setup.on('close', event => {
    event.preventDefault()
    if (updates?.applying) return
    if (editorReady && studio) studio.close()
    else void exit()
  })
  powerMonitor.on('resume', () => backend?.ping())
  await setup.loadFile(file)
  status(false)
  updates?.start()
  if (smoke) {
    if (!await page.executeJavaScript("!!window.kakapoSetup && !window.kakapoDesktop && !!document.forms[0].onsubmit"))
      throw Error('Setup page did not initialize.')
    if (app.isPackaged) {
      // Exercise the same first launch as a new user, including form validation.
      const valid = await page.executeJavaScript(`(async () => {
        const form = document.forms[0]
        for (let i = 0; i < 50 && form.hidden; i++) await new Promise(resolve => setTimeout(resolve, 50))
        const modes = Array.from(form.querySelectorAll('option'), option => option.value)
        if (modes.join(',') !== 'bundled,native') return false
        if (form.hidden || !form.checkValidity() || new FormData(form).has('installation')) return false
        return true
      })()`)
      if (!valid) throw Error('Bundled Studio was not ready on first launch.')
      await captureSetup(setup)
      await page.executeJavaScript('document.forms[0].requestSubmit()')
      return
    }
    const installation = process.env.KAKAPO_TEST_INSTALLATION || join(app.getAppPath(), '..')
    return open({ mode: 'native', installation, workspace: scratch })
  }
}

if (!app.requestSingleInstanceLock()) app.exit(smoke ? 1 : 0)
else {
  app.on('second-instance', () => {
    if (updates?.applying) return updates.show()
    const active = editorReady && studio ? studio : setup
    if (!active) return
    if (active.isMinimized()) active.restore()
    active.show()
    active.focus()
  })
  app.on('before-quit', event => {
    if (ending) return
    event.preventDefault()
    if (updates?.applying) return
    if (editorReady && studio) studio.close()
    else void exit()
  })
  app.on('window-all-closed', () => {})
  app.whenReady().then(start).catch(error => { console.error(error.message); void exit(1) })
  if (smoke) {
    // Avoid native error dialogs blocking an unattended smoke run.
    process.once('uncaughtException', error => { console.error(error); app.exit(1) })
    setTimeout(() => { console.error('Desktop smoke test timed out.'); void exit(1) }, 120000).unref()
    app.once('quit', () => {
      // Chromium may still hold profile files open on Windows.
      try { rmSync(scratch, { recursive: true, force: true, maxRetries: 2 }) }
      catch { console.warn('Could not fully remove the temporary smoke profile.') }
    })
  }
}
