import { expect, it, vi } from 'vitest'

it('new conversations start interactive unless drafts may render without a click', async () => {
  const saved = new Map<string, string>()
  vi.stubGlobal('pref', (key: string, value?: string) => {
    if (value !== undefined) saved.set(key, value)
    return saved.get(key) ?? null
  })
  const { defaultMode, useDraftsWithoutClick } = await import('./preferences')
  expect(defaultMode()).toBe('interactive')
  useDraftsWithoutClick().value = true
  expect(saved.get('assistantDraftsWithoutClick')).toBe('on')
  expect(defaultMode()).toBe('autonomous')
  useDraftsWithoutClick().value = false
  expect(defaultMode()).toBe('interactive')
  vi.unstubAllGlobals()
})
