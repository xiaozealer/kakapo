import { tr, serverText } from '../../api/shared'
import { pieces, type Token, type Selection, type Operation } from './script'
interface Form extends Operation {
  idx: number
  err?: string
  mode: string
  type: string
  desc: string
  semitones: number
  factor: number
  emoMode: string
  emoType: string
  emoLevel: number
  emoDesc: string
  saySt: number
  sayFactor: number
}
interface Options {
  num_steps: number
  guidance_scale: number
  speaker_scale: number
  use_xvector: boolean | 'auto'
  ode_method: string
  seed: number
}
interface Audio {
  url: string
  dur: number
  path: string
}
interface Instructions {
  passes: unknown[]
  target_text: string
  instruction: string
}
interface Edit {
  busy: boolean
  planning: boolean
  note: string
  sel: Selection | null
  form: Form | null
  clip?: string
  ops: Operation[]
  opts: Options
  mode: 'code' | 'ui'
  enhance: boolean
  code: string
  codeErr?: string
  codeInfo?: Instructions
  prev?: Instructions
  preview: { res: Audio; r: { options: Options } } | null
  base?: unknown
  showTakes?: boolean
  showHelp?: boolean
  showSet?: boolean
  showIns?: boolean
  plan?: { summary?: string; error?: string; cannot?: string; dropped?: string[] }
}
declare const ED: Edit,
  EDINFO: {
    available: boolean
    emotions: string[]
    pitch: number[]
    desc_max: number
    rate: [number, number]
    ode_methods: string[]
  }
declare const KCOL: Record<string, string>, EQUAL: [number, string][]
declare function EK(): Record<string, string>
declare function EMO_LABEL(): Record<string, string>
declare function EPLEN(): string[]
declare function TIPS(): Record<string, string>
declare function TAGHELP(): string
declare function edCur(): {
  T: { res: Audio; text: string; label: string }[]
  res: Audio
  k: number
  use: Audio
}
declare function edText(): string
declare function edTokens(s: string): Token[]
declare function edSlots(tokens: Token[]): Set<number>
declare function edDesc(o: Operation): string
declare function edMerges(): { ks: number[]; desc: string }[]
declare function edPreviewOk(): boolean
declare function edPreview(): Promise<void>
declare function edPlan(): void
declare function edSelectAll(): void
declare function edSelect(v: null): void
declare function edSet(k: string, v: string | number): void
declare function edForm(k: string): void
declare function edPick(i: number): void
declare function edRemove(i: number): void
declare function edMerge(ks: number[]): void
declare function edUse(i: number): void
declare function edMode(m: string): void
declare function edCodeInput(v: string): void
declare function edRate(v: number, render?: boolean): void
declare function edRateText(v: number): string
declare function edCommit(): void
declare function edClear(): void
declare function edOpt(key: string, v: number | string | boolean): void
declare function edDefaults(): Options
declare function edSaveOpts(): void
declare function playUrl(s: string): void
declare function renderEdit(): void
declare function edApply(preview: boolean, remake: boolean): void
declare function openSetup(kind: string): void
declare function secs(s: number): string

