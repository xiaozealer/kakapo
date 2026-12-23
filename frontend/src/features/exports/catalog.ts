import type { Group } from '../../api/exports'
export function filterGroups(groups: Group[], query: string, stale: boolean, sort: string) {
  const q = query.trim().toLowerCase()
  return groups
    .map((group) => {
      const items = group.items.filter(
        (item) =>
          (!stale || item.stale) &&
          [item.title, item.name, group.title].some((v) => v.toLowerCase().includes(q)),
      )
      if (sort === 'name') items.sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }))
      if (sort === 'recent') items.sort((a, b) => b.made - a.made)
      return { ...group, items }
    })
    .filter((group) => group.items.length)
}
