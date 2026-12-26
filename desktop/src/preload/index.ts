import { contextBridge, ipcRenderer } from 'electron'

if (location.protocol === 'file:' && location.pathname.endsWith('/update.html')) {
  contextBridge.exposeInMainWorld('kakapoUpdate', Object.freeze({
    act: (action: string) => ipcRenderer.send('update:action', action),
    onView: (callback: (view: unknown) => void) => {
      ipcRenderer.on('update:view', (_event, view) => callback(view))
    }
  }))
} else if (location.protocol === 'file:') {
  contextBridge.exposeInMainWorld('kakapoSetup', Object.freeze({
    windows: process.platform === 'win32',
    browse: () => ipcRenderer.invoke('setup:browse'),
    start: (config: unknown) => ipcRenderer.send('setup:start', config),
    update: (action: 'check' | 'back') => ipcRenderer.send('setup:update', action),
    onStatus: (callback: (status: unknown) => void) => {
      ipcRenderer.on('setup:status', (_event, status) => callback(status))
    }
  }))
} else {
  type Flush = () => Promise<boolean>
  let flush: Flush | undefined
  contextBridge.exposeInMainWorld('kakapoDesktop', Object.freeze({
    pickModelFolder: () => ipcRenderer.invoke('studio:pick-model-folder'),
    updates: (request: unknown) => ipcRenderer.invoke('studio:updates', request),
    onBeforeClose(callback: Flush) {
      if (typeof callback !== 'function') throw TypeError('Expected a save callback')
      flush = callback
      return () => { if (flush === callback) flush = undefined }
    }
  }))
  ipcRenderer.on('studio:flush', async (_event, nonce: string) => {
    if (!flush) return
    let saved = false
    try { saved = (await flush()) === true }
    catch { saved = false }
    finally { ipcRenderer.send('studio:flushed', nonce, saved) }
  })
}
