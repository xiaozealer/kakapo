import { shallowReactive } from 'vue'
import type { Hardware } from './catalog'

type Fetch = (repo: string, signal: AbortSignal) => Promise<Hardware>

/**
 * Memory estimates for one page of search results, asked a few at a time. Each repo is asked once: null means there is
 * no estimate. reset() stops what is running and forgets the answers, so a late one never reaches another search.
 */
export function fitLookup(fetch: Fetch, limit = 2) {
  const found = shallowReactive(new Map<string, Hardware | null>())
  const asked = new Set<string>()
  let waiting: string[] = []
  let running = 0
  let current = new AbortController()

  function next() {
    while (running < limit && waiting.length) {
      const repo = waiting.shift()!
      const { signal } = current
      running++
      fetch(repo, signal)
        .catch(() => null)
        .then((hardware) => {
          if (signal.aborted) return
          found.set(repo, hardware)
          running--
          next()
        })
    }
  }
  return {
    found,
    want(repos: string[]) {
      for (const repo of repos) {
        if (asked.has(repo)) continue
        asked.add(repo)
        waiting.push(repo)
      }
      next()
    },
    reset() {
      current.abort()
      current = new AbortController()
      waiting = []
      running = 0
      asked.clear()
      found.clear()
    },
  }
}
