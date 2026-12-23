import { computed, ref, shallowRef, watch } from 'vue'
import { serverText, type Localized } from '../../api/shared'
import { messages } from '../../locales/messages'

export type Value = string | number | boolean
type Values = Record<string, Value>
type Scope = 'defaults' | 'project'
export interface Option {
  type?: string
  enum?: Value[]
  default?: Value
  minimum?: number
  maximum?: number
  step?: number
  advanced?: boolean
  label?: Localized
  about?: Localized
}
// expected: the model's files declare it; verified: the local runtime confirmed it; suggested: read from a model card
// by the local AI agent, never verified and never applied without a click.
export type Evidence = 'expected' | 'verified'
export interface Recommendation {
  value: Value
  source: string
  state: Evidence | 'suggested'
}
type Recommendations = Record<string, Recommendation>
export interface Profile {
  model: string
  name: string
  op: string
  schema: { properties: Record<string, Option> }
  sources?: Record<string, 'runtime' | 'plugin' | 'template'>
  recommendations?: Recommendations
  states?: Record<string, Evidence>
  repo?: string
  revision?: string | null
  defaults: Values
  project: Values
  presets: Record<string, Values>
}
export interface CardAdvice {
  repo: string
  revision: string
  recommendations: Recommendations
}

declare function api(
  url: '/api/model-options/suggest',
  body: { model: string; op: string },
): Promise<CardAdvice>
declare function api(url: string, body?: object): Promise<{ profiles: Profile[] }>
declare const PJ: { id?: string; p?: { name?: string } }
declare function pjShown(): boolean
declare function abMixReady(): boolean

function targetProject() {
  if ((pjShown() || abMixReady()) && PJ.id && PJ.p) return { id: PJ.id, name: PJ.p.name || PJ.id }
}

export function reasoningLabel(value: string, lang: 'en' | 'zh') {
  const t = messages[lang]
  const labels = new Map([
    ['off', t.modelOff],
    ['on', t.modelOn],
    ['minimal', t.reasoningMinimal],
    ['low', t.reasoningLow],
    ['medium', t.reasoningMedium],
    ['high', t.reasoningHigh],
    ['xhigh', t.reasoningExtraHigh],
  ])
  return labels.get(value) ?? value
}

export function profileKey(item: Profile) {
  return JSON.stringify([item.model, item.op])
}

/** A value the option's own control could hold: the same rules the server checks. */
export function accepts(option: Option | undefined, value: unknown): value is Value {
  if (!option) return false
  const kind = option.type
  if (typeof value === 'number') {
    if (!Number.isFinite(value) || (kind && kind !== 'number' && kind !== 'integer')) return false
    if (kind === 'integer' && !Number.isInteger(value)) return false
    if (value < (option.minimum ?? -Infinity) || value > (option.maximum ?? Infinity)) return false
  } else if (typeof value === 'boolean') {
    if (kind && kind !== 'boolean') return false
  } else if (typeof value === 'string') {
    if ((kind && kind !== 'string') || !value.trim() || value.length > 256 || /[\u0000-\u001f]/.test(value))
      return false
  } else return false
  return !option.enum || option.enum.some((choice) => choice === value)
}

/** Only well-formed advice for settings the model already has: never a control of its own. */
function advice(item: Profile | undefined, from: Recommendations | undefined, suggested: boolean) {
  const out: Recommendations = {}
  const fields = item?.schema.properties ?? {}
  for (const [key, rec] of Object.entries(from ?? {})) {
    if (!Object.hasOwn(fields, key) || !rec || typeof rec.source !== 'string') continue
    if ((rec.state === 'suggested') !== suggested || !accepts(fields[key], rec.value)) continue
    if (!suggested && rec.state !== 'expected' && rec.state !== 'verified') continue
    out[key] = { value: rec.value, source: rec.source.slice(0, 80), state: rec.state }
  }
  return out
}

/** The model's own recommendations (expected or verified), which "apply" may put in the draft. */
export function recommended(item: Profile | undefined) {
  return advice(item, item?.recommendations, false)
}

/** Unverified suggestions: the profile's own, then a model-card inspection's for the same repository. */
function matchesCard(item?: Profile, card?: CardAdvice): card is CardAdvice {
  return !!item?.repo && card?.repo === item.repo && (!item.revision || item.revision === card.revision)
}

export function suggested(item: Profile | undefined, card?: CardAdvice) {
  const fromCard = matchesCard(item, card) ? card.recommendations : undefined
  const forced = Object.fromEntries(
    Object.entries(fromCard ?? {}).map(([k, r]) => [k, { ...r, state: 'suggested' as const }]),
  )
  return { ...advice(item, item?.recommendations, true), ...advice(item, forced, true) }
}

/** What applying recommendations changes: settings without an explicit choice whose inherited value differs. */
export function applicable(
  recs: Recommendations,
  draft: Values,
  inherited: (key: string) => Value | undefined,
) {
  // Enumerating the keys lets Vue track new overrides and resets in the draft.
  const explicit = new Set(Object.keys(draft))
  return Object.entries(recs).filter(
    ([key, rec]) => !explicit.has(key) && inherited(key) !== rec.value,
  ) as [string, Recommendation][]
}

export function sameValues(left: Values, right: Values) {
  return (
    Object.keys(left).length === Object.keys(right).length &&
    Object.entries(left).every(([k, v]) => Object.hasOwn(right, k) && right[k] === v)
  )
}

