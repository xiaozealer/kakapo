import { namePrefixes } from './names'
export interface Recording {
  id: string
  name: string
  title: string
  kind: string
  url: string
  made: number
  bytes: number
  stale?: boolean
}
export interface Group {
  key: string
  title: string
  book?: string
  folder?: string
  project?: string
  items: Recording[]
}
interface Mix {
  project: { id: string; name: string }
  items: Recording[]
}
interface Catalog {
  books: { book: { id: string; title: string }; folder: string; items: Recording[] }[]
  projects?: Mix[]
  other: Recording[]
}
declare const EX: {
  data: Catalog | null
  q: string
  id: string | null
  busy: string | null
  renaming: string | null
}
declare const PJ: { list: { id: string }[] | null }
declare function exFolded(): Set<string>
declare function exFold(key: string): void
declare function exProjName(g: Mix): string
declare function exRevealLabel(folder: boolean): string
declare function exReveal(what: { book: string }, folder: string): void
declare function exShowTime(): void
declare function exSeek(n: number): void
declare function exMenu(id: string, anchor: HTMLElement): void
declare function exPlay(id: string): void
declare function exOpen(id: string): void
declare function exAgain(id: string): void
declare function exNameKey(e: KeyboardEvent): void
declare function exRename(id: string, title: string): void
declare function fileSize(n: number): string
declare function exDate(s: number): string
declare function exKind(): Record<string, string>

export const recordings = {
  snapshot() {
    const d = EX.data,
      groups: Group[] = []
    if (d) {
      for (const b of d.books)
        groups.push({
          key: 'b:' + b.book.id,
          title: b.book.title,
          book: b.book.id,
          folder: b.folder,
          items: b.items,
        })
      for (const g of d.projects ?? [])
        groups.push({
          key: 'p:' + g.project.id,
          title: exProjName(g),
          project: PJ.list?.some((p) => p.id === g.project.id) ? g.project.id : undefined,
          items: g.items,
        })
      if (d.other.length) groups.push({ key: 'other', title: '', items: d.other })
    }
    const prefixes = namePrefixes(
      groups,
      (g) => g.key,
      (g) => g.title,
    )
    for (const group of groups) group.title = (prefixes.get(group.key) || '') + group.title
    return {
      loading: !d,
      groups,
      query: EX.q,
      folded: exFolded(),
      active: EX.id,
      busy: EX.busy,
      renaming: EX.renaming,
      playing: !(document.getElementById('explayer') as HTMLAudioElement).paused,
      folder: exRevealLabel(true),
      kind: exKind(),
    }
  },
  sync: () => exShowTime(),
  fold: (key: string) => exFold(key),
  play: (id: string) => exPlay(id),
  open: (id: string) => exOpen(id),
  again: (id: string) => exAgain(id),
  seek: (e: Event) => exSeek(+(e.target as HTMLInputElement).value),
  menu: (id: string, e: MouseEvent) => exMenu(id, e.currentTarget as HTMLElement),
  reveal: (book: string, folder: string) => exReveal({ book }, folder),
  key: (e: KeyboardEvent) => exNameKey(e),
  rename: (id: string, e: FocusEvent) => exRename(id, (e.target as HTMLInputElement).value),
  size: (n: number) => fileSize(n),
  date: (s: number) => exDate(s),
}
