import type { BrowserWindow } from 'electron'
import { readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { flush } from './studio.ts'

// Always called with a fresh temporary workspace. Keep this path in packaged
// builds so a target runner can check the actual renderer, preload and server.
export async function smokeTest(win: BrowserWindow, origin: string, scratch: string) {
  const page = win.webContents
  writeFileSync(join(scratch, 'range.wav'), '0123456789')
  const ok = await page.executeJavaScript(`(async () => {
    if (window.require || window.process || window.kakapoSetup || !window.isSecureContext) return false
    const state = await fetch('/api/desktop/state')
    const info = await fetch('/api/info')
    const range = await fetch('/audio?path=range.wav', { headers: { Range: 'bytes=3-5' } })
    if (range.status !== 206 || await range.text() !== '345') throw Error('Range status ' + range.status)
    for (let i = 0; i < 65 && (!desktopState || !OWNCH || !INFO); i++) await new Promise(r => setTimeout(r, 50))
    if (!desktopState || !OWNCH || !INFO || !state.ok || !info.ok || (await state.json()).version !== 1)
      throw Error('Startup failed ' + JSON.stringify([!!desktopState, !!OWNCH, !!INFO, state.status, info.status]))
    const ctx = new AudioContext()
    const moduleURL = URL.createObjectURL(new Blob([TAP], {type: 'application/javascript'}))
    try { await ctx.audioWorklet.addModule(moduleURL) }
    finally { URL.revokeObjectURL(moduleURL); await ctx.close() }
    pref('lang', 'zh')
    pref('timelineHeight', '220')
    pref('assistantHistoryTurns', '16')
    pref('assistantDraftsWithoutClick', 'off')
    setMode('own')
    $('src').value = 'Kakapo 录音'
    $('src').dispatchEvent(new Event('input'))
    return true
  })()`)
  if (!ok) throw Error('Studio renderer or audio range check failed.')
  // Request a save without waiting for the editor debounce.
  if (!await flush(win, origin)) throw Error('Studio save failed.')
  const saved = JSON.parse(readFileSync(join(scratch, 'work', 'desktop-state.json'), 'utf8'))
  if (saved.preferences.lang !== 'zh' || saved.preferences.timelineHeight !== '220') throw Error('Desktop state did not reach disk.')
  const text = await page.executeJavaScript("api('/api/books/' + OWN_BOOK + '/chapters/' + OWNCH.chapter.n).then(c => c.text)")
  if (text !== 'Kakapo 录音') throw Error('Closing lost a pending edit.')
  console.log('Kakapo desktop smoke passed: editor, HTTPS, API, audio range, recording worklet, preferences, pending chapter save.')
}
