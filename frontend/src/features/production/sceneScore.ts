import { serverText } from '../../api/shared'
import { StaleReview } from '../reviewer/outputReview'

export interface Choices {
  revision: string
  muted: number
  lines: { id: string; name: string; start: number }[]
  mood: string
  setting: string
  moods: string[]
  settings: string[]
  effects: string[]
  balance: boolean
  can_direct: boolean
}

export interface Saved {
  revision: string
  layers: number
  balanced: number
  undo: string
}

export interface Preview {
  approval: string
  music: [string, number][]
  breaks: number[]
  effects: [string, number][]
  aligned: number
  recognized: number
  rain: boolean
  layers: number
  balanced: number
  avoided: number
  margin: number | null
  dips: number | null
  loudness: { integrated_lufs: number; true_peak_dbtp: number } | null
  blocked: 'peak' | 'missing' | 'overlap' | null
}

export const vocabulary: Record<string, [string, string]> = {
  mystery: ['Mystery', '悬念'],
  urgency: ['Urgency', '急迫'],
  suspicion: ['Suspicion', '疑云'],
  grief: ['Grief', '悲伤'],
  discovery: ['Discovery', '发现'],
  memory: ['Warm memory', '温暖回忆'],
  tension: ['Tension', '紧张'],
  revelation: ['Revelation', '真相揭晓'],
  resolve: ['Determination', '决心'],
  release: ['Relief', '释然'],
  room: ['Room tone', '室内底声'],
  station: ['Station', '车站'],
  platform: ['Platform', '站台'],
  bridge: ['River bridge', '河桥'],
  train: ['Train', '列车'],
  office: ['Office', '办公室'],
  outdoors: ['Outdoors', '户外'],
  archive: ['Archive', '档案室'],
  bell: ['Bell', '钟声'],
  radio: ['Radio', '对讲机'],
  keys: ['Keys', '钥匙'],
  thunder: ['Thunder', '雷声'],
  door: ['Door', '门声'],
  footsteps: ['Footsteps', '脚步声'],
  paper: ['Paper', '翻纸声'],
  switch: ['Switch', '开关'],
  whistle: ['Whistle', '汽笛'],
  rain: ['Rain', '雨声'],
  water: ['Water', '流水'],
  clock: ['Clock', '钟表'],
  knock: ['Knock', '敲门声'],
  silence: ['Music out', '配乐停顿'],
  peak: ['Lower the loudest track and preview again.', '请降低最响轨道的电平并重新预听。'],
  overlap: [
    'Check the dialogue for masking or phase issues before saving.',
    '请先排查人声遮蔽或相位问题。',
  ],
  missing: [
    'Mix checks are incomplete. Check the source clips and FFmpeg.',
    '混音检查未完成。请检查原片段和 FFmpeg。',
  ],
}

export async function scoreRequest(
  project: string,
  action: '' | 'direction' | 'preview' | 'current' | 'apply' | 'undo',
  body?: object,
  signal?: AbortSignal,
) {
  const base = '/api/projects/' + encodeURIComponent(project) + '/cinematic'
  const result = await fetch(action ? base + '/' + action : base, {
    method: action ? 'POST' : 'GET',
    headers: action ? { 'Content-Type': 'application/json' } : {},
    body: body && JSON.stringify(body),
    cache: 'no-store',
    signal,
  })
  if (result.status === 409) throw new StaleReview()
  if (!result.ok) {
    const message = await result.json().catch(() => ({}))
    throw new Error(serverText(message.detail || result.statusText))
  }
  return result
}
