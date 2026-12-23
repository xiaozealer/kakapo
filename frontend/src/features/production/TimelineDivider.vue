<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { get } from '../../api/editor'
import { useStudio } from '../../stores/studio'

declare function pref(key: string, value?: string): string | null
const studio = useStudio()
const pane = get('chapter-sequence')
const handle = ref<HTMLElement>()
const height = ref(0)
const min = ref(0)
const max = ref(0)
let observer: ResizeObserver
let drag: { id: number; y: number; start: number; previous: string } | undefined

// The toolbar can wrap and the mixer can move below the tracks. Clamp the
// visible size without overwriting the user's preference in a short window.
function measure() {
  if (!pane.offsetWidth) return
  const chrome = get('abstrip').offsetHeight - pane.offsetHeight
  const stacked = getComputedStyle(pane).flexDirection === 'column'
  max.value = Math.max(90, innerHeight - chrome - Math.min(230, Math.round(innerHeight * 0.42)))
  min.value = Math.min(max.value, stacked ? 180 : 90)
  pane.style.minHeight = min.value + 'px'
  pane.style.maxHeight = max.value + 'px'
  height.value = pane.offsetHeight
}

onMounted(() => {
  const saved = Number(pref('timelineHeight'))
  if (Number.isFinite(saved) && saved > 0) pane.style.height = saved + 'px'
  measure()
  observer = new ResizeObserver(measure)
  for (const el of [document.body, pane, get('abstrip').querySelector('.ab-head')!]) observer.observe(el)
})
onUnmounted(() => {
  observer.disconnect()
  for (const key of ['height', 'min-height', 'max-height']) pane.style.removeProperty(key)
})

function size(value: number) {
  pane.style.height = Math.max(min.value, Math.min(max.value, Math.round(value))) + 'px'
}
function reset() {
  pane.style.height = ''
  pref('timelineHeight', '')
}
function start(event: PointerEvent) {
  if (event.button !== 0 || drag) return
  handle.value!.setPointerCapture(event.pointerId)
  drag = { id: event.pointerId, y: event.clientY, start: pane.offsetHeight, previous: pane.style.height }
}
function move(event: PointerEvent) {
  if (drag?.id === event.pointerId) size(drag.start + drag.y - event.clientY)
}
function finish(event: PointerEvent) {
  if (drag?.id !== event.pointerId) return
  if (event.type !== 'pointerup') pane.style.height = drag.previous
  else if (pane.style.height !== drag.previous) pref('timelineHeight', String(pane.offsetHeight))
  drag = undefined
}
function key(event: KeyboardEvent) {
  if (event.altKey || event.ctrlKey || event.metaKey || drag) return
  const step = event.shiftKey ? 64 : 16
  switch (event.key) {
    case 'ArrowUp':
      size(pane.offsetHeight + step)
      break
    case 'ArrowDown':
      size(pane.offsetHeight - step)
      break
    case 'Home':
      size(min.value)
      break
    case 'End':
      size(max.value)
      break
    case 'Enter':
      reset()
      break
    default:
      return
  }
  event.preventDefault()
  event.stopPropagation()
  if (event.key !== 'Enter') pref('timelineHeight', String(pane.offsetHeight))
}
</script>

<template>
  <div
    ref="handle"
    class="timeline-divider"
    role="separator"
    tabindex="0"
    aria-orientation="horizontal"
    aria-controls="chapter-sequence"
    :aria-label="studio.lang === 'zh' ? '调整时间线高度' : 'Resize timeline'"
    :aria-valuemin="min"
    :aria-valuemax="max"
    :aria-valuenow="height"
    :aria-valuetext="height + (studio.lang === 'zh' ? ' 像素' : ' pixels')"
    :title="
      studio.lang === 'zh'
        ? '拖动或用上下键调整高度。双击或按回车键复原。'
        : 'Drag or use ↑ ↓ to resize. Double-click or press Enter to reset.'
    "
    @pointerdown="start"
    @pointermove="move"
    @pointerup="finish"
    @pointercancel="finish"
    @lostpointercapture="finish"
    @dblclick="reset"
    @keydown="key"
  />
</template>

<style scoped>
.timeline-divider {
  height: 12px;
  display: grid;
  place-items: center;
  touch-action: none;
  user-select: none;
  -webkit-user-select: none;
  cursor: row-resize;
}
.timeline-divider::before {
  content: '';
  width: 48px;
  height: 4px;
  border-radius: 3px;
  background: var(--label3);
}
.timeline-divider:is(:hover, :active, :focus-visible)::before {
  background: var(--accent);
}
.timeline-divider:is(:active, :focus-visible) {
  background: var(--sel);
}
</style>
