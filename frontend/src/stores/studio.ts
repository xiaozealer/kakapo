import { defineStore } from 'pinia'
import { shallowRef, onScopeDispose } from 'vue'
import { editor, type Area } from '../api/editor'
import { recordings } from '../api/exports'
import { currentProject } from '../features/production/workspace'

export const useStudio = defineStore('studio', () => {
  const library = shallowRef(editor.library()),
    cast = shallowRef(editor.cast()),
    chapter = shallowRef(editor.chapter())
  const selected = shallowRef(editor.selected()),
    audio = shallowRef(editor.playing()),
    exports = shallowRef(recordings.snapshot())
  const lang = shallowRef(editor.locale())
  const project = shallowRef(currentProject())
  const pending = new Set<Area>()
  let cancel: (() => void) | undefined
  // A batch may update hundreds of rows synchronously. Read once per paint,
  // and keep selection and audio changes independent of the chapter text.
  function refresh(area: Area) {
    pending.add(area)
    if (cancel) return
    // WebKit can suspend paints while the Mac window is covered. Jobs and
    // project changes still need to invalidate stale selections and reviews.
    if (document.hidden) {
      const timer = window.setTimeout(flush, 50)
      cancel = () => clearTimeout(timer)
    } else {
      const frame = requestAnimationFrame(flush)
      cancel = () => cancelAnimationFrame(frame)
    }
  }
  function flush() {
    cancel?.()
    cancel = undefined
    if (!pending.size) return
    const needs = (a: Area) => pending.has(a) || pending.has('all')
    lang.value = editor.locale()
    if (needs('library')) {
      library.value = editor.library()
      project.value = currentProject()
    }
    if (needs('cast')) cast.value = editor.cast()
    if (needs('chapter') || needs('cast')) chapter.value = editor.chapter()
    if (needs('selection') || needs('chapter')) selected.value = editor.selected()
    if (needs('audio')) audio.value = editor.playing()
    if (needs('exports')) exports.value = recordings.snapshot()
    pending.clear()
  }
  document.addEventListener('visibilitychange', flush)
  onScopeDispose(() => {
    document.removeEventListener('visibilitychange', flush)
    cancel?.()
  })
  return { library, cast, chapter, selected, audio, exports, lang, project, refresh, flush }
})
