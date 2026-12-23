import type { Command } from '../api/commands'
import { request, type Context, type Reply } from '../features/assistant/protocol'
import { reports } from '../features/production/inbox'

interface Protection {
  locked?: boolean
  approved?: boolean
}
interface Chapter {
  book: Protection & { id: string }
  chapter: Protection & { n: number }
  exporting?: boolean
}
interface Line extends Protection {
  busy?: boolean
  directing?: boolean
  pending?: boolean
  res?: { path?: string }
}

declare const MODE: 'own' | 'sample' | 'book'
declare const BUSY: string | false
declare const BJOB: { state: string; book?: string; chapter?: number } | null
declare function abBook(): Chapter | null
declare function abUrl(chapter: Chapter, path: string): string
declare function abChapterShown(): boolean
declare function abClipSel(): boolean
declare const SEL: Record<typeof MODE, number>
declare function lines(): Line[]
declare function bookJobHere(): boolean
declare function allMade(): boolean
declare function bookRemaining(plan?: {
  chapters: number[]
  queueRevision: string
  check: () => Promise<boolean>
}): Promise<void>
declare function bookResplit(): Promise<void>
declare function bookSplit(): void
declare function bookDirect(): Promise<void>

declare function bookDelete(id: string, expected: string): Promise<void>
declare function ownDelete(n: number, expected: string): Promise<void>
declare function abPickForLine(
  kind: string,
  start: number,
  check: (added?: boolean) => Promise<Backing | undefined>,
): void

type Backing = {
  layerKind: 'music' | 'effects'
  line: number
  start: number
  track: string | null
  editorRevision: string
  projectRevision: string
}

const revision = (value: unknown): value is string =>
  typeof value === 'string' && /^[0-9a-f]{64}$/.test(value)

function backing(reply: Reply): Backing | undefined {
  const a = reply.commandArgs as Partial<Backing> | undefined
  if (
    reply.action === 'import_backing_audio' &&
    reply.command === 'pick_backing_audio' &&
    a &&
    (a.layerKind === 'music' || a.layerKind === 'effects') &&
    typeof a.line === 'number' &&
    Number.isSafeInteger(a.line) &&
    a.line >= 1 &&
    typeof a.start === 'number' &&
    Number.isFinite(a.start) &&
    a.start >= 0 &&
    (a.track === null || (typeof a.track === 'string' && a.track.length > 0)) &&
    revision(a.editorRevision) &&
    revision(a.projectRevision)
  )
    return a as Backing
}

