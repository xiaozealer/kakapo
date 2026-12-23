// These commands may open a picker or a confirmation. Their names are the
// only part offered to the model. Local IDs, file names and URLs stay here.
import { libraryProposals } from './libraryOperations'
import { guardCurrent, localGuard, type Command } from '../api/commands'
import { editor } from '../api/editor'
import type { Context } from '../features/assistant/protocol'

interface Voice {
  name: string
  sample?: string
  preset?: string
}
declare const INFO: { voices: Voice[]; bank: { current: string } } | null
declare const MODE: string, OWN_BOOK: string, OWNCH: { chapter: { n: number } } | null
declare const OWNS: { n: number }[] | null, LINES: { sample: unknown[] }
declare const LAST_BUILD: { state: string; unfinished?: string[] } | null
declare const REFS_VOICE: string | null, REFS_I: number | null
declare function ownBusy(): boolean
declare function ownUnfolded(): boolean
declare function setSidebar(open: boolean): void
declare function starterCan(): boolean
declare function watchBuild(): Promise<void>
declare function openRefs(voice: string, line: null): Promise<void>
declare function hearPreset(voice: string): Promise<void>

export function libraryCommands(ctx: Context, menu: Map<string, Command>) {
  if (ctx.direct || ctx.dirty || ctx.rangeStart !== undefined || !INFO) return
  libraryProposals(ctx, menu)
  const ui = (en: string, zh: string) => (ctx.lang === 'zh' ? zh : en)
  function add(id: string, title: string, run: () => void, guard?: string) {
    menu.set(id, { title, run, guard })
  }

  if (!ownBusy()) {
    const picker = document.getElementById('openprojfile')
    if (picker instanceof HTMLInputElement && picker.type === 'file' && !picker.disabled)
      add('open_project_archive', ui('Open project file…', '打开项目文件…'), () => picker.click())
    if (LINES.sample.length)
      add('open_sample_chapter', ui('Open sample chapter', '打开示例章节'), () =>
        document.getElementById('tab-sample')?.click(),
      )
    const chapter = OWNCH?.chapter.n
    if (chapter && OWNS?.some((ch) => ch.n === chapter)) {
      add('open_personal_chapter', ui('Open My Chapters', '打开我的章节'), () => {
        setSidebar(true)
        if (!ownUnfolded()) editor.foldOwn()
        else editor.own(chapter)
      })
      if (MODE === 'own' && ctx.book === OWN_BOOK && ctx.chapter === chapter && !ctx.line && !ctx.project) {
        add('rename_personal_chapter', ui('Edit chapter title', '编辑章节标题'), () => {
          const title = document.getElementById('ownname')
          if (title instanceof HTMLInputElement && !title.hidden) {
            title.focus()
            title.select()
          }
        })
      }
    } else if (!OWNS)
      add('open_personal_chapter', ui('Open personal chapter', '打开我的章节'), () =>
        document.getElementById('tab-own')?.click(),
      )
  }

  if (LAST_BUILD?.state === 'running' || LAST_BUILD?.unfinished?.length)
    add('manage_voice_extraction', ui('Show voice extraction controls', '查看音色提取控制项'), async () => {
      setSidebar(true)
      await watchBuild()
      document.getElementById('buildstatus')?.scrollIntoView({ block: 'center' })
    })
  if (!INFO.voices.length && starterCan())
    add('make_starter_voices', ui('Set up starter voices…', '设置入门音色…'), editor.starters)

  const voice = ctx.workspace === 'voices' && INFO.voices.find((v) => v.name === ctx.voice)
  if (!voice) return
  const bank = INFO.bank.current
  const guard = localGuard(voice, 'library.voice', bank, voice.name, voice.sample, voice.preset)
  const selected = () =>
    INFO?.bank.current === bank &&
    INFO.voices.includes(voice) &&
    guardCurrent(voice, 'library.voice', guard, bank, voice.name, voice.sample, voice.preset)
  add(
    'remove_selected_voice',
    ui('Review voice removal…', '确认移除所选音色…'),
    () => {
      if (selected()) editor.remove(voice.name)
    },
    guard,
  )
  const sample = voice.sample
  if (sample?.startsWith('/audio?path='))
    add(
      'play_voice_sample',
      ui('Play saved voice sample', '播放已保存的音色样本'),
      () => {
        if (selected() && voice.sample === sample) editor.sample(sample)
      },
      guard,
    )
  if (voice.preset)
    add(
      'hear_voice_preset',
      ui('Generate and hear preset sample', '生成并试听预设音色'),
      async () => {
        if (!selected()) return
        await openRefs(voice.name, null)
        if (
          selected() &&
          REFS_VOICE === voice.name &&
          REFS_I === null &&
          document.getElementById('refsheet')?.hasAttribute('open') &&
          document.getElementById('mpresethear')
        )
          await hearPreset(voice.name)
      },
      guard,
    )
}
