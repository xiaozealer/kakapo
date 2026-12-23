import { expect, test } from 'vitest'
import { changeGoal, forget, narrationTargets, publish } from '../src/features/production/inbox'

test('a review snapshots only the requested chapter’s active pace targets', () => {
  const url = '/api/books/book/chapters/1/review'
  const other = '/api/books/book/chapters/2/review'
  try {
    for (const chapter of [url, other])
      publish({ url: chapter, title: chapter, lines: [], advice: () => '', select: () => {} }, [])
    expect(narrationTargets(url)).toBeUndefined()
    changeGoal(url, 'words', 184)
    changeGoal(url, 'han', 235)
    const sent = narrationTargets(url)
    changeGoal(url, 'words')
    expect(sent).toStrictEqual({ words: 184, han: 235 })
    expect(narrationTargets(url)).toStrictEqual({ han: 235 })
    expect(narrationTargets(other)).toBeUndefined()
    changeGoal(url, 'han')
    expect(narrationTargets(url)).toBeUndefined()
  } finally {
    forget(url)
    forget(other)
  }
})
