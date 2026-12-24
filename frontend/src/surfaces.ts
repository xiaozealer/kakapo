import { stageProgress } from './progress'
import { h, render, type VNode } from 'vue'
import { get } from './api/editor'
import { lang } from './api/shared'
import { timelineView } from './features/timeline/controller'
import Recording from './features/recording/Recording.vue'
import { recording } from './features/recording/controller'
import Timeline from './features/timeline/Timeline.vue'
import TranscriptCuts from './features/timeline/TranscriptCuts.vue'
import CompareTakes from './features/chapters/CompareTakes.vue'
import type { Comparison } from './features/chapters/comparison'
import BookMemory from './features/chapters/BookMemory.vue'
import type { MemorySource } from './features/chapters/memory'
import TakeReview from './features/chapters/TakeReview.vue'
import LineInspector from './features/chapters/LineInspector.vue'
import VoiceAudition from './features/voices/VoiceAudition.vue'
import type { VoiceSource } from './features/voices/audition'
import type { LineSource, TakeReview as ReviewSource } from './features/chapters/review'
import ChapterReview from './features/chapters/ChapterReview.vue'
import type { ChapterReview as ChapterSource } from './features/chapters/chapterReview'
import type { Source } from './features/timeline/transcript'
import { settingsSection, type SettingsSection } from './features/models/preferences'
import Models from './features/models/Models.vue'
import ModelSearch from './features/models/ModelSearch.vue'
import { catalog, hub, type Resume } from './features/models/catalog'
import NarratorSetup from './features/models/NarratorSetup.vue'
import { revealModel } from './features/models/reveal'
import { narrationTargets, reviewed, resolved } from './features/production/inbox'
import { syncStrip } from './features/production/workspace'

// These controls are measured and focused synchronously by the native menu,
// drag and keyboard handlers. Each root is released when its host closes.
const roots = new Set<HTMLElement>()
function draw(el: HTMLElement, vnode: VNode) {
  if (!roots.has(el)) {
    el.replaceChildren()
    roots.add(el)
  }
  render(vnode, el)
}
function clear(el: HTMLElement) {
  if (roots.delete(el)) render(null, el)
}
function dialog(content: (close: () => void) => VNode) {
  const host = document.body.appendChild(document.createElement('div'))
  draw(
    host,
    content(() => {
      clear(host)
      host.remove()
    }),
  )
}
export const surfaces = {
  stageProgress,
  narrationTargets,
  reviewed,
  resolved,
  syncStrip,
  recording() {
    draw(get('edbody'), h(Recording, { v: recording() }))
  },
  timeline(el: HTMLElement, chapter: boolean) {
    draw(el, h(Timeline, { view: timelineView(el, chapter) }))
  },
  transcript(source: Source) {
    dialog((onClose) => h(TranscriptCuts, { source, onClose }))
  },
  comparison(source: Comparison) {
    dialog((onClose) => h(CompareTakes, { source, onClose }))
  },
  memory(source: MemorySource) {
    dialog((onClose) => h(BookMemory, { source, onClose }))
  },
  review(source: ReviewSource) {
    dialog((onClose) => h(TakeReview, { source, onClose }))
  },
  lineInspector(source: LineSource | null) {
    const host = get('line-tabs')
    if (source) draw(host, h(LineInspector, { key: source.chapter, source }))
    else clear(host)
  },
  narrator({ resume }: { resume?: Resume }) {
    if (document.querySelector('dialog.narrator-setup')) return
    dialog((onClose) => h(NarratorSetup, { resume, onClose }))
  },
  audition(source: VoiceSource) {
    dialog((onClose) => h(VoiceAudition, { source, onClose }))
  },
  reviewChapter(source: ChapterSource) {
    dialog((onClose) => h(ChapterReview, { source, onClose }))
  },
  settings(section: SettingsSection) {
    settingsSection.value = section
    draw(get('setuplist'), h(Models, { view: catalog(), lang: lang() }))
  },
  models() {
    draw(get('setuplist'), h(Models, { view: catalog(), lang: lang() }))
  },
  resetModels() {
    clear(get('setuplist'))
    revealModel('')
  },
  revealModel,
  hub() {
    draw(get('hubknown'), h(ModelSearch, { view: hub() }))
  },
  clear,
}
