// Only these typed, signed-off editor proposals may reach the existing
// pickers. Neither a control name nor a model message can invoke them.
import type { Command, ControlUndo } from '../api/commands'
import { AssistantError, request, type Context, type Reply } from '../features/assistant/protocol'
import { dirty } from '../features/assistant/scope'
import type { Plugin } from '../features/models/catalog'

declare const INFO: {
  bank: { current: string; default: string }
  voices: { name: string }[]
  speech: string
}
declare const REC: unknown, TAKES: unknown[], SPLIT: unknown
declare const PLUG: {
  data?: { findable?: string[] }
  err?: string
  jobs: Record<string, { job: string; state: string }>
}
declare const SETUP: { queue: string[]; resume?: unknown }, HUB: { busy: boolean }
declare const PLUGADD: { token?: string }
declare function ask(title: string, detail: string, yes: string, destructive?: boolean): Promise<boolean>
declare function castPool(): string[] | null
declare function castable(): { name: string }[]
declare function setPool(voices: string[] | null): void
declare function starterVoices(check: Check): Promise<boolean>
declare function removeVoice(name: string, sure: false, check: Check): Promise<void>
declare function deleteBank(name: string): Promise<void>
declare function openAdd(how: string, speaker: null, voice: string | null): void
declare function cancelBuild(): Promise<void>
declare function continueBuild(name: string): void
declare function discardBuild(name: string, check: Check): Promise<void>
declare function plugGet(id: string): Plugin | undefined
declare function plugBusy(): boolean
declare function plugAddOpen(): void
declare function openSetup(task?: string): Promise<void>
declare function plugGo(id: string): Promise<void>
declare function plugStop(id: string): Promise<void>
declare function plugRemove(id: string, check: Check): Promise<void>
declare function findModel(task: string, resume: null, draft: string): Promise<void>
declare function loadPlugins(): Promise<void>
declare function GROUPS(): Record<string, string>
type Check = () => Promise<void>
type Args = Record<string, unknown>
type Label = (en: string, zh: string) => string
const object = (x: unknown): x is Args => !!x && typeof x === 'object' && !Array.isArray(x)
const name = (x: unknown): x is string =>
  typeof x === 'string' && x.length > 0 && x.length <= 200 && !/[\\/\r\n\0]/.test(x)
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b)
function stale(ui: Label): never {
  throw new AssistantError(
    409,
    ui('The selection or setup changed. Ask for a fresh preview.', '选区或配置已变化，请重新预览。'),
  )
}

function poolChange(ctx: Context, reply: Reply, args: Args, ui: Label): Command | undefined {
  const { bank, before, after, available } = args
  const valid = (pool: unknown): pool is string[] | null =>
    pool === null || (Array.isArray(pool) && pool.every(name) && new Set(pool).size === pool.length)
  if (
    reply.action !== 'casting_pool' ||
    ctx.workspace !== 'script' ||
    !ctx.chapter ||
    ctx.line ||
    !valid(before) ||
    !valid(after) ||
    !Array.isArray(available) ||
    !valid(available) ||
    !same(ctx.castPool ?? null, before) ||
    [...(before ?? []), ...(after ?? [])].some((v) => !available.includes(v))
  )
    return
  function current(value: string[] | null) {
    return (
      INFO.bank.current === bank &&
      same(castPool(), value) &&
      same(
        castable()
          .map((v) => v.name)
          .sort(),
        [...(available as string[])].sort(),
      )
    )
  }
  if (!current(before)) return
  return {
    title: ui('Apply casting pool', '应用选角范围'),
    run(): ControlUndo {
      if (!current(before)) stale(ui)
      setPool(after)
      if (!current(after)) stale(ui)
      return {
        title: ui('Casting pool updated.', '选角范围已更新。'),
        undo: () => {
          if (!current(after)) return false
          setPool(before)
          return current(before)
        },
      }
    },
  }
}