export const edit = {
  note: (v: string) => (ED.note = v),
  plan: () => edPlan(),
  all: () => edSelectAll(),
  cancel: () => edSelect(null),
  set: (key: string, value: string | number) => edSet(key, value),
  form: (kind: string) => edForm(kind),
  text: (key: 'text' | 'desc' | 'emoDesc', value: string) => {
    if (ED.form) ED.form[key] = value
  },
  pick: (index: number) => edPick(index),
  remove: (index: number) => edRemove(index),
  merge: (ks: number[]) => edMerge(ks),
  use: (index: number) => edUse(index),
  mode: (m: string) => edMode(m),
  code: (v: string) => edCodeInput(v),
  rate: (v: number, draw = false) => edRate(v, draw),
  rateText: (v: number) => edRateText(v),
  commit: () => edCommit(),
  clear: () => edClear(),
  opt: (key: keyof Options, v: number | string | boolean) => edOpt(key, v),
  reset() {
    ED.opts = edDefaults()
    edSaveOpts()
    renderEdit()
  },
  play: (url: string) => playUrl(url),
  discard() {
    ED.preview = null
    renderEdit()
  },
  remake: () => edApply(false, true),
  expand(key: 'showTakes' | 'showIns' | 'showHelp' | 'showSet', e: Event) {
    const detail = e.target as HTMLDetailsElement
    if (ED && detail.isConnected) ED[key] = detail.open
  },
  async clean(enabled: boolean) {
    const owner = ED
    ED.enhance = enabled
    await edPreview()
    if (ED === owner) renderEdit()
  },
  setup: () => openSetup('editing'),
}
export function recording() {
  if (!EDINFO.available && !ED.clip) return null
  const { T, res, k, use } = edCur(),
    text = edText(),
    tokens = edTokens(text),
    chars = Array.from(text)
  const names = { ...EK(), describe: tr('Describe') } as Record<string, string>
  const s = ED.sel,
    form = ED.form && { ...ED.form },
    plan = ED.plan
  const operations = ED.ops.map((o, i) => ({
    ...o,
    index: i,
    name: names[o.kind],
    desc: edDesc(o),
    color: KCOL[o.kind],
  }))
  const here = operations.filter(
    (o) =>
      s &&
      o.index !== form?.idx &&
      (s.p != null
        ? o.start === o.end && s.p === o.start
        : o.start !== o.end && o.start < s.b && o.end > s.a),
  )
  const selected = s
    ? s.p != null
      ? '…' +
        chars.slice(Math.max(0, s.p - 8), s.p).join('') +
        ' | ' +
        chars.slice(s.p, s.p + 8).join('') +
        '…'
      : chars.slice(s.a, s.b).join('')
    : ''
  const hint = plan
    ? [
        plan.error,
        plan.summary &&
          tr('Suggested: {summary}. Check the edits below, change any of them, then apply.', {
            summary: plan.summary,
          }),
        plan.cannot && tr('Not possible with these edits: {what}', { what: plan.cannot }),
        plan.dropped?.length
          ? tr('Left out: {list}', { list: plan.dropped.map(serverText).join('; ') })
          : '',
      ].filter(Boolean)
    : []
  const preview = edPreviewOk() ? ED.preview : null
  return {
    ...ED,
    form,
    opts: { ...ED.opts },
    info: EDINFO,
    names,
    operations,
    here,
    selected,
    hint,
    text,
    colors: KCOL,
    parts: pieces(text, tokens, ED.ops, s),
    slots: edSlots(tokens),
    pauses: EPLEN(),
    emotions: EMO_LABEL(),
    merges: edMerges(),
    activeTool: form?.kind === 'emotion' && form.mode === 'desc' ? 'describe' : form?.kind,
    tools:
      s?.p != null ? ['insert', 'pause'] : ['emotion', 'describe', 'pitch', 'rate', 'replace', 'delete'],
    take: k + 1,
    url: res.url,
    length: secs(res.dur),
    takes: T.map((t) => ({ ...t, duration: secs(t.res.dur || 0), current: t.res.path === use.path })),
    used: T.findIndex((t) => t.res.path === use.path),
    tips: TIPS(),
    help: TAGHELP(),
    preview: preview && {
      url: preview.res.url,
      length: secs(preview.res.dur),
      steps: preview.r.options.num_steps,
    },
    quality: EQUAL.map(([n, key]) => ({ n, name: tr(key) })),
    passes: ED.prev?.passes?.length || 1,
    qualityName: tr(EQUAL.find((q) => q[0] === ED.opts.num_steps)?.[1] || '{n} steps', {
      n: ED.opts.num_steps,
    }),
  }
}
export type Recording = NonNullable<ReturnType<typeof recording>>
