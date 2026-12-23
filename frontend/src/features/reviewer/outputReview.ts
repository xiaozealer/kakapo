// A project handle deliberately carries no file paths. The server binds it to a verified revision.
import { serverText } from '../../api/shared'

export interface Handle {
  clip: string
  take: string
}
export interface Clip extends Handle {
  name: string
  kind: string
  start_s: number
  duration_s: number
  takes: string[]
  transcript: boolean
  originals?: { preservation?: string; joins?: string }
  playing: boolean
  level_editable: boolean
}
export interface Profile {
  checks: string[]
  judgment: string[]
  mix: boolean
}
export interface Choices {
  contract: 'review/1'
  revision: string
  clips: Clip[]
  profiles: Record<string, Profile>
}
export interface Brief {
  script?: string
  translation?: string
  source_text?: string
  brief?: string
  terms?: string
  mood?: string
  whisper?: boolean
  cue_s?: number
  duration_s?: number
  speakers?: number
  target_lufs?: number
  min_rate?: number
  side?: string
  approach_from?: 'left' | 'right'
  music_break_clip?: string
  language?: string
}
export type ReviewRole = 'target' | 'source' | 'reference' | 'context'
export type Approach = {
  side: 'left' | 'right'
  contacts: { start_s: number; end_s: number; pan: number; peak_rms_db: number }[]
  speech_s: number
  gap_s: number
  gap_range_s: [number, number]
  initial_pan: number
  final_pan: number
  rise_db: number
}
type Blocked = { state: 'blocked'; reason: string }
type MusicTake = { state: 'preview' | 'undo'; clip: string; name: string; fade_s: number }
type MusicDuck = MusicTake & { start_s: number; end_s: number; reduction_db: number }
type MusicBreak = {
  clip: string
  name: string
  start_s: number
  end_s: number
  threshold_dbfs: number
  max_rms_dbfs: number | null
  window_s: number
  clear: boolean
  repair?: Blocked | MusicTake
}
type Action = 'ask' | 'repair' | 'regenerate' | 'accept'
export interface Finding {
  code: string
  check: string
  message: string
  at_s: number | null
  end_s: number | null
  action: Action
  evidence: Record<string, unknown>
}
export interface Report {
  contract: 'review/1'
  workflow: string
  target: {
    project: string
    revision: string
    mix?: boolean
    clip?: string
    take?: string
    seconds: number
    start_s: number
    trim_s: number
    source?: Handle
    reference?: Handle
  }
  models: Record<string, string>
  checked: string[]
  evidence: Record<string, Record<string, unknown> | boolean> & {
    approach?: Approach
    music_break?: MusicBreak
    masking?: Record<string, unknown> & { repair?: Blocked | MusicDuck }
  }
  missing: Record<string, string>
  uncertain: Record<string, string>
  findings: Finding[]
  recommendation: Action
}

// A chosen line asks for silence. Only an unprompted mix check can suggest a quieter passage.
export function musicCue(report?: Report, line?: string) {
  if (!report?.target.mix) return
  const cue = report.evidence.music_break
  if (line) {
    if (cue) return { kind: 'music-break', passage: cue, repair: cue.repair } as const
    return
  }
  const repair = report.evidence.masking?.repair
  if (!cue && repair)
    return {
      kind: 'music-duck',
      passage: repair.state === 'blocked' ? undefined : repair,
      repair,
    } as const
}

export type MusicCue = NonNullable<ReturnType<typeof musicCue>>
export type ScoreAction = 'apply' | 'undo'
type Endpoint = '' | 'listen' | 'music-duck/current' | `${MusicCue['kind']}/${'preview' | ScoreAction}`

// A historical or muted take is independent only if the same audio is absent
// from the output, including copies on other tracks.
export function comparisons(clips: Clip[], target: string) {
  const used = new Set(
    clips.filter((c) => (target === 'mix' ? c.playing : c.clip === target)).map((c) => c.take),
  )
  return clips.flatMap((c) =>
    c.takes
      .map((take, i) => ({
        key: c.clip + '/' + take,
        name: c.name,
        n: i + 1,
        current: c.take === take,
        clip: c.clip,
        take,
      }))
      .filter((item) => !used.has(item.take)),
  )
}