function voiceCommand(
  ctx: Context,
  reply: Reply,
  step: Args,
  bank: string,
  check: Check,
  ui: Label,
): Command | undefined {
  const { op, mode, name: target } = step
  const after = async (proceed: () => unknown) => {
    await check()
    await proceed()
  }
  const confirm = (yes: string, remove = false) =>
    ask(reply.title + ' · ' + bank, reply.detail, yes, remove)
  if (op === 'capture_voice') {
    const { source, append } = step
    if (
      (source !== 'files' && source !== 'record') ||
      typeof append !== 'boolean' ||
      (target !== undefined && !name(target)) ||
      (append && !name(target))
    )
      return
    const existing = INFO.voices.some((v) => v.name === target)
    if (existing !== append || (append && ctx.voice && ctx.voice !== target)) return
    return {
      title:
        source === 'record' ? ui('Prepare recorder…', '准备录音…') : ui('Choose recordings…', '选择录音…'),
      run: () =>
        after(() => {
          const input = document.querySelector<HTMLInputElement>('#addname')
          if (
            !input ||
            REC ||
            TAKES.length ||
            SPLIT ||
            input.value ||
            document.querySelector<HTMLInputElement>('#addfiles')?.files?.length
          )
            throw new AssistantError(
              409,
              ui('Finish the existing voice draft first.', '请先处理现有的音色草稿。'),
            )
          if (typeof target === 'string' && !append) input.value = target
          openAdd(source, null, append ? String(target) : null)
        }),
    }
  }
  if (op === 'bank_archive' && (mode === 'save' || mode === 'import')) {
    const save = mode === 'save'
    const title = save
      ? ui('Save a bank copy…', '保存音色库副本…')
      : ui('Choose bank file…', '选择音色库文件…')
    return {
      title,
      run: () =>
        after(async () => {
          const control = document.getElementById(save ? 'bank-save' : 'bank-file')
          if (!control || control.matches(':disabled')) stale(ui)
          if (await confirm(title)) {
            if (save) await check()
            if (INFO.bank.current !== bank || dirty()) stale(ui)
            control.click()
          }
        }),
    }
  }
  if (op === 'build_voice_bank' && name(target))
    return {
      title: ui('Choose source recordings…', '选择源录音…'),
      run: () =>
        after(() => {
          const form = document.querySelector<HTMLFormElement>('#buildform')
          const input = document.querySelector<HTMLInputElement>('#buildname')
          if (
            !form ||
            !input ||
            input.value ||
            form.querySelector<HTMLInputElement>('#buildfiles')?.files?.length ||
            form.querySelector<HTMLInputElement>('input[name=folder]')?.value ||
            form.querySelector<HTMLInputElement>('[name=note]')?.value
          )
            throw new AssistantError(
              409,
              ui('Finish the existing bank draft first.', '请先处理现有音色库草稿。'),
            )
          document.getElementById('bank-build')?.click()
          if (!document.getElementById('buildsheet')?.hasAttribute('open')) stale(ui)
          input.value = target
          form.querySelector<HTMLInputElement>('#buildfiles')?.focus()
        }),
    }
  if (
    op === 'remove_voice' &&
    name(step.voice) &&
    step.voice === ctx.voice &&
    INFO.voices.some((v) => v.name === step.voice)
  ) {
    const voice = step.voice
    return {
      title: ui('Review voice removal…', '确认移除音色…'),
      run: () => after(() => removeVoice(voice, false, check)),
    }
  }
  if (op === 'delete_bank' && target === bank && bank !== INFO.bank.default)
    return {
      title: ui('Review deletion…', '确认删除…'),
      run: () =>
        after(async () => {
          if (await confirm(ui('Delete bank', '删除音色库'), true)) await after(() => deleteBank(bank))
        }),
    }
  if (op === 'starter_voices' && !INFO.voices.length)
    return {
      title: ui('Review starter voices…', '查看入门音色…'),
      run: () => after(() => starterVoices(check)),
    }
  if (op === 'voice_extraction' && name(target)) {
    if (mode === 'discard')
      return {
        title: ui('Review discard…', '确认丢弃…'),
        run: () => after(() => discardBuild(target, check)),
      }
    if (mode === 'stop' || mode === 'resume') {
      const stop = mode === 'stop'
      const title = stop ? ui('Stop extraction', '停止提取') : ui('Resume extraction', '继续提取')
      return {
        title,
        run: () =>
          after(async () => {
            if (await confirm(title)) await after(() => (stop ? cancelBuild() : continueBuild(target)))
          }),
      }
    }
  }
}

