import type { BrowserWindow } from 'electron'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { canRestart, flush } from './studio.ts'

// Opt-in only for the disposable smoke workspace. Capture the app content, never the desktop.
const screenshots = process.env.KAKAPO_SMOKE_SCREENSHOTS

async function capture(win: BrowserWindow, name: string) {
  if (!screenshots) return
  mkdirSync(screenshots, { recursive: true })
  // Hidden windows can throttle paints enough to capture a partially opened dialog.
  win.webContents.setBackgroundThrottling(false)
  await win.webContents.executeJavaScript(`(async () => {
    await document.fonts.ready
    const paint = () => new Promise(resolve => requestAnimationFrame(resolve))
    await paint()
    const settled = Promise.allSettled(document.getAnimations()
      .filter(animation => animation.playState === 'running' && Number.isFinite(animation.effect?.getComputedTiming().endTime))
      .map(animation => animation.finished))
    await Promise.race([settled, new Promise(resolve => setTimeout(resolve, 2000))])
    await paint()
    await paint()
  })()`)
  // Give the compositor a chance to submit the new frame on software-rendered runners.
  await new Promise(resolve => setTimeout(resolve, 900))
  const image = await win.webContents.capturePage()
  if (image.isEmpty()) throw Error('Empty screenshot: ' + name)
  writeFileSync(join(screenshots, name + '.png'), image.toPNG())
}

export async function captureSetup(win: BrowserWindow) {
  if (!screenshots) return
  await capture(win, 'setup')
}

async function captureSample(win: BrowserWindow) {
  if (!screenshots) return
  const example = readFileSync(join(process.env.GITHUB_WORKSPACE || process.cwd(), 'docs/media/last-train.vsproj'), 'base64')
  await win.webContents.executeJavaScript(`(async () => {
    const bytes = Uint8Array.from(atob('${example}'), ch => ch.charCodeAt(0))
    await pjOpenFile(new File([bytes], 'last-train.vsproj'))
    for (let i = 0; i < 100 && !PJ.p; i++) await new Promise(resolve => setTimeout(resolve, 50))
    if (!PJ.p || !pjShown()) throw Error('Sample project did not open')
  })()`)
  // Allow time for waveform rendering and the project-open notification to clear.
  await new Promise(resolve => setTimeout(resolve, 4000))
  await capture(win, 'timeline')
  await win.webContents.executeJavaScript('openSetup()')
  await capture(win, 'models')
}

// Always called with a fresh temporary workspace. Keep this path in packaged
// builds so a target runner can check the actual renderer, preload and server.
export async function smokeTest(win: BrowserWindow, origin: string, scratch: string) {
  const page = win.webContents
  if (screenshots) {
    page.setBackgroundThrottling(false)
    await page.executeJavaScript(`(async () => {
      for (let i = 0; i < 100 && (!OWNCH || !INFO); i++) await new Promise(resolve => setTimeout(resolve, 50))
    })()`)
    const skip = 'dialog.narrator-setup[open] .sh-foot button:not(.primary)'
    // The first-run chooser is optional and loads after the initial workspace.
    if (await page.executeJavaScript(`(async () => {
      for (let i = 0; i < 100; i++) {
        if (document.querySelector('${skip}:enabled')) return true
        await new Promise(resolve => setTimeout(resolve, 50))
      }
      return false
    })()`)) {
      await capture(win, 'narrator')
      await page.executeJavaScript(`document.querySelector('${skip}')?.click()`)
    }
    await capture(win, 'studio')
  }
  writeFileSync(join(scratch, 'range.wav'), '0123456789')
  const ok = await page.executeJavaScript(`(async () => {
    if (window.require || window.process || window.kakapoSetup || !window.isSecureContext) return false
    if (typeof window.kakapoDesktop?.pickModelFolder !== 'function') throw Error('No model folder picker')
    if (await window.kakapoDesktop.updates({ action: 'status' }) !== null) throw Error('Updates must stay off in a smoke test')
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
  // An update may only restart an editor that says it is idle and saved. The first-run chooser counts as unfinished, and
  // may still be on its way.
  let idle = false
  for (let i = 0; i < 20 && !idle; i++) {
    await page.executeJavaScript("for (const dialog of document.querySelectorAll('dialog[open]')) dialog.close()")
    idle = await canRestart(win, origin)
    if (!idle) await new Promise(resolve => setTimeout(resolve, 500))
  }
  if (!idle) throw Error('An idle editor refused to restart for an update.')
  await page.executeJavaScript("document.body.append(Object.assign(document.createElement('dialog'), { id: 'smoke-open', open: true }))")
  if (await canRestart(win, origin)) throw Error('An open dialog did not put the update off.')
  await page.executeJavaScript("document.getElementById('smoke-open').remove()")
  await captureSample(win)
  console.log('Kakapo desktop smoke passed: editor, HTTPS, API, audio range, recording worklet, preferences, pending chapter save.')
}