function fileAndRemovalCommands(
  ctx: Context,
  menu: Map<string, Command>,
  ch: Chapter,
  rows: Line[],
  whole: boolean,
  guard: ReturnType<typeof protection>,
) {
  const ui = (en: string, zh: string) => (ctx.lang === 'zh' ? zh : en)
  if (
    ctx.enhance !== 'book' &&
    (ctx.line ? !guard.protectedLine(ctx.line - 1) : rows.some((_, i) => !guard.protectedLine(i)))
  ) {
    menu.set('pick_backing_audio', {
      title: ui('Import backing audio', '导入背景音频'),
      proposalOnly: true,
      run: () => {},
      forProposal: (reply) => {
        const args = backing(reply)
        if (
          !args ||
          args.line > rows.length ||
          guard.protectedLine(args.line - 1) ||
          (ctx.line && ctx.line !== args.line) ||
          (ctx.startLine && (args.line < ctx.startLine || args.line > (ctx.endLine ?? ctx.startLine)))
        )
          return
        const currentSelection = () => {
          if (
            ch !== abBook() ||
            !abChapterShown() ||
            abClipSel() ||
            (ctx.line && ctx.line !== SEL[MODE] + 1)
          )
            return false
          // A local review decision can change while the native picker is open.
          const current = lines()
          const live = protection(ch, current)
          return !!current[args.line - 1] && live.idle && !live.protectedLine(args.line - 1)
        }
        const check = async (added = false) => {
          if (!currentSelection()) return
          try {
            const fresh = backing(
              await request<Reply>(
                '/preview',
                {
                  context: ctx,
                  steps: [{ op: 'import_backing_audio', layer: args.layerKind, line: args.line }],
                },
                undefined,
                '/api/actions',
              ),
            )
            if (
              fresh &&
              currentSelection() &&
              fresh.editorRevision === args.editorRevision &&
              fresh.layerKind === args.layerKind &&
              fresh.line === args.line &&
              fresh.start === args.start &&
              (added || (fresh.track === args.track && fresh.projectRevision === args.projectRevision))
            )
              return fresh
          } catch {
            return
          }
        }
        return {
          title: ui('Choose local audio…', '选择本机音频…'),
          run: () => {
            if (currentSelection()) abPickForLine(args.layerKind, args.start, check)
          },
        }
      },
    })
  }
  if (guard.protectedChapter) return
  const own = MODE === 'own'
  if ((whole && (own || ctx.enhance !== 'chapter')) || (!own && ctx.enhance === 'book')) {
    menu.set('confirm_book_removal', {
      title: ui('Review deletion', '核对删除'),
      proposalOnly: true,
      run: () => {},
      forProposal: (reply) => {
        if (reply.action !== (own ? 'delete_personal_chapter' : 'delete_book')) return
        const stamp = (reply.commandArgs as { editorRevision?: unknown } | undefined)?.editorRevision
        if (!revision(stamp)) return
        return {
          title: own
            ? ui('Review chapter deletion…', '核对章节删除…')
            : ui('Review book deletion…', '核对书籍删除…'),
          run: () => {
            if (ch !== abBook() || !abChapterShown()) return
            const live = protection(ch, lines())
            if (!live.idle || live.protectedChapter) return
            if (own) void ownDelete(ch.chapter.n, stamp)
            else void bookDelete(ch.book.id, stamp)
          },
        }
      },
    })
  }
}

function protection(ch: Chapter | null, rows: Line[]) {
  const review = ch ? reports.value.get(abUrl(ch, '/review')) : undefined
  const blockedByReview = new Set(
    review?.entries.filter((e) => e.kept || e.row.locked || e.row.ignored).map((e) => e.row.index),
  )
  const protectedBook = !!(ch?.book.locked || ch?.book.approved)
  const chapterLocked = protectedBook || !!(ch?.chapter.locked || ch?.chapter.approved)
  const protectedLine = (i: number) =>
    chapterLocked || rows[i]?.approved || rows[i]?.locked || blockedByReview.has(i)
  const protectedChapter = chapterLocked || rows.some((_, i) => protectedLine(i))
  const blocked = rows.some((line) => line.busy || line.directing || line.pending)
  const idle = !BUSY && !blocked && !ch?.exporting && BJOB?.state !== 'running'
  return { review, protectedLine, protectedChapter, protectedBook, idle }
}

export function canChangeLine(index: number) {
  if (!abChapterShown() || abClipSel() || index !== SEL[MODE]) return false
  const rows = lines()
  const { protectedLine, idle } = protection(abBook(), rows)
  return !!rows[index] && idle && !protectedLine(index)
}