export function musicBreakLines(clips: Clip[], target: string, profile?: Profile) {
  if (target !== 'mix' || !profile?.mix || !profile.checks.includes('music_break')) return []
  const playing = clips.filter((c) => c.playing && c.duration_s > 0)
  if (!playing.some((c) => c.kind === 'music')) return []
  return playing
    .filter((c) => c.kind === 'dialogue' && c.duration_s >= 0.1)
    .sort((a, b) => a.start_s - b.start_s)
}

export function canLevel(report: Report, clip: Clip) {
  return (
    clip.level_editable &&
    clip.playing &&
    ['dialogue', 'reference'].includes(clip.kind) &&
    !report.target.mix &&
    report.target.clip === clip.clip &&
    report.target.take === clip.take &&
    report.checked.includes('balance') &&
    report.findings.some(
      ({ code, check, action, evidence: { gain_db } }) =>
        code === 'quiet' &&
        check === 'balance' &&
        action === 'repair' &&
        typeof gain_db === 'number' &&
        Number.isFinite(gain_db) &&
        gain_db > 0,
    )
  )
}

export function scoreSamples(report: Report): number[] {
  const quality = report.evidence.quality
  const starts = quality && typeof quality === 'object' && quality.sample_starts_s
  return Array.isArray(starts)
    ? starts.filter((at) => Number.isFinite(at) && at >= 0 && at < report.target.seconds)
    : []
}

export function coverage(report: Report) {
  if (!report.checked.length) return 'none'
  if (
    Object.keys(report.missing).length ||
    Object.keys(report.uncertain).length ||
    scoreSamples(report).length
  )
    return 'partial'
  return 'complete'
}

export const clock = (s: number) => {
  const t = Math.round(s * 100)
  return Math.floor(t / 6000) + ':' + ((t % 6000) / 100).toFixed(2).padStart(5, '0')
}
export function inputs(brief: Brief) {
  const intent: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(brief)) {
    if (value === undefined || value === false || (typeof value === 'string' && !value.trim())) continue
    intent[key] =
      key === 'terms'
        ? String(value)
            .split(/[，,\n]/)
            .map((v) => v.trim())
            .filter(Boolean)
        : typeof value === 'string'
          ? value.trim()
          : value
  }
  return intent
}

export class StaleReview extends Error {}

export async function request(
  id: string,
  abort: AbortSignal | undefined,
  body?: object,
  action: Endpoint = '',
) {
  const r = await fetch(
    '/api/projects/' + encodeURIComponent(id) + '/review' + (action ? '/' + action : ''),
    {
      method: body ? 'POST' : 'GET',
      body: body ? JSON.stringify(body) : undefined,
      headers: body ? { 'Content-Type': 'application/json' } : {},
      signal: abort,
      cache: 'no-store',
    },
  )
  if (!r.ok) {
    if (body && (r.status === 409 || r.status === 404)) throw new StaleReview()
    const error = await r.json().catch(() => ({}))
    throw new Error(serverText(typeof error.detail === 'string' ? error.detail : r.statusText))
  }
  return r
}

type UI = (en: string, zh: string) => string
export const undoMusic = (kind: MusicCue['kind'], ui: UI) =>
  kind === 'music-duck' ? ui('Undo music ducking', '撤销配乐压低') : ui('Undo music break', '撤销配乐留白')
