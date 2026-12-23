export interface Take {
  key: string
  url: string
  seconds: number | null
}

interface Alternative extends Take {
  ticket: string
  version: string | null
  choice: string | null
  reason: string | null
}

interface Panel {
  enabled: boolean
  current: Take | null
  alternatives: Alternative[]
  history: { version: string; chapter: number; position: number }[]
}

interface LineComparison {
  text: string
  number: number
  data: Panel
  save: (ticket: string, rating: string, reason: string) => Promise<Panel>
}

// A book can retain choices after every take has gone. No audio or save permission is needed.
export type Comparison = (LineComparison | { book: string; history: Panel['history'] }) & {
  withdraw: (version: string) => Promise<unknown>
}

export function auditionOrder(current: Take | null, other: Take | undefined, flip: boolean) {
  if (!current || !other || current.key === other.key) return []
  return flip ? [other, current] : [current, other]
}

export function comparisonReasons(ui: (en: string, zh: string) => string): Record<string, string> {
  return {
    delivery: ui('Acting and emotion', '表演和情绪'),
    naturalness: ui('Naturalness', '自然度'),
    words: ui('Words and pronunciation', '用词和发音'),
    identity: ui('Voice consistency', '声音一致性'),
    pacing: ui('Pacing', '节奏'),
    clarity: ui('Audio clarity', '音频清晰度'),
  }
}
