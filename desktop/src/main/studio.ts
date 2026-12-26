import { BrowserWindow, dialog, session, shell } from 'electron'
import { randomUUID } from 'node:crypto'
import { join } from 'node:path'
import type { Endpoint } from './backend.ts'
import { allowedResource, approvedLink, matchesPin, owned } from './policy.ts'

export function createStudio({ origin, fingerprint }: Endpoint, token: string, zh: boolean, updates: (request: unknown) => unknown) {
  const isolated = session.fromPartition('studio-' + randomUUID(), { cache: false })
  isolated.setCertificateVerifyProc(({ hostname, certificate }, done) => {
    done(matchesPin(hostname, certificate.data, fingerprint) ? 0 : -2)
  })
  const win = new BrowserWindow({
    width: 1420, height: 940, minWidth: 850, minHeight: 620,
    show: false, autoHideMenuBar: true, title: 'Kakapo', backgroundColor: '#17191d',
    webPreferences: {
      session: isolated, preload: join(__dirname, '../preload/index.js'),
      sandbox: true, contextIsolation: true, nodeIntegration: false, webviewTag: false,
      devTools: false, navigateOnDragDrop: false, spellcheck: false
    }
  })
  const page = win.webContents
  const id = page.id
  const trusted = () => !win.isDestroyed() && owned(page.getURL(), origin)
  isolated.webRequest.onBeforeRequest((request, done) => {
    done({ cancel: request.resourceType === 'subFrame' || !allowedResource(request.url, origin) })
  })
  isolated.webRequest.onBeforeSendHeaders((request, done) => {
    if (!owned(request.url, origin) || request.webContentsId !== id) return done({ cancel: true })
    const headers = request.requestHeaders
    for (const key of Object.keys(headers)) if (key.toLowerCase() === 'x-kakapo-desktop') delete headers[key]
    headers['X-Kakapo-Desktop'] = token
    done({ requestHeaders: headers })
  })
  isolated.webRequest.onHeadersReceived((request, done) => {
    if (request.resourceType !== 'mainFrame') return done({})
    // The shared editor still contains inline scripts, event handlers and styles.
    // Chromium loads the recorder's blob AudioWorklet under script-src.
    done({ responseHeaders: { ...request.responseHeaders, 'Content-Security-Policy': [
      "default-src 'self'; script-src 'self' 'unsafe-inline' blob:; style-src 'self' 'unsafe-inline'; " +
      "img-src 'self' data: blob:; media-src 'self' blob: data:; worker-src 'self' blob:; " +
      "object-src 'none'; frame-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ] } })
  })
  let choosingModel = false
  page.ipc.handle('studio:pick-model-folder', async event => {
    const frame = event.senderFrame
    const editor = () => trusted() && frame === page.mainFrame && frame.url === origin + '/'
    if (choosingModel || !editor() || !win.isVisible()) return null
    choosingModel = true
    try {
      const result = await dialog.showOpenDialog(win, {
        title: zh ? '选择模型目录' : 'Choose a model folder', properties: ['openDirectory']
      })
      return !result.canceled && editor() ? result.filePaths[0] ?? null : null
    } finally { choosingModel = false }
  })
  page.ipc.handle('studio:updates', (event, request) => {
    const frame = event.senderFrame
    if (!trusted() || frame !== page.mainFrame || frame.url !== origin + '/') throw Error('Not allowed')
    return updates(request)
  })
  page.on('will-frame-navigate', event => event.preventDefault())
  page.on('will-redirect', event => event.preventDefault())
  page.setWindowOpenHandler(({ url }) => {
    if (trusted() && approvedLink(url)) void shell.openExternal(url).catch(() => {})
    return { action: 'deny' }
  })
  isolated.on('will-download', (event, item, source) => {
    const url = item.getURL()
    if (!trusted() || source !== page || !(owned(url, origin) || url.startsWith('blob:' + origin + '/'))) {
      event.preventDefault()
      return
    }
    item.setSaveDialogOptions({ title: zh ? '导出文件' : 'Export from Kakapo' })
  })
  let microphone = false
  isolated.setPermissionCheckHandler((source, permission, requestingOrigin, details) =>
    microphone && source === page && trusted() && owned(requestingOrigin, origin) &&
    permission === 'media' && details.isMainFrame && details.mediaType === 'audio')
  isolated.setPermissionRequestHandler((source, permission, done, details) => {
    if (source !== page || !trusted() || !details.isMainFrame || !owned(details.requestingUrl, origin)
        || permission !== 'media' || !('mediaTypes' in details)
        || details.mediaTypes?.length !== 1 || details.mediaTypes[0] !== 'audio') return done(false)
    if (microphone) return done(true)
    void dialog.showMessageBox(win, {
      message: zh ? '允许 Kakapo 使用麦克风录音？' : 'Allow Kakapo to record from the microphone?',
      buttons: zh ? ['拒绝', '本次允许'] : ['Deny', 'Allow this session'], cancelId: 0, defaultId: 0
    }).then(({ response }) => done(microphone = response === 1 && trusted()), () => done(false))
  })
  win.once('closed', () => {
    isolated.webRequest.onBeforeSendHeaders(null)
    isolated.setCertificateVerifyProc(null)
    isolated.setPermissionRequestHandler(null)
    isolated.setPermissionCheckHandler(null)
    isolated.removeAllListeners('will-download')
    void isolated.closeAllConnections()
  })
  return win
}

export function flush(win: BrowserWindow, origin: string) {
  const page = win.webContents
  const nonce = randomUUID()
  return new Promise<boolean | undefined>(resolve => {
    const timer = setTimeout(() => finish(undefined), 30000)
    function finish(saved?: boolean) {
      clearTimeout(timer)
      if (!page.isDestroyed()) page.ipc.off('studio:flushed', reply)
      resolve(saved)
    }
    function reply(event: Electron.IpcMainEvent, request: unknown, saved: unknown) {
      if (event.senderFrame === page.mainFrame && owned(page.getURL(), origin) && request === nonce)
        finish(saved === true)
    }
    page.ipc.on('studio:flushed', reply)
    page.send('studio:flush', nonce)
  })
}

/** Only for a confirmed installation: `true` makes the editor save and then check again that nothing is running.
 * Anything but a clear yes means no. */
export async function canRestart(win: BrowserWindow, origin: string) {
  const page = win.webContents
  if (page.isDestroyed() || page.isCrashed() || !owned(page.getURL(), origin)) return false
  const answer = page.executeJavaScript('window.kakapoCanRestartForUpdate?.(true)').catch(() => false)
  let timer
  const late = new Promise<false>(resolve => { timer = setTimeout(() => resolve(false), 45000) })
  try { return await Promise.race([answer, late]) === true && !win.isDestroyed() }
  finally { clearTimeout(timer) }
}
