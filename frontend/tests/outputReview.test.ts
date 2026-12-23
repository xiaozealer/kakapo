import { expect, test } from 'vitest'
import {
  canLevel,
  comparisons,
  coverage,
  inputs,
  maskingDips,
  musicBreakLines,
  musicCue,
  reason,
  scoreSamples,
  type Clip,
  type Report,
} from '../src/features/reviewer/outputReview'

const clip: Clip = {
  kind: 'dialogue',
  clip: 'c1',
  take: 'current',
  name: 'Host',
  takes: ['old', 'current'],
  playing: true,
  level_editable: true,
  transcript: true,
  start_s: 5,
  duration_s: 50,
}
const report: Report = {
  contract: 'review/1',
  workflow: 'recording',
  target: {
    project: 'p',
    revision: 'v1',
    clip: clip.clip,
    take: clip.take,
    seconds: clip.duration_s,
    start_s: clip.start_s,
    trim_s: 0,
  },
  checked: ['balance'],
  evidence: { balance: true },
  models: {},
  missing: {},
  uncertain: {},
  recommendation: 'repair',
  findings: [
    {
      code: 'quiet',
      check: 'balance',
      message: '',
      at_s: 2,
      end_s: 4,
      action: 'repair',
      evidence: { gain_db: 4 },
    },
  ],
}

test('a full mix can only be compared with audio absent from every playing track', () => {
  const clips = [
    clip,
    { ...clip, clip: 'c2', take: 'other', takes: ['current', 'other'] },
    { ...clip, clip: 'c3', take: 'reference', takes: ['other', 'reference'], playing: false },
  ]
  expect(comparisons(clips, 'mix').map((x) => x.key)).toEqual(['c1/old', 'c3/reference'])
  expect(comparisons(clips, 'c1').map((x) => x.key)).toEqual([
    'c1/old',
    'c2/other',
    'c3/other',
    'c3/reference',
  ])
  expect(comparisons(clips, 'mix')[1]).toMatchObject({ n: 2, current: true })
})

test('level preview requires the exact reviewed, editable recording and positive headroom', () => {
  expect(canLevel(report, clip)).toBe(true)
  for (const patch of [
    { level_editable: false },
    { playing: false },
    { kind: 'music' },
    { kind: 'effects' },
    { clip: 'duplicate' },
    { take: 'old' },
  ])
    expect(canLevel(report, { ...clip, ...patch })).toBe(false)
  const issue = report.findings[0]
  for (const gain_db of [0, -1, NaN, Infinity, '3', undefined])
    expect(canLevel({ ...report, findings: [{ ...issue, evidence: { gain_db } }] }, clip)).toBe(false)
  expect(canLevel({ ...report, findings: [{ ...issue, action: 'ask' }] }, clip)).toBe(false)
  expect(canLevel({ ...report, target: { ...report.target, mix: true } }, clip)).toBe(false)
  expect(canLevel({ ...report, checked: [] }, clip)).toBe(false)
})

test('zero checks, limited coverage and completed checks remain distinct', () => {
  const clean: Report = { ...report, findings: [], recommendation: 'accept' }
  expect(coverage(clean)).toBe('complete')
  expect(coverage({ ...clean, checked: [], evidence: {} })).toBe('none')
  expect(coverage({ ...clean, missing: { speaker: 'unavailable' } })).toBe('partial')
  expect(coverage({ ...clean, uncertain: { acting: 'listen_in_context' } })).toBe('partial')
  const sampled = {
    ...clean,
    checked: ['quality'],
    evidence: {
      quality: { score: 3.7, sample_starts_s: [4.2, 21, 37.8, -1, NaN, 60, '0'] },
    },
  }
  expect(scoreSamples(sampled)).toEqual([4.2, 21, 37.8])
  expect(coverage(sampled)).toBe('partial')
})

test('a score break is optional and only selects playing lines in a compatible mix', () => {
  const profile = { mix: true, judgment: [], checks: ['masking', 'music_break'] }
  const music = { ...clip, clip: 'c2', kind: 'music' }
  const clips = [
    clip,
    { ...clip, clip: 'c3', start_s: 1 },
    { ...clip, clip: 'c4', playing: false },
    { ...clip, clip: 'c5', kind: 'effects' },
    { ...clip, clip: 'c6', duration_s: 0 },
  ]
  expect(musicBreakLines(clips, 'mix', profile)).toEqual([])
  expect(musicBreakLines([...clips, { ...music, playing: false }], 'mix', profile)).toEqual([])
  const all = [...clips, music]
  expect(musicBreakLines(all, 'c1', profile)).toEqual([])
  expect(musicBreakLines(all, 'mix', { ...profile, checks: ['masking'] })).toEqual([])
  expect(musicBreakLines(all, 'mix', profile).map((c) => c.clip)).toEqual(['c3', 'c1'])
  expect(inputs({ music_break_clip: '' })).toEqual({})
  expect(inputs({ music_break_clip: 'c3' })).toEqual({ music_break_clip: 'c3' })
})

const repair = {
  state: 'preview',
  clip: 'c2',
  name: 'Piano',
  start_s: 1.2,
  end_s: 15.8,
  fade_s: 0.4,
  reduction_db: 8,
} as const
test('a masking repair needs the full mix and cannot replace an explicit music break', () => {
  const scene = { ...report, evidence: { masking: { repair } } }
  const mix = { ...scene, target: { ...scene.target, mix: true } }
  expect(musicCue(scene)).toBeUndefined()
  expect(musicCue(mix, 'c1')).toBeUndefined()
  expect(musicCue(mix)).toMatchObject({ kind: 'music-duck', passage: repair })
  const blocked = { state: 'blocked', reason: 'manual_mix_needed' } as const
  expect(musicCue({ ...mix, evidence: { masking: { repair: blocked } } })?.passage).toBeUndefined()
})

test('ducking and silence have different transition requirements in both languages', () => {
  for (const local of [(en: string) => en, (_: string, zh: string) => zh]) {
    expect(reason('score_edges_needed', local, 'music-duck')).toContain('400')
    expect(reason('score_edges_needed', local, 'music-break')).toContain('100')
    expect(reason('shorter_duck_needed', local, 'music-duck')).toContain('20')
  }
})

test('intermittent dips use measured counts only after sustained dialogue masking clears', () => {
  const data = {
    repair: { ...repair, state: 'undo' as const },
    regions: 0,
    below_target_windows: 4,
    overlap_windows: 27,
    threshold_db: 5.5,
  }
  const en = (s: string) => s
  expect(maskingDips(data, en)).toContain('5.5 dB margin in 4 of 27 overlapping windows')
  expect(maskingDips(data, (_, zh) => zh)).toMatch(/27.*4.*5\.5 dB/)
  expect(maskingDips({ ...data, repair }, en)).toBe('')
  expect(maskingDips({ ...data, regions: 1 }, en)).toBe('')
  expect(maskingDips({ ...data, below_target_windows: 0 }, en)).toBe('')
  expect(maskingDips({ ...data, below_target_windows: undefined }, en)).toBe('')
  expect(maskingDips({ ...data, overlap_windows: 3 }, en)).toBe('')
})
