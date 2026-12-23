export type Row = {
  text: string
  voice: string
  label?: string
  ready: boolean
  review: boolean
  busy: boolean
}
export function overview(rows: Row[], query: string) {
  const q = query.trim().toLowerCase()
  const missing: number[] = [],
    review: number[] = [],
    matches: number[] = []
  // Only the timeline knows the chapter length, including pauses and audio on other tracks.
  let ready = 0
  rows.forEach((row, i) => {
    if (row.ready) ready++
    else if (!row.busy) missing.push(i)
    if (row.review) review.push(i)
    if (q && [row.text, row.voice, row.label].some((value) => value?.toLowerCase().includes(q)))
      matches.push(i)
  })
  return { ready, missing, review, matches }
}
export function adjacent(list: number[], selected: number, back = false) {
  if (back) {
    for (let i = list.length - 1; i >= 0; i--) if (list[i] < selected) return list[i]
    return list[list.length - 1]
  }
  return list.find((i) => i > selected) ?? list[0]
}