// Keep semantic IDs distinct even when one physical button changes meaning.
// Only public command names are sent to the planner. Titles, elements and
// references stay local and are rebound for the current page on invocation.
export function bookCommands(ctx: Context, menu: Map<string, Command>) {
  if (
    ctx.project ||
    ctx.direct ||
    ctx.dirty ||
    ctx.rangeStart !== undefined ||
    !['script', 'review'].includes(ctx.workspace) ||
    document.querySelector('dialog[open]') ||
    !abChapterShown() ||
    abClipSel()
  )
    return
  const ch = abBook()
  if (ch ? ch.book.id !== ctx.book || ch.chapter.n !== ctx.chapter : ctx.book || MODE !== 'sample') return
  const ui = (en: string, zh: string) => (ctx.lang === 'zh' ? zh : en)
  const rows = lines()
  const guard = protection(ch, rows)
  const { review, protectedLine, protectedChapter, idle } = guard
  const whole =
    !ctx.line && !ctx.startLine && !ctx.endLine && ctx.enhance !== 'scene' && ctx.enhance !== 'book'
  if (idle && ctx.workspace === 'script') {
    const picker = menu.get('import_book')
    if (picker) picker.forProposal = (reply) => (reply.action === 'import_manuscript' ? picker : undefined)
    if (ch && (!ctx.line || (ctx.line === SEL[MODE] + 1 && rows[ctx.line - 1])))
      fileAndRemovalCommands(ctx, menu, ch, rows, whole, guard)
  }
  function add(id: string, title: string, selector: string, focus = false) {
    const el = Array.from(document.querySelectorAll<HTMLElement>(selector)).find(
      (node) => node.getClientRects().length,
    )
    if (
      !el ||
      el.matches(':disabled,[aria-disabled=true]') ||
      el.closest('[hidden],[inert],dialog') ||
      getComputedStyle(el).visibility !== 'visible'
    )
      return
    menu.set(id, { title, run: () => (focus ? el.focus() : el.click()) })
  }
  const anchor = ctx.line ?? ctx.playheadLine
  if (ctx.workspace === 'script' && anchor && anchor === SEL[MODE] + 1 && rows[anchor - 1])
    add(
      'show_current_script_line',
      ui(`Show line ${anchor} in Script`, `在脚本中查看第 ${anchor} 行`),
      '#chapter-mixer .desk .selected-script',
    )
  if (ctx.line) {
    const i = ctx.line - 1
    if (i !== SEL[MODE] || !rows[i]) return
    if (idle && !ch?.book.locked && !ch?.chapter.locked && !rows[i].locked && !rows[i].approved) {
      const entry = review?.entries.find((e) => e.row.index === i && e.row.path === rows[i].res?.path)
      if (entry && !entry.kept && !entry.row.locked && !ch?.book.approved && !ch?.chapter.approved) {
        const selector = `[data-finding-index="${i}"]`
        if (entry.row.ignored)
          add(
            'reopen_line_finding',
            ui('Reopen this line’s finding', '重新查看本行的问题'),
            selector + '[data-reopen]',
          )
        else {
          add(
            'ignore_line_finding',
            ui('Ignore this line’s finding', '忽略本行的问题'),
            selector + '[data-ignore]:not([data-reopen])',
          )
          add(
            'preview_line_fix',
            ui('Preview this line’s fix', '试听本行修复'),
            selector + '[data-prepare]',
          )
        }
      }
    }
    if (protectedLine(i)) return
    if (rows[i].busy && !BUSY && !bookJobHere())
      add(
        'cancel_line_generation',
        ui('Stop generating the selected line', '停止生成选中的台词'),
        `#ln${i} [data-act="gen"].stop`,
      )
    if (idle) {
      add(
        'edit_line_delivery',
        ui('Edit delivery', '调整表演指导'),
        '#insp textarea, #insp select[onchange^="setMood("]',
        true,
      )
      add(
        'pick_line_reference',
        ui('Choose a reference clip', '选择参考录音'),
        `#ln${i} button[data-act="ref"]`,
      )
    }
    return
  }
  if (ctx.workspace === 'review') {
    add(
      'open_review_pace_targets',
      ui('Minimum narration pace', '最低旁白语速'),
      '.inbox .pace-box:not([open]) summary',
    )
    add('show_review_history', ui('Review history', '复听历史'), '.inbox .history-link', true)
    return
  }
  if (MODE === 'book' && BJOB?.state === 'running') {
    if (bookJobHere() && whole) {
      add(
        'pause_chapter_job',
        ui('Pause after current line', '在当前行完成后暂停'),
        '#bh-banner [data-book-pause]',
      )
      add(
        'stop_chapter_job',
        ui('Stop this chapter job', '停止当前章节任务'),
        '#bh-banner [data-book-stop]',
      )
    } else if (BJOB.book === ctx.book && BJOB.chapter) {
      add(
        'show_running_chapter',
        ui('Show the running chapter', '显示正在生成的章节'),
        '#bh-banner [data-book-job]',
      )
    }
    return
  }
  if (idle && !guard.protectedBook && MODE === 'book' && ch && (whole || ctx.enhance === 'book')) {
    menu.set('queue_book_chapters', {
      title: ui('Choose chapters to generate…', '选择要生成的章节…'),
      // An untouched chapter elsewhere in the book can still be proposed.
      // Keep the unrestricted chooser closed if this chapter is protected.
      proposalOnly: protectedChapter,
      run: () => {
        if (!protectedChapter) void bookRemaining()
      },
      forProposal: (reply) => {
        const { chapters, queueRevision } = reply
        if (
          reply.action !== 'chapter_queue_plan' ||
          ctx.workspace !== 'script' ||
          !Array.isArray(chapters) ||
          !chapters.length ||
          chapters.length > 100 ||
          !chapters.every((n, i) => Number.isSafeInteger(n) && n > (chapters[i - 1] ?? 0)) ||
          (protectedChapter && chapters.includes(ch.chapter.n)) ||
          !queueRevision ||
          !/^[0-9a-f]{64}$/.test(queueRevision)
        )
          return
        const allowed = () => {
          if (ch !== abBook() || !abChapterShown() || abClipSel()) return false
          const live = protection(ch, lines())
          return (
            live.idle && !live.protectedBook && !(live.protectedChapter && chapters.includes(ch.chapter.n))
          )
        }
        const check = async () => {
          if (!allowed()) return false
          try {
            const fresh = await request<typeof reply>(
              '/preview',
              {
                context: ctx,
                steps: [{ op: 'plan_chapter_queue', chapters }],
              },
              undefined,
              '/api/actions',
            )
            return (
              allowed() &&
              fresh.action === reply.action &&
              fresh.command === reply.command &&
              fresh.queueRevision === queueRevision &&
              JSON.stringify(fresh.chapters) === JSON.stringify(chapters)
            )
          } catch {
            return false
          }
        }
        return {
          title: ui('Review chapters to generate…', '核对待生成章节…'),
          run: () => {
            if (allowed()) void bookRemaining({ chapters: [...chapters], queueRevision, check })
          },
        }
      },
    })
  }
  if (!whole) return
  if (MODE === 'own') {
    add('edit_chapter_source', ui('Edit chapter text', '编辑章节文本'), '#src', true)
    add('edit_chapter_duration', ui('Set target duration', '设置目标时长'), '#abtargets', true)
  }
  if (!idle || protectedChapter) return
  if (MODE === 'book' && ch) {
    if (rows.length)
      menu.set('resplit_chapter', {
        title: ui('Split chapter again…', '重新拆分章节…'),
        run: () => void bookResplit(),
      })
    else
      menu.set('split_text_into_lines', {
        title: ui('Split chapter into lines', '拆分章节为台词'),
        run: bookSplit,
      })
  } else if (MODE === 'own') {
    if (!rows.length && document.querySelector<HTMLTextAreaElement>('#src')?.value?.trim()) {
      add('split_text_into_lines', ui('Split chapter into lines', '拆分章节为台词'), '#split')
      add(
        'split_and_generate_chapter',
        ui('Split and generate chapter', '拆分并生成章节'),
        '#genall:not(.stop)',
      )
    }
    add('fit_chapter_duration', ui('Fit narration to target', '调整旁白以匹配目标时长'), '#abtargetfit')
    add(
      'preview_template_layers',
      ui('Preview template layer plan', '预览模板音层计划'),
      '#abtodo [data-todoall], #abtodo [data-todo]',
    )
  }
  if (rows.length) {
    if (allMade()) {
      const title =
        MODE === 'book'
          ? ui('Regenerate and export chapter…', '重新生成并导出章节…')
          : ui('Regenerate all lines…', '重新生成全部台词…')
      add('regenerate_all_lines', title, '#genall:not(.stop)')
    } else {
      const title =
        MODE !== 'book'
          ? ui('Generate missing lines', '生成缺少的台词')
          : rows.some((row) => row.res)
            ? ui('Generate missing lines and export chapter', '生成缺少的台词并导出章节')
            : ui('Direct, generate and export chapter', '指导、生成并导出章节')
      add('generate_missing_lines', title, '#genall:not(.stop)')
    }
    if (MODE === 'book')
      menu.set('direct_all_lines', {
        title: ui('Direct chapter', '为本章设置表演指导'),
        run: () => void bookDirect(),
      })
    else add('direct_all_lines', ui('Direct chapter', '为本章设置表演指导'), '#direct:not(.stop)')
  }
}
