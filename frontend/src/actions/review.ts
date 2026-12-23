import { localGuard, type Command } from '../api/commands'
import type { Context } from '../features/assistant/protocol'
import { reviewOutput } from '../features/assistant/scope'
import {
  activeReview,
  changeGoal,
  editReport,
  forget,
  reports,
  sessionVersion,
} from '../features/production/inbox'
import { measured, rateLabel } from '../features/production/pace'
import { previewable } from '../features/production/findings'
import { maxPreviews, preview, valid } from '../features/production/repairs'
import { production } from '../features/production/workspace'

declare const MODE: string, SEL: Record<string, number>
declare function abBook(): { book: { id: string }; chapter: { n: number } } | null
declare function abClipSel(): boolean
declare function lines(): { id?: string; key?: string; res?: { path?: string }; busy?: boolean }[]
declare function listenDecision(
  index: number,
  choice: 'review' | 'compare',
  pronunciation: undefined,
  fromReviewAction: boolean,
): Promise<void>

// Compare only rows from the exact report the user saw. The same local review
// sheet still enforces per-line listening, manual choices and server revisions.
export function reviewCommands(ctx: Context, menu: Map<string, Command>) {
  const ui = (en: string, zh: string) => (ctx.lang === 'zh' ? zh : en)
  if (ctx.book && ctx.line && !ctx.project && ctx.workspace === 'script' && !abClipSel()) {
    const index = ctx.line - 1
    const ch = abBook()
    const line = lines()[index]
    if (
      ch &&
      ch.book.id === ctx.book &&
      ch.chapter.n === ctx.chapter &&
      index === SEL[MODE] &&
      line?.res?.path &&
      !line.busy
    ) {
      const guard = localGuard(line, 'script.take', line.id, line.key, line.res.path)
      const take = (title: string, choice: 'review' | 'compare') => ({
        guard,
        title: title + ui(' · Line ', ' · 第 ') + (index + 1) + ui('', ' 句'),
        run: () => listenDecision(index, choice, undefined, true),
      })
      if (MODE === 'book')
        menu.set('compare_performances', take(ui('Compare takes', '对比录音'), 'compare'))
      menu.set('estimate_performance', take(ui('Review delivery and emotion', '检查表演与情绪'), 'review'))
    }
  }
  const open = menu.get('show_review')
  if (ctx.project && open && ctx.workspace === 'timeline' && !ctx.book) {
    const panel = (output: boolean) => ({
      title: output ? ui('Check an output', '检查输出') : ui('Recording fixes', '录音修复'),
      run() {
        open!.run()
        reviewOutput.value = output
      },
    })
    menu.set('review_output', panel(true))
    menu.set('review_issues', panel(false))
  }
  if (
    !ctx.book ||
    !ctx.chapter ||
    !ctx.reviewSession ||
    ctx.project ||
    ctx.line ||
    ctx.startLine ||
    ctx.enhance === 'book' ||
    ctx.enhance === 'scene' ||
    ctx.reviewSession !== sessionVersion(ctx.book, ctx.chapter)
  )
    return
  const url = activeReview.value
  const source = production.source()
  const report = reports.value.get(url)
  if (!source || source.url !== url || !report || source.references !== report.references) return

  function bind(id: string, command: (args: Record<string, unknown>) => Command | undefined) {
    menu.set(id, {
      title: id,
      proposalOnly: true,
      run() {},
      forProposal(reply) {
        if (reply.action !== id || reply.command !== id) return
        const args = reply.commandArgs
        if (!args || typeof args !== 'object' || Array.isArray(args)) return
        return command(args as Record<string, unknown>)
      },
    })
  }
  function blocked(reason: string): Command {
    return { title: '', disabledReason: reason, run() {} }
  }
  function change(title: string, edited: string, apply: () => void) {
    return {
      title,
      run() {
        const undo = editReport(url, apply)
        if (!undo)
          throw new Error(
            ui('This report changed. Check the chapter again.', '报告已更改，请重新检查章节。'),
          )
        return { title: edited, undo }
      },
    }
  }
  bind('forget_review', (args) => {
    if (Object.keys(args).length) return
    return change(ui('Remove report', '移除报告'), ui('Report removed.', '报告已移除。'), () => forget(url))
  })
  bind('set_review_pace', ({ unit, minimum, clear }) => {
    if ((unit !== 'words' && unit !== 'han') || typeof clear !== 'boolean') return
    if (!measured(report.entries).some((p) => p.unit === unit))
      return blocked(
        ui(
          'This report has no verified narration in that unit. Check the spoken lines first.',
          '此报告中没有使用该单位的已核实旁白，请先检查录音。',
        ),
      )
    if (
      clear
        ? minimum !== undefined
        : typeof minimum !== 'number' || !Number.isInteger(minimum) || minimum < 1 || minimum > 1000
    )
      return
    const value = typeof minimum === 'number' ? minimum : undefined
    if (report.targets[unit] === value)
      return blocked(ui('This report already uses that setting.', '本报告已使用该设置。'))
    const label = rateLabel(unit, ui)
    const target = value ? value + ' ' + label : ui('Off', '关闭') + ' · ' + label
    return change(
      ui('Set minimum', '设置下限') + ' · ' + target,
      ui('Pace check updated.', '语速检查已更新。'),
      () => changeGoal(url, unit, value),
    )
  })
  bind('preview_repairs', ({ lines }) => {
    if (
      !Array.isArray(lines) ||
      !lines.length ||
      lines.length > maxPreviews ||
      !lines.every((i) => Number.isInteger(i) && i > 0) ||
      new Set(lines).size !== lines.length
    )
      return
    const rows = lines.flatMap((i) => {
      const item = report.entries.find((e) => e.row.index === i - 1)
      return item && !item.kept && previewable(item.row) ? [item.row] : []
    })
    if (rows.length !== lines.length)
      return blocked(
        ui(
          'Select only flagged lines with available repairs. Kept, ignored and locked lines stay unchanged.',
          '请选择可修复的标记行。已保留、忽略或锁定的行不会更改。',
        ),
      )
    if (!valid(source, rows)) return
    return {
      title: ui('Preview repairs', '试听修复方案') + ' · ' + lines.join(', '),
      run: () => preview(rows),
    }
  })
}
