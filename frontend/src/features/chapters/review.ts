import { lang, tr } from '../../api/shared'
import type { Pace } from './chapterReview'

export const ui = (en: string, zh: string) => (lang() === 'zh' ? zh : en)

export type Offer =
  | { action: 'remove_copy' | 'new_take'; ticket: string }
  | { action: 'whisper'; ticket: string; references?: { id: string; text: string; url: string }[] }
  | { action: 'script_whisper'; ticket: string; words: string }
  | { action: 'pace'; ticket: string; factor: number; rate: number; goal: number; unit: Pace['unit'] }

export interface Neighbors {
  before?: string
  after?: string
}
export interface LineSource {
  chapter: string
  book: boolean
  feedbackOff?: boolean
  notes: boolean
  index: number
  count: number
  key: string | null
  path: string | null
  url?: string
  color: string
  role: string
  voice: string
  text: string
  neighbors: Neighbors
  busy: boolean
  playing: boolean
  adjacent: (offset: number) => void
  pause: () => void
  generate: () => void
  decision: (
    choice: 'review' | 'compare' | 'accept' | 'reject' | 'notes',
    pronunciation?: string,
  ) => Promise<void>
  advice: (code: string, voice?: string) => string
}

export interface ReviewedTake {
  url: string
  status: string
  heard: string
  issues: { code: string; advice: string; at: number | null; label: string }[]
  details: string[]
  missing: string[]
  similarity?: number
  pace?: Pace | null
  manuscriptCue?: { line: number; text: string }
  targetMood?: string
  castEvidence?: {
    state: 'supported' | 'uncertain' | 'rival'
    primary: number
    alternative: number
    voices: number
  }
  relativePace?: { target: 'fast' | 'slow'; unit: Pace['unit']; rate: number; reference: number }
  continuity?: { line: number; previous_voice: string; changed: boolean; delta_db?: number }
  repair?: Offer
  deferred: boolean
}

export interface TakeReview {
  number: number
  text: string
  role: string
  neighbors: Neighbors
  original: ReviewedTake
  estimate: () => Promise<ReviewedTake>
  preview: (
    ticket: string,
    supportId?: string,
  ) => Promise<{ candidate: ReviewedTake; ticket: string | null; nextPreview?: string }>
  select: (ticket: string) => Promise<string | null>
  refresh: () => Promise<boolean>
  resolve: (keep: boolean) => void
  leave?: () => boolean
}

export function issueName(code: string) {
  const labels: Record<string, string> = {
    silent: ui('Silent recording', '录音无声'),
    nonfinite: ui('Unreadable samples', '音频采样异常'),
    saturation: ui('Possible distortion', '可能失真'),
    hidden_clipping: ui('Possible clipping', '可能削波'),
    click: ui('Possible click', '可能有爆音'),
    pause: ui('Long pause', '停顿过长'),
    words: ui('Wording mismatch', '台词不符'),
    contraction: ui('Possible contraction', '可能是缩略读法'),
    homophone: ui('Possible homophone', '可能是同音字'),
    readings_differ: ui('Two different readings', '两次识别不一致'),
    script_laughter: ui('Possible scripted laugh', '可能是原文提示的笑声'),
    cast: ui('Possible speaker change', '说话人可能有变'),
    ambiguous_cast: ui('Unclear voice match', '音色匹配不确定'),
    role_voice: ui('Character changed voices', '角色换了音色'),
    level_jump: ui('Abrupt level change', '音量突变'),
    faster_than_cue: ui('Reading may be too fast', '可能读得过快'),
    slower_than_cue: ui('Reading may be too slow', '可能读得过慢'),
    voice: ui('Voice consistency', '声音一致性'),
    reference_audio: ui('Possible reference playback', '可能读出了参考录音'),
    repeated_line: ui('Repeated sentence', '台词重复'),
    rushed: ui('Fast delivery', '语速过快'),
    slow: ui('Slow delivery', '语速偏慢'),
    delivery: ui('Delivery mismatch', '表演与指导不符'),
    voiced_whisper: ui('Whisper sounds voiced', '耳语中可能有正常发声'),
    script_whisper: ui('Script calls for a whisper', '原文提示此处应为耳语'),
  }
  return labels[code] ?? tr('Listen again')
}

export function unavailable(keys?: string[]) {
  if (!keys?.length) return ''
  const labels: Record<string, string> = {
    'transcribe/1': ui('Transcription', '语音识别'),
    'embed_speaker/1': ui('Speaker match', '说话人匹配'),
    'emotion/1': ui('Emotion', '情绪'),
    cast: ui('Other voices', '其他声音'),
    reference: ui('Reference clip', '参考片段'),
    artifacts: ui('Clicks and clipping', '爆音与削波'),
    whisper: ui('Whisper delivery', '耳语表演'),
    relative_pace: ui('Pace comparison', '语速对比'),
    continuity: ui('Previous take', '上一句录音'),
  }
  return tr('Unavailable checks') + ' · ' + keys.map((k) => labels[k] ?? k).join(ui(', ', '、'))
}
