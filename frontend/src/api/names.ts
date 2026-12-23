// Display only. Keep the caller's IDs for every action, including rename and delete.
// Put the distinction first so even a very narrow row shows it. Use ID order so
// changing the current project, sort or play state never swaps the numbers.
export function namePrefixes<T>(items: readonly T[], key: (item: T) => string, name: (item: T) => string) {
  const groups = new Map<string, string[]>()
  for (const item of items) {
    const text = name(item).trim().normalize().toLowerCase()
    if (!text) continue
    if (!groups.has(text)) groups.set(text, [])
    groups.get(text)!.push(key(item))
  }
  const result = new Map<string, string>()
  for (const ids of groups.values()) {
    if (ids.length > 1)
      ids
        .sort((a, b) => a.localeCompare(b, 'en', { numeric: true }))
        .forEach((id, i) => result.set(id, `#${i + 1} `))
  }
  return result
}