function modelCommand(reply: Reply, step: Args, check: Check, ui: Label): Command | undefined {
  const { op, mode, task, model } = step
  if (op === 'add_plugin' && (step.source === 'zip' || step.source === 'folder')) {
    const zip = step.source === 'zip'
    return {
      title: zip
        ? ui('Choose plugin ZIP…', '选择插件 ZIP…')
        : ui('Choose plugin folder…', '选择插件文件夹…'),
      async run() {
        await check()
        if (PLUGADD.token) stale(ui)
        plugAddOpen()
        const input = document.querySelector<HTMLInputElement>(zip ? '#pazip' : '#padir')
        if (!input || input.disabled || !document.getElementById('plugaddsheet')?.hasAttribute('open'))
          stale(ui)
        input.focus()
        input.click()
      },
    }
  }
  if (op === 'model_setup' && name(model) && (mode === 'setup' || mode === 'stop' || mode === 'remove')) {
    const title =
      mode === 'stop'
        ? ui('Review stopping setup…', '确认停止安装…')
        : mode === 'remove'
          ? ui('Review removal…', '确认移除…')
          : ui('Review setup…', '确认安装…')
    return {
      title,
      async run() {
        await check()
        // Stopping setup also cancels the editor's pending queue and its
        // continuation. A single-model approval cannot discard those.
        if (SETUP.queue.length || SETUP.resume) stale(ui)
        await openSetup()
        const job = PLUG.jobs[model]?.job
        const verify = async () => {
          await check()
          const plugin = plugGet(model)
          if (
            !plugin ||
            PLUG.err ||
            SETUP.queue.length ||
            SETUP.resume ||
            !document.getElementById('setupsheet')?.hasAttribute('open')
          )
            stale(ui)
          const row = modelStatus(plugin, PLUG.jobs[model], INFO.speech)
          if (
            mode === 'remove'
              ? !row.removable
              : mode === 'stop'
                ? row.action !== 'stop' || !job || job !== PLUG.jobs[model]?.job
                : row.action !== 'setup' || plugBusy()
          )
            stale(ui)
        }
        await verify()
        if (mode === 'remove') return plugRemove(model, verify)
        const yes = mode === 'stop' ? ui('Stop setup', '停止安装') : ui('Set up model', '安装模型')
        if (await ask(reply.title, reply.detail, yes, mode === 'stop')) {
          await verify()
          if (mode === 'stop') await plugStop(model)
          else await plugGo(model)
        }
      },
    }
  }
  if (typeof task !== 'string' || !Object.hasOwn(GROUPS(), task)) return
  if (op === 'model_settings')
    return {
      title: ui('View matching models…', '查看对应模型…'),
      async run() {
        await check()
        await openSetup(task)
      },
    }
  if (op === 'online_model_search' && (step.query === undefined || typeof step.query === 'string'))
    return {
      title: ui('Review online search…', '核对在线搜索…'),
      async run() {
        await check()
        if (HUB.busy || SETUP.queue.length || SETUP.resume) stale(ui)
        await loadPlugins()
        if (PLUG.err || !PLUG.data?.findable?.includes(task)) stale(ui)
        await findModel(task, null, String(step.query ?? ''))
      },
    }
}

export function libraryProposals(ctx: Context, menu: Map<string, Command>) {
  const ui: Label = (en, zh) => (ctx.lang === 'zh' ? zh : en)
  function bind(id: string) {
    menu.set(id, {
      proposalOnly: true,
      title: '',
      run: () => {},
      forProposal(reply) {
        const args = reply.commandArgs
        if (
          reply.command !== id ||
          !object(args) ||
          ctx.direct ||
          ctx.dirty ||
          ctx.rangeStart !== undefined
        )
          return
        if (id === 'apply_casting_pool') return poolChange(ctx, reply, args, ui)
        const { step, revision, bank } = args
        if (
          !object(step) ||
          !step.op ||
          step.op !== reply.action ||
          typeof revision !== 'string' ||
          !/^[a-f0-9]{64}$/.test(revision)
        )
          return
        const voice = id === 'review_voice_operation'
        if (voice && (!name(bank) || INFO.bank.current !== bank)) return
        const check = async () => {
          const fresh = await request<Reply>(
            '/preview',
            { context: ctx, steps: [step] },
            undefined,
            '/api/actions',
          )
          if (
            fresh.command !== id ||
            fresh.action !== reply.action ||
            !same(fresh.commandArgs, args) ||
            dirty() ||
            (voice && INFO.bank.current !== bank)
          )
            stale(ui)
        }
        return voice
          ? voiceCommand(ctx, reply, step, String(bank), check, ui)
          : modelCommand(reply, step, check, ui)
      },
    })
  }
  bind('apply_casting_pool')
  bind('review_voice_operation')
  bind('review_model_operation')
}
