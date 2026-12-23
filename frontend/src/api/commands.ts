import type { Reply } from '../features/assistant/protocol'
import { action, editor } from './editor'
import type { useStudio } from '../stores/studio'

export interface ControlUndo {
  title: string
  undo: () => boolean
}

export interface Command {
  title: string
  run: () => void
  detail?: string
  // Local identity for volatile controls, never included in the model menu.
  guard?: string
  proposalOnly?: boolean
  disabledReason?: string
  // Only an opted-in handler may bind server-validated arguments to a native control.
  forProposal?: (reply: Reply) => Command | undefined
}

// Private state lives with its editor object. A serialized command only carries
// an opaque ID. Remember the latest ID per control so switching A → B → A
// cannot reactivate an earlier approval. Slots are fixed control names.
const controls = new WeakMap<object, Map<string, { state: unknown[]; id: string }>>()
const latest = new Map<string, string>()
let serial = 0

export function guardCurrent(owner: object, slot: string, id: string, ...state: unknown[]) {
  const prior = controls.get(owner)?.get(slot)
  return (
    latest.get(slot) === id &&
    prior?.id === id &&
    prior.state.length === state.length &&
    prior.state.every((value, i) => value === state[i])
  )
}

export function localGuard(owner: object, slot: string, ...state: unknown[]) {
  let slots = controls.get(owner)
  if (!slots) {
    slots = new Map()
    controls.set(owner, slots)
  }
  const prior = slots.get(slot)
  if (prior && guardCurrent(owner, slot, prior.id, ...state)) return prior.id
  const id = String(++serial)
  slots.set(slot, { state, id })
  latest.set(slot, id)
  return id
}

// The same trusted handlers back the palette and the assistant. Only the
// semantic keys leave this view. Never send library titles or local paths.
export function commands(studio: ReturnType<typeof useStudio>, t: (key: string) => string) {
  const items = new Map<string, Command>()
  function add(id: string, title: string, run: () => void) {
    items.set(id, { title, run })
  }
  if (studio.library.own) add('new_chapter', t('newChapter'), () => action('new-own'))
  add('import_book', t('import'), () => action('new-book'))
  if (studio.library.projects) {
    add('open_new_project_dialog', t('newProject'), () => action('new-proj'))
    add('browse_templates', t('templates'), () => action('new-tpl'))
  }
  add('open_models', t('models'), editor.models)
  add('open_voice_recorder', t('record'), () => action('recvoice2'))
  add('import_voice', t('add'), () => action('addvoice2'))
  add('open_exports', t('exports'), () => action('tab-exports'))
  add('show_keyboard_shortcuts', t('shortcuts'), editor.keys)
  return items
}