export function maskingDips(masking: Report['evidence']['masking'], ui: UI) {
  if (masking?.repair?.state !== 'undo' || masking.regions !== 0) return ''
  const { below_target_windows: dips, overlap_windows: total, threshold_db: margin } = masking
  if (
    typeof dips !== 'number' ||
    !Number.isInteger(dips) ||
    dips <= 0 ||
    typeof total !== 'number' ||
    !Number.isInteger(total) ||
    total < dips ||
    typeof margin !== 'number' ||
    !Number.isFinite(margin)
  )
    return ''
  return ui(
    `No sustained masking. Dialogue still falls below the ${margin} dB margin in ${dips} of ${total} overlapping windows.`,
    `未发现持续遮蔽。对白与配乐重叠的 ${total} 个时间窗中，仍有 ${dips} 个的对白余量低于 ${margin} dB。`,
  )
}
const words: Record<string, [string, string]> = {
  audiobook: ['Audiobook', '有声书'],
  game_dialogue: ['Game dialogue', '游戏对白'],
  voice_clone: ['Voice cloning', '声音克隆'],
  voice_design: ['Voice design', '声音设计'],
  voice_conversion: ['Voice conversion', '变声'],
  voiceover: ['Voiceover', '配音'],
  commercial: ['Commercial', '广告'],
  podcast: ['Podcast', '播客'],
  recording: ['Recording', '录音'],
  cleanup: ['Audio cleanup', '音频修复'],
  transcript_edit: ['Transcript edit', '文本剪辑'],
  transcription: ['Transcription', '转录'],
  diarization: ['Speaker labels', '说话人标注'],
  translation: ['Translation', '翻译'],
  dubbing: ['Dubbing', '译制配音'],
  separation: ['Stem separation', '音轨分离'],
  drama: ['Audio drama', '广播剧'],
  music: ['Music', '音乐'],
  sfx: ['Sound effects', '音效'],
  mastering: ['Mix & master', '混音与母带'],
  signal: ['Signal', '信号'],
  artifacts: ['Clicks & clipping', '爆音和削波'],
  transcript: ['Words', '台词'],
  confirmation: ['Second reading', '第二次识别'],
  speaker: ['Voice match', '音色匹配'],
  voice_change: ['Voice change', '音色变化'],
  performance: ['Performance', '演绎'],
  duration: ['Duration', '时长'],
  continuity: ['Continuity', '连贯性'],
  quality: ['Speech quality', '语音质量'],
  terms: ['Required terms', '指定词语'],
  loudness: ['Loudness', '响度'],
  hum: ['Mains hum', '电流声'],
  balance: ['Speaker levels', '说话人音量'],
  segments: ['Segment timing', '片段时间'],
  masking: ['Dialogue clarity', '对白清晰度'],
  music_break: ['No music over this line', '此句不配乐'],
  joins: ['Edit points', '剪辑点'],
  preservation: ['Speech preservation', '语音保留'],
  dropouts: ['New gaps in audio', '新增声音缺口'],
  dropout: ['Audio dropout', '声音中断'],
  speakers: ['Speakers', '说话人'],
  sync: ['Cue timing', '提示点同步'],
  alignment: ['Stem alignment', '音轨对齐'],
  stereo: ['Stereo balance', '立体声平衡'],
  approach: ['Approaching footsteps', '脚步声靠近'],
  mix: ['Project mix', '项目混音'],
  meaning: ['Meaning', '语义'],
  acting: ['Acting', '情感演绎'],
  brand: ['Brand fit', '品牌风格'],
  identity: ['Identity', '声音身份'],
  brief: ['Creative brief', '创作要求'],
  spatial_continuity: ['Spatial continuity', '空间连续性'],
  character: ['Character', '角色'],
  naturalness: ['Naturalness', '自然度'],
  spelling: ['Spelling', '用字'],
  attribution: ['Who said what', '说话人归属'],
  background: ['Background', '背景音'],
  isolation: ['Isolation', '分离效果'],
  scene: ['Scene', '场景'],
  relevance: ['Fit to scene', '场景匹配'],
  timing: ['Timing', '节奏'],
  recognition: ['Recognition', '识别'],
  emotion: ['Emotion', '情感'],
  whisper: ['Whisper', '耳语'],
  manuscript_cue: ['Narration cue', '旁白提示'],
  direction_target: ['Acting cue', '表演提示'],
  cast_evidence: ['Voice comparison', '音色比较'],
  relative_pace: ['Pace comparison', '语速对比'],
  comparable_reference_needed: [
    'Needs a longer reference in the same language',
    '需要相同语言的较长参考片段',
  ],
  previous_take_unavailable: ['Previous line unavailable', '上一句录音不可用'],
  pace: ['Pace', '语速'],
  retained: ['Retained audio', '保留音频'],
  source_words: ['Saved source words', '已保存的原音台词'],
  cast: ['Cast comparison', '角色音色对比'],
  reference: ['Voice reference', '音色参考'],
  'embed_speaker/1': ['Voice model', '音色模型'],
  'transcribe/1': ['Recognition model', '语音识别模型'],
  'emotion/1': ['Emotion model', '情感模型'],
  'score_quality/1': ['Quality model', '质量模型'],
  'diarize/1': ['Speaker model', '说话人模型'],
  accept: ['Checks passed', '检查通过'],
  repair: ['Review a fix', '检查修复建议'],
  regenerate: ['Try a new take', '建议重录'],
  ask: ['Listen and decide', '请复听确认'],
}
const reasons: Record<string, [string, string]> = {
  verify_source_pair: ['Check that the source covers the same passage', '请确认原音与输出为同一段内容'],
  single_reading: ['Only one recognizer could compare these words', '仅一个识别模型可以对照这段话'],
  readings_differ: [
    'Recognizers disagree. Compare the original and output by ear.',
    '识别结果不一致，请对照原音和输出复听。',
  ],
  unverified_history: [
    'The saved changes could not be verified. Compare the original take.',
    '无法核对已保存的更改。请对比原始录音。',
  ],
  partial_score: ['Limited speech quality estimate', '语音质量估计仅供参考'],
  listen_in_context: ['Listen in context', '请结合前后文复听'],
  compare_with_brief: ['Compare with your listening notes', '请对照复听要求'],
  incomplete: ['The model returned incomplete results', '模型返回的结果不完整'],
  matching_source_needed: ['Choose a matching source recording', '请选择相匹配的源录音'],
  original_take_needed: ['Choose the original take', '请选择原始录音'],
  invalid_map: ['Check the saved cut points', '请核对已保存的剪辑点'],
  no_join_in_range: ['No edit points in this selection', '所选范围内没有剪辑点'],
  untrimmed_takes_needed: ['Choose untrimmed takes', '请选择未裁剪的录音'],
  no_source_words: ['No speech recognized in the source', '未在原音中识别到台词'],
  separate_dialogue_and_bed_needed: ['Use separate dialogue and background tracks', '请将对白与背景音分轨'],
  incomplete_stems: ['Some tracks are incomplete', '部分音轨不完整'],
  unreadable_stems: ['Could not read the tracks', '无法读取音轨'],
  insufficient_dialogue: ['Not enough audible dialogue', '可听的对白不足'],
  playing_line_needed: ['Choose a playing dialogue clip', '请选择参与混音的对白片段'],
  playing_music_needed: ['Use a separate, unmuted music track', '请使用单独且未静音的音乐轨'],
  shorter_music_cue_needed: [
    'Choose a line up to 5.5 seconds for a full audition',
    '请选择不超过 5.5 秒的对白，以便完整试听',
  ],
  shorter_duck_needed: [
    'This passage exceeds 20 seconds. Adjust the music on the timeline.',
    '这段对白超过了 20 秒。请在时间线上调整配乐音量。',
  ],
  isolated_music_needed: [
    'Automatic lowering needs a mix with only the dialogue and one music clip.',
    '自动降低音量时，混音中只能有对白和一个配乐片段。',
  ],
  manual_mix_needed: ['Adjust the music level by hand on the timeline.', '请在时间线上手动调整配乐音量。'],
  one_score_needed: [
    'Adjust overlapping music clips individually on the timeline',
    '请在时间线上分别调整叠加的音乐片段',
  ],
  editable_score_needed: [
    'The music needs an editable audio clip on an unlocked track',
    '请使用未锁定音轨上的可编辑音乐录音',
  ],
  pcm_score_needed: [
    'Use a PCM WAV at the project sample rate for an exact edit',
    '请使用与项目采样率相同的 PCM WAV，确保精确编辑',
  ],
  shorter_score_needed: ['Choose a shorter music clip for this edit', '请使用较短的音乐片段进行此编辑'],
  score_edges_needed: [
    'The music needs 100 ms before and after the line for fades',
    '配乐需在对白前后各留出 100 毫秒进行淡入淡出',
  ],
  file_unavailable: ['Audio file unavailable', '音频文件不可用'],
  measurement_failed: ['Loudness measurement failed', '响度测量失败'],
  measurement_timeout: ['Loudness measurement timed out', '响度测量超时'],
  invalid_signal: ['Invalid audio signal', '音频信号无效'],
  audible_signal_needed: ['Choose audible audio', '请选择有声片段'],
  longer_passage_needed: ['Choose a longer passage', '请选择更长的段落'],
  previous_performance_needed: ['Choose a previous performance', '选择上一段表演'],
  dry_speech_needed: ['Choose isolated speech', '请选择单独的人声'],
  script_needed: ['Add the expected words', '请添加预期台词'],
  reference_or_model_needed: ['Choose a reference and check the voice model', '选择参考音频并检查音色模型'],
  independent_reference: ['Use a separate target voice clip', '请选择独立的目标音色片段'],
  similar_match: ['Little change in similarity. Compare by ear.', '相似度变化很小，请听辨音色。'],
  source_needed: ['Select a source', '选择源音频'],
  edit_map_needed: ['Choose an edit with saved cut points', '选择有剪辑记录的音频'],
  source_and_translation_needed: ['Supply source and translated text', '输入原文和译文'],
  output_text_needed: ['Output text unavailable', '无输出文本'],
  verified_text_needed: ['Confirm the words first', '请先核对台词'],
  cue_and_audio_needed: ['Add a cue time', '请添加提示时间'],
  recognition_unavailable: ['Speech recognition unavailable', '语音识别不可用'],
  unavailable: ['No eligible local model', '无符合要求的本地模型'],
  unsupported_audio: ['Unsupported audio format or duration', '格式或时长不支持'],
  shorter_clip_needed: ['Choose a shorter clip', '请选择更短的片段'],
  shorter_reference_needed: [
    'Choose a voice reference of 30 seconds or less',
    '请选择不超过 30 秒的音色参考',
  ],
  longer_recording_needed: ['Needs at least 3 seconds', '需要至少三秒'],
  mix_needed: ['Select the full mix', '请选择完整混音'],
  transcript_needed: ['Transcribe the clip first', '请先转录片段'],
  absent: ['No speaker labels', '无说话人标注'],
  insufficient: ['Needs two clear voices', '需要两位清晰的说话人'],
  invalid: ['Check the saved labels', '请核对已保存的标注'],
  insufficient_signal: ['Insufficient audible evidence', '可听信号不足'],
  too_short_or_quiet: ['Too short or quiet', '过短或过轻'],
  ffmpeg_unavailable: ['FFmpeg unavailable', 'FFmpeg 不可用'],
  stereo_output_needed: ['Requires stereo output', '需要立体声输出'],
  reply_needed: ['Choose the dialogue stem', '请选择对白分轨'],
  playing_stems_needed: ['Use the audible, current take of each stem', '请使用两个分轨当前可听的版本'],
  unaltered_stems_needed: [
    'Use a stereo project with no extra pan, fades or trims on these stems',
    '请使用立体声项目，这两个分轨不应另加声像、淡出或裁剪',
  ],
  approach_side_needed: ['Choose a starting side', '请选择起始方位'],
  wav_stems_needed: ['Use separate WAV stems', '请使用分开的 WAV 音轨'],
  matching_clocks_needed: [
    'Both stems need the same timeline start, sample rate and length',
    '两个分轨的时间线起点、采样率和长度须一致',
  ],
  short_stems_needed: ['Use 1–60 s stems at 8–96 kHz', '请使用 1 至 60 秒、8 至 96 kHz 的分轨'],
  stereo_effect_needed: ['Choose a stereo effects stem', '请选择立体声音效分轨'],
  separate_steps_needed: [
    'Needs at least four distinct steps in isolation',
    '至少需要四步清晰独立的脚步声',
  ],
  audible_reply_needed: ['Choose a stem with an audible reply', '请选择能听清对白的分轨'],
  unclear_reply_onset: [
    'Dialogue start unclear. Listen for background noise or a brief sound before speech.',
    '对白起点不明确，请复听是否有底噪或短促的声音。',
  ],
  mood_or_model_unavailable: ['Emotion or model unavailable', '情感或模型不可用'],
}
export const label = (key: string, ui: UI) => (words[key] ? ui(...words[key]) : key.replaceAll('_', ' '))
export function reason(key: string, ui: UI, kind?: MusicCue['kind']) {
  if (kind === 'music-duck' && key === 'score_edges_needed')
    return ui(
      'Music must cover 400 ms before and after the passage for smooth fades.',
      '这段对白前后各需保留 400 毫秒配乐，以便平滑过渡。',
    )
  if (reasons[key]) return ui(...reasons[key])
  if (/(Error|Timeout)$/.test(key))
    return ui('The model could not complete this check', '模型未能完成此项检查')
  return key.replaceAll('_', ' ')
}
