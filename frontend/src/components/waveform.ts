// Reduce 10 ms peak measurements to one vertical stroke per interval.
// A level-matching audition keeps both sides on the same full-scale axis.
export function waveform(peaks: Float32Array, normalize: boolean, count = 96) {
  if (!peaks.length) return ''
  if (!Number.isInteger(count) || count < 1 || count > 1024) return ''
  let peak = 0,
    path = ''
  if (normalize) for (const value of peaks) if (Number.isFinite(value)) peak = Math.max(peak, value)
  for (let i = 0; i < count; i++) {
    let value = 0
    const from = Math.floor((i * peaks.length) / count),
      to = Math.max(from + 1, Math.floor(((i + 1) * peaks.length) / count))
    for (let j = from; j < to; j++) if (Number.isFinite(peaks[j])) value = Math.max(value, peaks[j])
    const size = Math.max(0.5, Math.min(20, Math.round((20 * value) / (peak || 1))))
    path += 'M' + (i * 3 + 1.5) + ' ' + (20 - size) + 'V' + (20 + size)
  }
  return path
}
