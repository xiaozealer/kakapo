// Browsers and older desktop shells keep the path field without a Browse button.
function picker() {
  const host = window as Window & { kakapoDesktop?: { pickModelFolder?: () => Promise<string | null> } }
  const electron = host.kakapoDesktop?.pickModelFolder
  if (typeof electron === 'function') return electron
  const mac = host.webkit?.messageHandlers?.pickModelFolder
  if (typeof mac?.postMessage === 'function') return () => mac.postMessage(null)
}

export function canPickModelFolder(): boolean {
  return !!picker()
}

export async function pickModelFolder(): Promise<string | null> {
  const path = await picker()?.()
  return typeof path === 'string' && path.length ? path : null
}
