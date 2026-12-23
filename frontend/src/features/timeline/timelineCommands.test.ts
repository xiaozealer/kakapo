import { afterEach, describe, expect, it, vi } from 'vitest'
import { timelineCommands } from '../../actions/timeline'
import type { Command } from '../../api/commands'
import type { Context } from '../assistant/protocol'

function editor() {
  const context: Context = { workspace: 'timeline', project: 'p-test', clip: 'c1', lang: 'en' }
  const PJ = { id: 'p-test', sel: 'c1', t: 4, aud: '' }
  const clip = {
    id: 'c1',
    kind: 'audio',
    status: 'ok',
    takes: ['secret-one', 'secret-two'],
    payload: { text: 'Never include this text in command names' },
  }
  const track = { locked: false, hidden: false }
  const globals = {
    PJ,
    pjShown: () => true,
    pjUnsavedText: vi.fn(() => false),
    pjLoad: vi.fn(),
    pjJobHere: vi.fn((): object | null => null),
    pjStopJob: vi.fn(),
    pjShowJob: vi.fn(),
    pjClip: () => clip,
    pjClipBusy: () => false,
    pjTrackOf: () => track,
    pjStart: () => 2,
    pjDur: () => 4,
    pjTrim: vi.fn(() => 0),
    pjTake: () => clip.takes[0],
    pjHeard: () => ({ take: clip.takes[0], segments: [{ start: 0 }, { start: 3 }, { start: 7 }] }),
    pjSeg: vi.fn(),
    pjAudition: vi.fn(),
    pjEditWords: vi.fn(),
    pjTranscriptCuts: vi.fn(),
    showPlan: vi.fn(),
    pjRunPlan: vi.fn(),
  }
  for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
  function commands(values: Partial<Context> = {}) {
    const menu = new Map<string, Command>()
    timelineCommands({ ...context, ...values }, menu)
    return menu
  }
  return { ...globals, commands, clip, track }
}

afterEach(() => vi.unstubAllGlobals())

describe('timeline assistant command discovery', () => {
  it('binds live playback and transcript controls without leaking keys or submitted text', () => {
    const e = editor()
    const menu = e.commands()
    expect(JSON.stringify([...menu])).not.toContain('secret')
    expect(JSON.stringify([...menu])).not.toContain(e.clip.payload.text)
    menu.get('audition_project_take_2')!.run()
    expect(e.pjAudition).toHaveBeenCalledWith('secret-two')
    menu.get('next_transcript_segment')!.run()
    expect(e.pjSeg).toHaveBeenCalledWith('c1', 3)
    menu.get('previous_transcript_segment')!.run()
    expect(e.pjSeg).toHaveBeenCalledWith('c1', 0)
    menu.get('open_project_word_editor')!.run()
    expect(e.pjEditWords).toHaveBeenCalledWith('c1')
    menu.get('open_transcript_cuts')!.run()
    expect(e.pjTranscriptCuts).toHaveBeenCalledWith('c1')
    e.pjTrim.mockReturnValue(1)
    expect(e.commands().has('open_transcript_cuts')).toBe(false)
    expect(e.commands().has('previous_transcript_segment')).toBe(false)
  })
  it('avoids enumerating a long take list while retaining adjacent auditions', () => {
    const e = editor()
    e.clip.takes = Array.from({ length: 1000 }, (_, i) => 'private-' + i)
    e.PJ.aud = 'private-899'
    const menu = e.commands()
    expect(menu.size).toBeLessThan(12)
    menu.get('audition_next_project_take')!.run()
    expect(e.pjAudition).toHaveBeenCalledWith('private-900')
    menu.get('audition_previous_project_take')!.run()
    expect(e.pjAudition).toHaveBeenCalledWith('private-898')
  })
  it('requires the explicit plan dialog and refuses a changed script on Run', async () => {
    const e = editor()
    e.clip.kind = 'speech'
    const commands = e.commands()
    const plan = commands.get('open_regenerate_speech_plan')!
    expect(JSON.stringify([...commands])).not.toContain('secret')
    expect(JSON.stringify([...commands])).not.toContain(e.clip.payload.text)
    expect(plan.guard).toBeTruthy()
    expect(e.commands().get('open_regenerate_speech_plan')!.guard).toBe(plan.guard)
    plan.run()
    expect(e.pjRunPlan).not.toHaveBeenCalled()
    const [steps, run] = e.showPlan.mock.calls[0]
    expect(steps).toMatchObject([{ op: 'speak/1', clip: 'c1', args: {} }])
    e.clip.payload.text = 'changed'
    expect(e.commands().get('open_regenerate_speech_plan')!.guard).not.toBe(plan.guard)
    await expect(run(steps)).rejects.toThrow()
    expect(e.pjRunPlan).not.toHaveBeenCalled()
    e.commands().get('open_regenerate_speech_plan')!.run()
    const [updated, approve] = e.showPlan.mock.calls[1]
    await approve(updated)
    expect(e.pjRunPlan).toHaveBeenCalledWith(updated)
  })
  it('a previously offered plan stays stale after switching back to its script or clip', async () => {
    const e = editor()
    e.clip.kind = 'speech'
    const name = 'open_regenerate_speech_plan'
    const original = e.commands().get(name)!
    original.run()
    const [steps, confirm] = e.showPlan.mock.calls[0]
    const script = e.clip.payload.text
    e.clip.payload.text = 'Temporary version'
    e.commands()
    e.clip.payload.text = script
    const reverted = e.commands().get(name)!
    expect(reverted.guard).not.toBe(original.guard)
    await expect(confirm(steps)).rejects.toThrow()
    reverted.run()
    const [next, second] = e.showPlan.mock.calls[1]
    e.PJ.sel = 'c2'
    e.commands({ clip: 'c2' })
    e.PJ.sel = 'c1'
    expect(e.commands().get(name)!.guard).not.toBe(reverted.guard)
    await expect(second(next)).rejects.toThrow()
    expect(e.pjRunPlan).not.toHaveBeenCalled()
  })
  it('refreshes project state, preserves locks and opens running job without stopping it', () => {
    const e = editor()
    e.commands().get('reload_timeline')!.run()
    expect(e.pjLoad).toHaveBeenCalledOnce()
    e.pjJobHere.mockReturnValue({ id: 'secret-task', project: e.PJ.id })
    const menu = e.commands()
    expect(JSON.stringify([...menu])).not.toContain('secret')
    menu.get('open_project_job')!.run()
    expect(e.pjShowJob).toHaveBeenCalledOnce()
    expect(e.pjStopJob).not.toHaveBeenCalled()
    expect(e.commands({ direct: true }).size).toBe(0)
    expect(e.commands({ rangeStart: 0 }).size).toBe(0)
    expect(e.commands({ project: 'p-other' }).size).toBe(0)
    expect(e.commands({ clip: 'c2' }).has('audition_project_take')).toBe(false)
    e.track.locked = true
    expect(e.commands().has('open_transcript_cuts')).toBe(false)
    e.track.hidden = true
    expect(e.commands().has('audition_project_take')).toBe(false)
    e.pjUnsavedText.mockReturnValue(true)
    expect(e.commands().size).toBe(0)
  })
})
