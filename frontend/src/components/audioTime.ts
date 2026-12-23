/** The same clock for transport, comparison tracks and cue markers. */
export function seconds(t: number, decimals = 1) {
  const scale = 10 ** decimals
  const ticks = Math.round(t * scale)
  const minute = 60 * scale
  return (
    Math.floor(ticks / minute) +
    ':' +
    ((ticks % minute) / scale).toFixed(decimals).padStart(3 + decimals, '0')
  )
}
