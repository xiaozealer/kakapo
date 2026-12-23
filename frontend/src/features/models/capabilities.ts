// The Model Library's capability groups. Each model is listed once, in the group of its task (the server's
// registry.TASKS, kept as the task subgroup and its deep link), and its badges come from its real operations.
import type { Models } from './catalog'
import { messages } from '../../locales/messages'

type Words = (typeof messages)['en']
export const CAPABILITIES = ['language', 'speech', 'listening', 'editing', 'generation'] as const
export type Capability = (typeof CAPABILITIES)[number] | 'other'

// A task's capability. A task the studio does not know falls back to its first known operation, else "other".
const BY_TASK: Record<string, Capability> = {
  llm: 'language',
  translate: 'language',
  speech: 'speech',
  designing: 'speech',
  convert: 'speech',
  listening: 'listening',
  editing: 'editing',
  cleaning: 'editing',
  music: 'generation',
  sfx: 'generation',
}
const BY_OP: Record<string, Capability> = {
  chat: 'language',
  translate: 'language',
  speak: 'speech',
  design_voice: 'speech',
  convert_voice: 'speech',
  transcribe: 'listening',
  diarize: 'listening',
  emotion: 'listening',
  embed_speaker: 'listening',
  score_quality: 'listening',
  separate: 'editing',
  enhance: 'editing',
  edit_speech: 'editing',
  music: 'generation',
  sfx: 'generation',
}
const opName = (contract: string) => contract.split('/')[0]

export function capabilityOf(task: string, operations: readonly string[] = []): Capability {
  return BY_TASK[task] ?? operations.map((op) => BY_OP[opName(op)]).find(Boolean) ?? 'other'
}

export const GROUP_WORDS: Record<Capability, keyof Words> = {
  language: 'capLanguage',
  speech: 'capSpeech',
  listening: 'capListening',
  editing: 'capEditing',
  generation: 'capGeneration',
  other: 'capOther',
}

// One badge per operation. An operation used only when named ([[op]] auto = false) says so: a model's voice design
// is the studio's Design a Voice… (several takes, heard and scored) only when it may be chosen for it; one used only
// when named makes the starter voices (one take, nothing judges it).
const BADGES: Record<string, keyof Words> = {
  chat: 'capChat',
  translate: 'capTranslate',
  speak: 'capSpeak',
  design_voice: 'capDesignScored',
  convert_voice: 'capConvert',
  transcribe: 'capTranscribe',
  diarize: 'capDiarize',
  emotion: 'capEmotion',
  embed_speaker: 'capVoiceprint',
  score_quality: 'capQuality',
  separate: 'capSeparate',
  enhance: 'capEnhance',
  edit_speech: 'capEditSpeech',
  music: 'capMusic',
  sfx: 'capSfx',
}
const NAMED: Record<string, keyof Words> = { speak: 'capSpeakNamed', design_voice: 'capDesignStarter' }

// The local Director's folder can translate when ready. Catalogued chat plugins
// use their declared contracts, even when they are assigned to the Director.
export function localOperations(model: Models['llm']['options'][number], models?: Models | null) {
  return models?.translation?.local &&
    models.llm.current === model.id &&
    model.weight_bytes != null &&
    !model.needs_setup
    ? ['chat/1', 'translate/1']
    : ['chat/1']
}

export interface Badge {
  op: string
  key: keyof Words
  named: boolean
}
export function badges(operations: readonly string[] = [], namedOnly: readonly string[] = []): Badge[] {
  const seen = new Set<string>()
  return operations.flatMap((contract) => {
    const op = opName(contract)
    if (seen.has(op)) return []
    seen.add(op)
    const named = namedOnly.includes(contract)
    const key = (named && NAMED[op]) || BADGES[op]
    return key ? [{ op, key, named }] : []
  })
}

// Sizes of one model: rows of a task whose names differ only by a trailing parameter count ("… 0.8B", "… 2B")
// are one model with a size choice. Anything else stays its own row.
const SIZE = /\s+(\d+(?:\.\d+)?\s*[BM])$/i
export function sizeOf(name: string) {
  return SIZE.exec(name)?.[1]?.replace(/\s+/g, '') ?? ''
}
interface Sized {
  id: string
  name: string
  task: string
  operations?: readonly string[]
  namedOnly?: readonly string[]
}
export interface Series<T extends Sized> {
  key: string
  name: string
  members: T[]
}
export function series<T extends Sized>(rows: readonly T[]): Series<T>[] {
  const out: Series<T>[] = []
  const byKey = new Map<string, Series<T>>()
  for (const row of rows) {
    const size = sizeOf(row.name)
    const name = size ? row.name.replace(SIZE, '') : row.name
    // A display name alone cannot identify a plugin family.
    const key = size
      ? JSON.stringify([row.id.split('.')[0], row.task, name, row.operations, row.namedOnly])
      : `\u0001${row.id}`
    const found = byKey.get(key)
    if (found) found.members.push(row)
    else {
      const one = { key, name, members: [row] }
      byKey.set(key, one)
      out.push(one)
    }
  }
  return out.flatMap((s) => {
    const sizes = new Set(s.members.map((m) => sizeOf(m.name).toUpperCase()))
    if (sizes.size > 1 && sizes.size === s.members.length) return [s]
    // If a size label is ambiguous, retain a separate row for every plugin.
    return s.members.map((m) => ({ key: `\u0001${m.id}`, name: m.name, members: [m] }))
  })
}

// What a row must never hide: its work in progress, a failure, its use, what is installed, the one to start with and
// a set-up step it still needs here.
export interface Shown {
  running?: boolean
  failed?: boolean
  installed?: boolean
  action?: string
  primary?: boolean
  note?: string
  runsHere?: boolean
}
export function standing(row: Shown) {
  // a note on a model with no build for this computer only says so: nothing there is left to set up
  const needs = !!row.note && row.runsHere !== false
  return !!(row.running || row.failed || row.installed || row.action === 'current' || row.primary || needs)
}

/** The member a size choice shows: an active download takes precedence over a manual pick. A failed
 *  download is visible by default, but must not lock the user out of choosing a different size. */
export function preferred<T extends Shown & { id: string }>(
  members: readonly T[],
  picked?: string,
  revealed?: string,
) {
  const reveal = members.find((m) => m.id === revealed)
  if (reveal) return reveal
  const urgent = members.find((m) => m.running)
  if (urgent) return urgent
  const chosen = members.find((m) => m.id === picked)
  if (chosen) return chosen
  return (
    members.find((m) => m.failed) ??
    members.find((m) => m.action === 'current') ??
    members.find((m) => m.installed) ??
    members.find((m) => m.primary) ??
    members[0]
  )
}

/** A task's alternatives: those standing stay in view, the rest fold behind "N more"; with nothing standing the
 *  first stays in view. */
export function fold<T>(units: readonly T[], stands: (unit: T) => boolean) {
  const shown = units.filter(stands)
  const base = shown.length ? shown : units.slice(0, 1)
  return { shown: base, folded: units.filter((u) => !base.includes(u)) }
}
