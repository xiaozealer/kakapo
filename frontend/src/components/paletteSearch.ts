// Command palette search: every word must appear somewhere, and what a thing is called outranks what it says
// about itself. A title or name (an action's id) that matches comes before one matched only through its
// description or field titles, so one tool's description mentioning another never shadows that tool.
export interface Searchable {
  title: string
  /** What the item is called besides its title, such as an action's id. Ranked like the title. */
  names?: string[]
  detail?: string
  /** Searchable, ranked last: descriptions and field titles. */
  keywords?: string
}

function closeness(text: string, term: string) {
  if (text === term) return 0
  if (text.startsWith(term)) return 1
  if (text.includes(term)) return 2
  return 3
}

export function search<T extends Searchable>(items: T[], query: string): T[] {
  const term = query.trim().toLowerCase()
  if (!term) return items
  const words = term.split(/\s+/)
  const rank = (item: T) =>
    Math.min(...[item.title, ...(item.names ?? [])].map((name) => closeness(name.toLowerCase(), term)))
  return items
    .filter((item) => {
      const haystack = [item.title, ...(item.names ?? []), item.detail, item.keywords]
        .join(' ')
        .toLowerCase()
      return words.every((word) => haystack.includes(word))
    })
    .map((item, order) => ({ item, order, rank: rank(item) }))
    .sort((a, b) => a.rank - b.rank || a.order - b.order)
    .map(({ item }) => item)
}
