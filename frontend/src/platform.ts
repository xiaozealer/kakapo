export const isMac = /Mac|iPhone|iPad/.test(navigator.platform)
// The name of a shortcut on this computer: ⌘K on a Mac, Ctrl+K elsewhere.
export const shortcut = (key: string) => (isMac ? `⌘${key}` : `Ctrl+${key}`)
