import { afterEach, expect, test, vi } from 'vitest'
import { canPickModelFolder, pickModelFolder } from './modelFolder'

afterEach(() => vi.unstubAllGlobals())

test('browsers and previous shells fall back to pasting a path', async () => {
  for (const host of [{}, { kakapoDesktop: {} }, { webkit: { messageHandlers: { app: {} } } }]) {
    vi.stubGlobal('window', host)
    expect(canPickModelFolder()).toBe(false)
    expect(await pickModelFolder()).toBeNull()
  }
})

test('Electron forwards the exact selected native path and no arguments', async () => {
  const path = 'D:\\Models\\语音 tests'
  const pick = vi.fn().mockResolvedValueOnce(path).mockResolvedValueOnce(null)
  vi.stubGlobal('window', { kakapoDesktop: { pickModelFolder: pick } })
  expect(canPickModelFolder()).toBe(true)
  expect(pick).not.toHaveBeenCalled()
  expect(await pickModelFolder()).toBe(path)
  expect(pick).toHaveBeenCalledWith()
  expect(await pickModelFolder()).toBeNull()
})

test('Mac uses the reply bridge and treats cancellation as no selection', async () => {
  const path = '/Volumes/External SSD/Whisper'
  const postMessage = vi.fn().mockResolvedValueOnce(path).mockResolvedValueOnce(null)
  vi.stubGlobal('window', { webkit: { messageHandlers: { pickModelFolder: { postMessage } } } })
  expect(canPickModelFolder()).toBe(true)
  expect(await pickModelFolder()).toBe(path)
  expect(postMessage).toHaveBeenCalledWith(null)
  expect(await pickModelFolder()).toBeNull()
})
