import { describe, expect, it } from 'vitest'
import {
  approveAll,
  approveRow,
  canApprove,
  draftScope,
  draftState,
  heard,
  pending,
  undoRow,
  type ChapterDraft,
  type Transport,
} from './chapterDrafts'
import { AssistantError, type Reply } from './protocol'

const reply = (extra: Partial<Reply>): Reply => ({
  title: 'Surf',
  detail: '',
  scope: 'Chapter 1',
  used: 'model',
  ...extra,
})
const explain = (error: unknown) =>
  error instanceof AssistantError && error.message ? error.message : 'Could not reach Studio.'
const line = (chapter: number) => ({
  kind: 'clip' as const,
  id: 'c9',
  label: 'Surf',
  change: 'added' as const,
  chapter,
})

/** A scripted server: each ticket answers once, in the order the panel sends them. */
function server(answers: Record<string, () => Reply>) {
  const sent: string[] = []
  const transport: Transport = {
    async act(action, token) {
      sent.push(`${action}:${token}`)
      const answer = answers[token]
      if (!answer) throw new AssistantError(409, 'This conversation has expired or changed.')
      return answer()
    },
    async poll(job) {
      sent.push(`poll:${job}`)
      return answers[job]()
    },
    pause: async () => {},
  }
  return { sent, transport }
}

const rows = (): ChapterDraft[] => [
  { subagent: 'sub1', chapters: [1], scope: 'Chapter 1', title: 'Surf', confirm: 'Preview', token: 't1' },
  { subagent: 'sub2', chapters: [2], scope: 'Chapter 2', title: 'Surf', confirm: 'Preview', token: 't2' },
  { subagent: 'sub3', chapters: [3], scope: 'Chapter 3', title: 'Surf', confirm: 'Apply', token: 't3' },
]