// Keep the model id and operation together, even if several plugins share a label or option.
export function useModelOptions(refreshOn: () => unknown) {
  const project = targetProject()
  const profiles = shallowRef<Profile[]>([])
  const selected = ref('')
  const profile = computed(() => profiles.value.find((p) => profileKey(p) === selected.value))
  const scope = ref<Scope>('defaults')
  const preset = ref('')
  const draft = ref<Values>({})
  const saved = computed(() => profile.value?.[scope.value] ?? {})
  const dirty = computed(() => !sameValues(saved.value, draft.value))
  const saving = ref(false)
  const error = ref('')
  const success = ref(false)
  let revision = 0
  // Model-card inspections, kept with the model and operation they were asked for.
  const cards = shallowRef<Record<string, CardAdvice>>({})
  const inspecting = ref('')
  const cardError = ref('')
  let cardTicket = 0
  const card = computed(() => {
    const result = cards.value[selected.value]
    return matchesCard(profile.value, result) ? result : undefined
  })
  const modelAdvice = computed(() => recommended(profile.value))
  const cardAdvice = computed(() => suggested(profile.value, card.value))

  function reset(values: Values = saved.value) {
    draft.value = { ...values }
    error.value = ''
    success.value = false
    preset.value = ''
  }
  function choose(id: string, target: Scope = 'defaults') {
    if (id !== selected.value) cardError.value = ''
    selected.value = id
    scope.value = target
    reset()
  }
  function inherit(key: string) {
    const item = profile.value
    if (!item) return
    if (scope.value === 'project' && Object.hasOwn(item.defaults, key)) return item.defaults[key]
    return item.schema.properties[key]?.default
  }
  function change(key: string, value?: Value) {
    if (value === undefined) delete draft.value[key]
    else draft.value[key] = value
    error.value = ''
    success.value = false
    preset.value = ''
  }
  function loadPreset(name: string) {
    if (!name) return reset()
    const choices = profile.value?.presets
    if (choices && Object.hasOwn(choices, name)) {
      reset(choices[name])
      preset.value = name
    }
  }
  /** Put the model's recommendations in the draft, keeping every explicit choice already there. */
  function applyRecommendations() {
    for (const [key, rec] of applicable(modelAdvice.value, draft.value, inherit)) change(key, rec.value)
  }

  // Only on the user's click: reads the public model card and may load the local AI agent. Its answer belongs to
  // the model and operation it was asked for; one that comes back after another model was chosen is filed there.
  async function inspect() {
    const item = profile.value
    if (!item?.repo || inspecting.value) return
    const key = profileKey(item)
    const ticket = ++cardTicket
    inspecting.value = key
    cardError.value = ''
    try {
      const result = await api('/api/model-options/suggest', { model: item.model, op: item.op })
      if (ticket !== cardTicket) return
      if (!result || typeof result.repo !== 'string' || typeof result.revision !== 'string') return
      if (result.repo !== item.repo) return
      cards.value = { ...cards.value, [key]: { ...result, recommendations: result.recommendations ?? {} } }
    } catch (reason) {
      if (ticket === cardTicket && selected.value === key)
        cardError.value = serverText(String(reason instanceof Error ? reason.message : reason))
    } finally {
      if (ticket === cardTicket) inspecting.value = ''
    }
  }

  async function load() {
    const ticket = ++revision
    try {
      const query = project ? '?project=' + encodeURIComponent(project.id) : ''
      const result = await api('/api/model-options' + query)
      if (ticket !== revision || saving.value || dirty.value) return
      profiles.value = result.profiles
      if (!profile.value && result.profiles.length) choose(profileKey(result.profiles[0]))
      else reset()
    } catch (reason) {
      if (ticket === revision)
        error.value = serverText(String(reason instanceof Error ? reason.message : reason))
    }
  }
  watch(refreshOn, load, { immediate: true })

  async function persist(item: Profile, target: Scope | 'preset', values: Values | null, name?: string) {
    revision++
    saving.value = true
    try {
      const result = await api('/api/model-options', {
        model: item.model,
        op: item.op,
        project: project?.id,
        scope: target,
        preset: name,
        values: values && Object.keys(values).length ? values : null,
      })
      profiles.value = result.profiles
    } finally {
      saving.value = false
    }
  }

  // The active model shortcut edits one saved default without switching the open settings form.
  async function saveDefault(item: Profile, key: string, value: Value) {
    if (saving.value || dirty.value || !profiles.value.includes(item)) return
    await persist(item, 'defaults', { ...item.defaults, [key]: value })
    if (selected.value === profileKey(item) && scope.value === 'defaults') reset()
  }

  async function save(name?: string, remove = false) {
    const item = profile.value
    if (!item || saving.value) return
    error.value = ''
    success.value = false
    try {
      await persist(item, name ? 'preset' : scope.value, remove ? null : draft.value, name)
      if (name && !remove) preset.value = name
      else reset()
      success.value = true
    } catch (reason) {
      error.value = serverText(String(reason instanceof Error ? reason.message : reason))
    }
  }
  return {
    project,
    profiles,
    profile,
    selected,
    scope,
    preset,
    draft,
    dirty,
    saving,
    error,
    success,
    reset,
    choose,
    inherit,
    change,
    modelAdvice,
    cardAdvice,
    card,
    inspecting,
    cardError,
    applyRecommendations,
    inspect,
    loadPreset,
    load,
    save,
    saveDefault,
  }
}

export type ModelOptionsState = ReturnType<typeof useModelOptions>
