import { createPinia } from 'pinia'
import { afterEach, expect, test, vi } from 'vitest'
import { useStudio } from '../src/stores/studio'
import { currentProject } from '../src/features/production/workspace'
import { editor } from '../src/api/editor'

vi.mock('../src/api/editor', () => ({
  editor: {
    library: vi.fn(),
    cast: vi.fn(),
    chapter: vi.fn(),
    selected: vi.fn(),
    playing: vi.fn(),
    locale: () => 'en',
  },
}))
vi.mock('../src/api/exports', () => ({ recordings: { snapshot: vi.fn() } }))
vi.mock('../src/features/production/workspace', () => ({ currentProject: vi.fn() }))

afterEach(() => {
  vi.clearAllMocks()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

test('a covered Mac window gets one consistent snapshot even if WebKit suspends painting', () => {
  vi.useFakeTimers()
  const doc = Object.assign(new EventTarget(), { hidden: false })
  const paint = vi.fn(() => 42)
  const cancel = vi.fn()
  vi.stubGlobal('document', doc)
  vi.stubGlobal('window', { setTimeout })
  vi.stubGlobal('requestAnimationFrame', paint)
  vi.stubGlobal('cancelAnimationFrame', cancel)
  const studio = useStudio(createPinia())
  vi.clearAllMocks()
  studio.refresh('chapter')
  studio.refresh('selection')
  expect(paint).toHaveBeenCalledOnce()
  expect(editor.chapter).not.toHaveBeenCalled()
  doc.hidden = true
  doc.dispatchEvent(new Event('visibilitychange'))
  expect(cancel).toHaveBeenCalledWith(42)
  expect(editor.chapter).toHaveBeenCalledOnce()
  expect(editor.selected).toHaveBeenCalledOnce()
  for (let i = 0; i < 100; i++) studio.refresh('library')
  expect(currentProject).not.toHaveBeenCalled()
  vi.advanceTimersByTime(100)
  expect(currentProject).toHaveBeenCalledOnce()
  expect(editor.chapter).toHaveBeenCalledOnce()
  expect(paint).toHaveBeenCalledOnce()
  studio.refresh('library')
  studio.$dispose()
  doc.hidden = false
  doc.dispatchEvent(new Event('visibilitychange'))
  vi.runOnlyPendingTimers()
  expect(currentProject).toHaveBeenCalledOnce()
})