describe('chapter drafts', () => {
  it('approves all as a sequence of the same single approvals, each row keeping its own reply', async () => {
    const { sent, transport } = server({
      // A rendered preview: its own Apply stays pending in its row, with its audio and measurements.
      t1: () => reply({ job: 'j1' }),
      j1: () =>
        reply({
          title: 'Preview · ch. 1',
          token: 'a1',
          confirm: 'Apply',
          audio: [{ label: 'After', url: '/a' }],
          details: ['-23 LUFS'],
          warning: 'Loud',
          outcome: 'applied',
        }),
      // A refusal from the receipt: reported in its row, and the next row still runs.
      t2: () => {
        throw new AssistantError(409, 'Outside what was approved; undone.', 'refused', [])
      },
      t3: () => reply({ title: 'Applied · ch. 3', undo: 'u3', changed: [line(3)], outcome: 'applied' }),
    })
    const list = rows()
    await approveAll(list, transport, explain)
    expect(sent).toEqual(['confirm:t1', 'poll:j1', 'confirm:t2', 'confirm:t3'])
    const [one, two, three] = list
    expect(one.state).toBe('next')
    expect(one.token).toBe('a1')
    expect(one.confirm).toBe('Apply')
    expect(one.reply?.audio?.[0].url).toBe('/a')
    expect(one.reply?.details).toEqual(['-23 LUFS'])
    expect(one.reply?.warning).toBe('Loud')
    expect(two.state).toBe('refused')
    expect(two.token).toBeUndefined()
    expect(draftState(two, 'en')).toBe('Not applied · Outside what was approved; undone.')
    expect(three.state).toBe('applied')
    expect(three.undo).toBe('u3')
    expect(three.changed).toEqual([line(3)])
    // Approve all again leaves the waiting preview to its own click.
    expect(pending(list)).toEqual([])
  })

  it("keeps each row's Undo and undoes only that row", async () => {
    const { sent, transport } = server({
      t1: () => reply({ undo: 'u1', changed: [line(1)], outcome: 'applied' }),
      t2: () => reply({ undo: 'u2', changed: [line(2)], outcome: 'applied' }),
      t3: () => reply({ undo: 'u3', changed: [line(3)], outcome: 'applied' }),
      u2: () => reply({ title: 'Undone', changed: [line(2)], outcome: 'applied' }),
    })
    const list = rows()
    await approveAll(list, transport, explain)
    await undoRow(list[1], transport, explain)
    expect(sent.at(-1)).toBe('undo:u2')
    expect(list.map((row) => row.state)).toEqual(['applied', 'undone', 'applied'])
    expect(list[0].undo).toBe('u1')
    expect(list[2].undo).toBe('u3')
    expect(list[1].undo).toBeUndefined()
  })

  it('reports an unknown outcome with the records changed, and a failed Undo leaves the row applied', async () => {
    const { transport } = server({
      t1: () => {
        throw new AssistantError(409, 'Stopped after saving changes.', 'unknown', [line(1)])
      },
      t2: () => reply({ undo: 'u2', outcome: 'applied' }),
      u2: () => {
        throw new AssistantError(409, 'The undo was refused.', 'refused')
      },
      t3: () => reply({ outcome: 'unknown', warning: 'Could not read the saved state afterwards.' }),
    })
    const list = rows()
    await approveAll(list, transport, explain)
    expect(list[0].state).toBe('unknown')
    expect(list[0].changed).toEqual([line(1)])
    expect(list[2].state).toBe('unknown')
    await undoRow(list[1], transport, explain)
    expect(list[1].state).toBe('applied')
    expect(list[1].note).toBe('The undo was refused.')
  })

  it('a network failure stays in its row with the fallback sentence', async () => {
    const transport: Transport = {
      act: async () => {
        throw new TypeError('fetch failed')
      },
      poll: async () => reply({}),
      pause: async () => {},
    }
    const [row] = rows()
    await approveRow(row, transport, explain)
    expect(row.state).toBe('failed')
    expect(row.note).toBe('Could not reach Studio.')
    expect(row.token).toBeUndefined()
  })

  it('a preview that must be heard waits for its take before its Apply', () => {
    const row: ChapterDraft = {
      subagent: 'sub1',
      title: 'Surf',
      state: 'next',
      token: 'a1',
      confirm: 'Apply',
      reply: reply({
        token: 'a1',
        auditionRequired: 2,
        audio: [
          { label: 'Before', url: '/b' },
          { label: 'After', url: '/a' },
        ],
      }),
    }
    expect(canApprove(row)).toBe(false)
    heard(row, '/b')
    expect(canApprove(row)).toBe(false)
    heard(row, '/a')
    expect(canApprove(row)).toBe(true)
  })

  it('takes each finished state from the explicit outcome: a preview or a reply without one is never applied', async () => {
    const { transport } = server({
      t1: () => reply({ outcome: 'rendered', title: 'No sound cues found' }),
      t2: () => reply({ title: 'Done' }),
      t3: () => reply({ undo: 'u3', outcome: 'applied' }),
      u3: () => reply({ title: 'Undone' }),
    })
    const all = rows()
    await approveAll(all, transport, explain)
    expect(all.map((row) => row.state)).toEqual(['rendered', 'unknown', 'applied'])
    expect(draftState(all[0], 'en')).toBe('Preview only: nothing saved')
    await undoRow(all[2], transport, explain)
    expect(all[2].state).toBe('unknown')
  })

  it("labels a row from Studio's scope line or the chapters it computed, never an assignment", () => {
    expect(draftScope({ subagent: 's', title: 'Surf', scope: 'Chapter 2' }, 'en')).toBe('Chapter 2')
    expect(draftScope({ subagent: 's', title: 'Surf', chapters: [1, 2] }, 'en')).toBe('Chapters 1, 2')
    expect(draftScope({ subagent: 's', title: 'Surf', chapters: [3] }, 'zh')).toBe('第 3 章')
    expect(draftState({ subagent: 's', title: 'Surf' }, 'en')).toBe('')
    expect(draftState({ subagent: 's', title: 'Surf', state: 'running' }, 'zh')).toBe('正在处理')
  })
})
