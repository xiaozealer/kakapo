import { shallowRef } from 'vue'

declare const PJ: { id: string | null; sel?: string; busy?: string; drag?: boolean }
declare function pjClip(id: string): { id: string; kind?: string; name?: string } | undefined
declare function pjTake(item: object): string | null
declare function pjTrackOf(item: object): { locked?: boolean } | undefined
declare function pjDur(item: object): number
declare function pjSelect(id: string): void
declare function pjShown(): boolean
declare function abClipSel(): boolean

interface Wave {
  project: string
  clip: string
  duration: number
  source: NonNullable<ReturnType<typeof pjClip>>
}
export interface Span {
  rangeStart: number
  rangeEnd: number
}
export const waveRange = shallowRef<Wave & Span>()

export function wave(id: string): Wave | undefined {
  const source = pjClip(id)
  if (!PJ.id || !source || !pjTake(source) || source.kind === 'video' || pjTrackOf(source)?.locked) return
  const duration = pjDur(source)
  if (!Number.isFinite(duration) || duration <= 0) return
  return { project: PJ.id, clip: id, duration, source }
}

export function validSpan(span: Span, duration: number) {
  const { rangeStart: start, rangeEnd: end } = span
  // Keep at least 10 ms for the edit and its boundary fades.
  return (
    Number.isFinite(start) &&
    Number.isFinite(end) &&
    start >= 0 &&
    end >= start + 0.01 - 1e-9 &&
    end <= duration
  )
}
export function selectSpan(span?: Span) {
  if (!span) {
    waveRange.value = undefined
    return true
  }
  const w = PJ.sel && wave(PJ.sel)
  if (!w || !validSpan(span, w.duration)) return false
  waveRange.value = { ...w, rangeStart: span.rangeStart, rangeEnd: span.rangeEnd }
  return true
}
export function activeSpan() {
  const span = waveRange.value
  if (
    !span ||
    (!pjShown() && !abClipSel()) ||
    span.project !== PJ.id ||
    span.clip !== PJ.sel ||
    span.source !== pjClip(span.clip) ||
    pjDur(span.source) !== span.duration
  )
    return
  return span
}
export function displayedSpan(id: string) {
  const range = activeSpan()
  if (range?.clip !== id) return
  return {
    left: (100 * range.rangeStart) / range.duration + '%',
    width: (100 * (range.rangeEnd - range.rangeStart)) / range.duration + '%',
  }
}
export const rangeLabel = ({ rangeStart, rangeEnd }: Span) =>
  rangeStart.toFixed(3) + '–' + rangeEnd.toFixed(3) + ' s'

// Dragging normally still moves or trims a clip. Shift-drag selects only the
// part the user sees and hears, measured from its visible left edge.
export function startRange(event: PointerEvent, element: HTMLElement) {
  const clip = element.dataset.cid
  if (
    !clip ||
    PJ.drag ||
    PJ.busy ||
    !event.shiftKey ||
    event.button !== 0 ||
    event.ctrlKey ||
    event.metaKey
  )
    return
  const w = wave(clip)
  if (!w) return
  event.preventDefault()
  event.stopPropagation()
  pjSelect(clip)
  element.focus({ preventScroll: true })
  const { left, width } = element.getBoundingClientRect()
  if (!width) return
  const position = (x: number) =>
    Math.min(w.duration, Math.max(0, Math.round((1000 * w.duration * (x - left)) / width) / 1000))
  const start = position(event.clientX)
  const control = new AbortController()
  const remove = () => control.abort()
  const move = (e: PointerEvent) => {
    if (e.pointerId !== event.pointerId) return
    if (PJ.id !== w.project || PJ.sel !== clip || pjClip(clip) !== w.source || !element.isConnected)
      return remove()
    const end = position(e.clientX)
    if (!selectSpan({ rangeStart: Math.min(start, end), rangeEnd: Math.max(start, end) })) selectSpan()
  }
  const stop = (e: PointerEvent) => {
    if (e.pointerId !== event.pointerId) return
    move(e)
    remove()
  }
  const cancel = () => {
    selectSpan()
    remove()
  }
  const options = { signal: control.signal }
  window.addEventListener('pointermove', move, options)
  window.addEventListener('pointerup', stop, options)
  window.addEventListener('pointercancel', cancel, options)
  window.addEventListener('blur', cancel, options)
  return cancel
}
