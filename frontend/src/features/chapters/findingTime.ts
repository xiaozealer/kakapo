// Chapter positions are labels only. The audition players seek within a take.
import { computed } from 'vue'
import { useStudio } from '../../stores/studio'
import { activeReview, type Entry } from '../production/inbox'
import { offset, time } from '../production/findings'
import { reviewTimes } from '../production/workspace'
import { ui } from './review'

// Share one signature check across the list and every flag. A layout can stay
// mounted while a take changes. Stop trusting the clock at the first estimate.
const timeline = computed(() => {
  const rows = useStudio().chapter.rows
  const times = reviewTimes(activeReview.value)
  if (!times || times.length !== rows.length) return
  const end = times.findIndex(
    (slot, i) =>
      slot.estimated ||
      slot.n !== i + 1 ||
      !slot.path ||
      slot.text !== rows[i].text ||
      !Number.isFinite(slot.start_s) ||
      slot.start_s < 0 ||
      !Number.isFinite(slot.dur_s) ||
      slot.dur_s <= 0,
  )
  return end < 0 ? times : times.slice(0, end)
})

export function findingTime(entry: Pick<Entry, 'source' | 'row'>, at = offset(entry.row)) {
  const slot = timeline.value?.[entry.row.index]
  if (
    slot &&
    slot.path === entry.source.path &&
    slot.path === entry.row.path &&
    slot.key === entry.source.key &&
    slot.key === entry.row.key &&
    slot.text === entry.source.text &&
    (at ?? 0) < slot.dur_s
  ) {
    const ticks = Math.round((slot.start_s + (at ?? 0)) * 10)
    const stamp = Math.floor(ticks / 600) + ':' + ((ticks % 600) / 10).toFixed(1).padStart(4, '0')
    const label = ui(stamp + ' in chapter', '本章 ' + stamp)
    return { stamp, label: at == null ? ui('Line starts at ' + label, label + ' 句首') : label }
  }
  if (!at) {
    const label = ui('Line start', '句首')
    return { stamp: label, label }
  }
  const stamp = time(at)
  return { stamp, label: ui(stamp + ' into this line', '句内 ' + stamp) }
}
