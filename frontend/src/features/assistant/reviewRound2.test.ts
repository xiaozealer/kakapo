// Run in frontend/src/features/assistant with Vitest. The fixture comes from #161's chapter render.
import { expect, it } from 'vitest'
import { replied, type ChapterDraft } from './chapterDrafts'
import type { Reply } from './protocol'
const response: Reply = {
  title: 'No sound cues found',
  detail:
    'I couldn\u2019t match a supported sound to an event in the recorded narration. Select a line and describe the sound to add.',
  outcome: 'rendered',
  scope: 'Chapter 1',
  used: 'model',
}

it('a private chapter render with no cues must not be shown as an applied edit', () => {
  const row: ChapterDraft = { title: 'Preview', subagent: 'sub1' }
  replied(row, response)
  expect(row.state).not.toBe('applied')
})
