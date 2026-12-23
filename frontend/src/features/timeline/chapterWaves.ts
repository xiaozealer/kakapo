import type { ObjectDirective } from 'vue'
import { waveform } from '../../components/waveform'

type Source = { id: string; width: number }
type Receive = (peaks: Float32Array) => void
type Read = (ids: string[]) => Promise<Record<string, number[]>>

async function fetchPeaks(ids: string[]) {
  const response = await fetch('/api/timeline/waveforms', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ids }),
  })
  return response.ok ? response.json() : {}
}

// Batch duplicate takes together. Leaving the viewport removes a queued read
// and detaches from any in-flight response. Cache only compact peak arrays.
export function chapterPeaks(read: Read = fetchPeaks) {
  const cache = new Map<string, Float32Array>()
  const waiting = new Map<string, Set<Receive>>()
  const loading = new Set<string>()
  let busy = 0
  async function flush() {
    if (busy >= 2) return
    const ids = [...waiting.keys()].filter((id) => !loading.has(id)).slice(0, 16)
    if (!ids.length) return
    ids.forEach((id) => loading.add(id))
    busy++
    try {
      const data = await read(ids)
      for (const id of ids) {
        const bins = data[id]
        if (!Array.isArray(bins) || bins.length !== 256 || !bins.every(Number.isFinite)) continue
        const peaks = Float32Array.from(bins, (v) => v / 255)
        cache.set(id, peaks)
        if (cache.size > 512) cache.delete(cache.keys().next().value!)
        waiting.get(id)?.forEach((receive) => receive(peaks))
      }
    } catch {
      // The clip remains selectable with its text when the server is offline.
    } finally {
      for (const id of ids) {
        loading.delete(id)
        waiting.delete(id)
      }
      busy--
      void flush()
    }
  }

  return (id: string, receive: Receive) => {
    const known = cache.get(id)
    if (known) {
      cache.delete(id)
      cache.set(id, known)
      receive(known)
      return () => {}
    }
    if (!waiting.has(id)) waiting.set(id, new Set())
    const subscribers = waiting.get(id)!
    subscribers.add(receive)
    queueMicrotask(flush)
    return () => {
      subscribers.delete(receive)
      if (!subscribers.size && subscribers === waiting.get(id)) waiting.delete(id)
    }
  }
}

const subscribe = chapterPeaks()

export function narrationWaves(): ObjectDirective<SVGSVGElement, Source> {
  let observer: IntersectionObserver | undefined
  const sources = new WeakMap<SVGSVGElement, Source>()
  const active = new Map<SVGSVGElement, () => void>()

  function show(el: SVGSVGElement) {
    const source = sources.get(el)
    if (!source || active.has(el)) return
    const { id, width } = source
    const count = Math.min(256, Math.max(2, Math.floor((width - 4) / 2.5)))
    active.set(
      el,
      subscribe(id, (peaks) => {
        el.setAttribute('viewBox', '0 0 ' + count * 3 + ' 40')
        el.firstElementChild?.setAttribute('d', waveform(peaks, true, count))
        el.dataset.drawn = ''
      }),
    )
  }
  function hide(el: SVGSVGElement) {
    active.get(el)?.()
    active.delete(el)
  }
  function observe(entries: IntersectionObserverEntry[]) {
    for (const entry of entries) {
      const el = entry.target as SVGSVGElement
      if (entry.isIntersecting) show(el)
      else hide(el)
    }
  }

  return {
    mounted(el, { value }) {
      sources.set(el, value)
      observer ??= new IntersectionObserver(observe, {
        root: el.closest('.pj-tl'),
        rootMargin: '0px 100px',
      })
      observer.observe(el)
    },
    updated(el, { value, oldValue }) {
      if (value.id === oldValue?.id && value.width === oldValue.width) return
      sources.set(el, value)
      const visible = active.has(el)
      hide(el)
      delete el.dataset.drawn
      el.firstElementChild?.removeAttribute('d')
      if (visible) show(el)
    },
    beforeUnmount(el) {
      hide(el)
      observer?.unobserve(el)
      sources.delete(el)
    },
  }
}
