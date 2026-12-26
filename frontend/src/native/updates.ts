import { dirty } from '../features/assistant/scope'

export type UpdateStatus = { version: string; automatic: boolean; preview: boolean }
export type UpdateRequest =
  { action: 'status' | 'check' } | { action: 'preferences'; automatic: boolean; preview: boolean }
type Handler = (request: UpdateRequest) => Promise<UpdateStatus | null>

export function updateHandler(): Handler | undefined {
  const host = window as Window & { kakapoDesktop?: { updates?: Handler } }
  const electron = host.kakapoDesktop?.updates
  if (typeof electron === 'function') return electron
  const mac = host.webkit?.messageHandlers?.updates
  if (typeof mac?.postMessage === 'function') return (request) => mac.postMessage(request)
}

declare function desktopUpdateBlocked(): boolean
declare function desktopSave(): Promise<boolean>

// Daily notices only observe. Only the native, user-confirmed restart can ask to flush a draft.
export function registerUpdateGuard(assistantBusy: () => boolean) {
  if (!updateHandler()) return
  const idle = () => !assistantBusy() && !desktopUpdateBlocked() && !dirty()
  window.kakapoCanRestartForUpdate = async (save = false) => {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), 8000)
    try {
      if (assistantBusy() || desktopUpdateBlocked()) return false
      if (save && !(await desktopSave())) return false
      if (!idle()) return false
      const response = await fetch('/api/desktop/update-ready', {
        cache: 'no-store',
        signal: controller.signal,
      })
      return response.ok && (await response.json()).ready === true && idle()
    } catch {
      return false
    } finally {
      clearTimeout(timer)
    }
  }
}
