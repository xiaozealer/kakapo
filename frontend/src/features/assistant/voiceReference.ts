import { reactive } from 'vue'
import type { Context } from './protocol'

/** The operation the reference is for: converting audio to the voice, or speaking text in it. */
export type VoiceReferenceOp = 'convert_voice/1' | 'speak/1'

/** What the voice reference picker hands back. `key` is the trimmed audio's artifact. `source` says where it came
 *  from: "bank:" + JSON [bank, voice, clip id] for a saved voice's clip, a project clip's id, or the artifact key of
 *  the original upload. `start_s` and `end_s` are the trimmed range within that source. */
export interface VoiceReferenceResult {
  key: string
  name: string
  text?: string
  voice?: string
  bank?: string
  source: string
  start_s: number
  end_s: number
}

export interface VoiceReferenceOptions {
  project: string | null
  op: VoiceReferenceOp
  onUse: (result: VoiceReferenceResult) => void
  onCancel: () => void
}

/** Mounts the universal voice reference picker in `host`; returns the function that unmounts it. */
export type MountVoiceReference = (host: HTMLElement, options: VoiceReferenceOptions) => () => void

declare global {
  interface Window {
    mountVoiceReference?: MountVoiceReference
  }
}

// The user asking for their own voice, in English or Chinese ("use my voice", "in my own voice", "用我的声音").
const OWN =
  /\bmy\s+(?:own\s+)?(?:singing\s+|speaking\s+)?(?:voice|vocals?)\b|\bsounds?\s+like\s+me\b|(?:我|自己)(?:自己)?的?(?:声音|嗓音|嗓子|音色|歌声|声线)/i
// Words that name audio to change, rather than text to speak.
const CONVERTS =
  /\b(?:songs?|sing(?:s|ing)?|sung|vocals?|covers?|tracks?|recordings?|clips?)\b|歌|唱|曲|录音|片段|音轨|这段/i
const KEY = /^[0-9a-f]{64}$/

export const asksForOwnVoice = (text: string) => OWN.test(text)

/** Converting audio when the words name audio or a clip is selected outside a book; otherwise speaking text. */
export function voiceReferenceOp(text: string, context: Pick<Context, 'clip' | 'book'>): VoiceReferenceOp {
  return CONVERTS.test(text) || (!!context.clip && !context.book) ? 'convert_voice/1' : 'speak/1'
}

export function isVoiceReferenceResult(value: unknown): value is VoiceReferenceResult {
  const r = value as Partial<VoiceReferenceResult> | null
  return (
    !!r &&
    typeof r === 'object' &&
    typeof r.key === 'string' &&
    KEY.test(r.key) &&
    typeof r.name === 'string' &&
    typeof r.source === 'string' &&
    r.source.length > 0 &&
    typeof r.start_s === 'number' &&
    typeof r.end_s === 'number' &&
    Number.isFinite(r.start_s) &&
    Number.isFinite(r.end_s) &&
    r.start_s >= 0 &&
    r.start_s < r.end_s &&
    (r.voice === undefined || typeof r.voice === 'string') &&
    (r.bank === undefined || typeof r.bank === 'string')
  )
}

export interface VoicePicker {
  op: VoiceReferenceOp
  project: string | null
  /** Opened from the attach menu, not suggested by the message: it stays while the message changes. */
  explicit: boolean
  serial: number
}
export interface Composer {
  draft: string
  context: Context
  busy: boolean
  /** An audio reference is attached or attaching already. */
  referenced: boolean
}

/** When the inline picker shows: suggested while the message asks for the user's own voice and has no audio reference
 *  yet, or opened from the attach menu. Dismissed, it stays away until the message stops asking. */
export function useVoiceReference(read: () => Composer) {
  let dismissed = false
  let serial = 0
  const self = reactive({
    picker: null as VoicePicker | null,
    open(explicit = true) {
      const { draft, context } = read()
      self.picker = {
        op: voiceReferenceOp(draft, context),
        project: context.project ?? null,
        explicit,
        serial: ++serial,
      }
    },
    close() {
      self.picker = null
      dismissed = asksForOwnVoice(read().draft)
    },
    used() {
      self.picker = null
      dismissed = true
    },
    sync() {
      const { draft, busy, referenced } = read()
      if (!asksForOwnVoice(draft)) {
        dismissed = false
        if (self.picker && !self.picker.explicit) self.picker = null
      } else if (!self.picker && !dismissed && !busy && !referenced) self.open(false)
    },
    /** The panel's project changed: a picker for another project goes. */
    moved(project?: string) {
      if (self.picker && self.picker.project !== (project ?? null)) self.picker = null
    },
  })
  return self
}
