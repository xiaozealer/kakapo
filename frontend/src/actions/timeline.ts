import { recordingCommands } from './recording'
import { exportCommands } from './exports'
import { guardCurrent, localGuard, type Command } from '../api/commands'
import type { Context } from '../features/assistant/protocol'

interface Clip {
  id: string
  kind: string
  locked?: boolean
  status: string
  payload?: { text?: string }
  takes?: string[]
  trim?: { end_s?: number | null; fade_out_s?: number }
}
interface Step {
  op: 'speak/1'
  clip: string
  args: Record<string, never>
  what: string
}
declare const PJ: {
  p?: object
  id?: string
  sel?: string
  busy?: string
  drag?: boolean
  aud?: string
  t: number
}
declare function pjShown(): boolean
declare function pjLoad(): Promise<void>
declare function pjUnsavedText(): unknown
declare function pjJobHere(): object | null
declare function pjShowJob(): void
declare function pjClip(cid: string): Clip | undefined
declare function pjClipBusy(cid: string): boolean
declare function pjTrackOf(clip: Clip): { locked?: boolean; hidden?: boolean } | undefined
declare function pjStart(clip: Clip): number
declare function pjTrim(clip: Clip): number
declare function pjDur(clip: Clip): number
declare function pjTake(clip: Clip): string | null
declare function pjHeard(clip: Clip): { take?: string; segments?: { start: number }[] } | undefined
declare function pjAudition(key: string): void
declare function pjSeg(cid: string, start: number): void
declare function pjEditWords(cid: string): Promise<void>
declare function pjTranscriptCuts(cid: string): void
declare function showPlan(steps: Step[], run: (steps: Step[]) => Promise<void>): void
declare function pjRunPlan(steps: Step[]): Promise<void>

declare function pjTotal(): number
function currentTimeline(ctx: Context) {
  return (
    ctx.workspace === 'timeline' &&
    !!ctx.project &&
    !ctx.dirty &&
    !ctx.direct &&
    ctx.rangeStart === undefined &&
    pjShown() &&
    ctx.project === PJ.id &&
    !PJ.busy &&
    !PJ.drag &&
    !pjUnsavedText()
  )
}

// Navigation uses the trim-aware clock of the displayed editor, even on locked tracks.
export function seekPosition(ctx: Context, key: string, value: unknown) {
  if (!currentTimeline(ctx) || (ctx.clip && PJ.sel !== ctx.clip)) return
  let time: number
  if (key === 'seconds' && typeof value === 'number') time = value
  else if (key === 'edge' && ctx.clip && (value === 'start' || value === 'end')) {
    const clip = pjClip(ctx.clip)
    const track = clip && pjTrackOf(clip)
    if (!clip || !track || track.hidden) return
    time = pjStart(clip) + (value === 'end' ? pjDur(clip) : 0)
  } else return
  if (Number.isFinite(time) && time >= 0 && time <= pjTotal()) return time
}

declare function pjDelete(id: string, expected: string): Promise<void>
declare function pjSaveFile(takes: 'all' | 'chosen', expected: string): void
declare function pjImport(
  files: File[],
  track: string | undefined,
  start: number | undefined,
  expected: string,
): Promise<void>
declare function pjTracks(): { id: string; layout: string; hidden?: boolean; locked?: boolean }[]
declare function pjStopJob(): Promise<void>
declare function toast(message: string): void
declare function ask(title: string, detail: string, action: string, destructive: boolean): Promise<boolean>
declare const PJ_ACCEPT: string
function fileActions(ctx: Context, menu: Map<string, Command>) {
  const ui = (en: string, zh: string) => (ctx.lang === 'zh' ? zh : en)
  const picker = menu.get('open_project_archive')
  if (!picker && !ctx.project) return
  menu.set('project_handoff', {
    proposalOnly: true,
    title: ui('Project actions', '项目操作'),
    run: () => {},
    forProposal(reply) {
      const args = reply.commandArgs
      if (!args || typeof args !== 'object' || Array.isArray(args)) return
      if (reply.action === 'open_project_file' && !Object.keys(args).length) return picker
      if (!ctx.project || !currentTimeline(ctx) || !PJ.p || pjJobHere()) return
      const { revision, takes, track, start, menu: which } = args as Record<string, unknown>
      if (
        (reply.action === 'list_add_clip_actions' && which === 'add') ||
        (reply.action === 'list_project_actions' && which === 'project')
      ) {
        const el = document.getElementById(which === 'add' ? 'pjaddbtn' : 'pjmore')
        if (el instanceof HTMLButtonElement && !el.disabled && el.getClientRects().length)
          return {
            title: which === 'add' ? ui('Add clip…', '添加片段…') : ui('Project menu', '项目菜单'),
            run: () => el.click(),
          }
        return
      }
      if (typeof revision !== 'string' || !/^[a-f0-9]{64}$/.test(revision)) return
      if (reply.action === 'delete_project')
        return {
          title: ui('Review permanent deletion…', '核对永久删除…'),
          run: () => pjDelete(ctx.project!, revision),
        }
      if (reply.action === 'save_project_archive' && (takes === 'all' || takes === 'chosen'))
        return {
          title:
            takes === 'all'
              ? ui('Save all takes', '保存全部录音版本')
              : ui('Save chosen takes', '保存所选录音版本'),
          run: () => pjSaveFile(takes, revision),
        }
      if (
        reply.action !== 'import_media' ||
        (track !== undefined &&
          (typeof track !== 'string' ||
            !pjTracks().some(
              (t) => t.id === track && !t.hidden && !t.locked && t.layout === 'anchored',
            ))) ||
        (start !== undefined &&
          (typeof start !== 'number' || !Number.isFinite(start) || start < 0 || start > 86400))
      )
        return
      return {
        title: ui('Choose one file…', '选择一个文件…'),
        run() {
          const owner = PJ.p
          const input = document.createElement('input')
          input.type = 'file'
          input.accept = PJ_ACCEPT
          input.onchange = () => {
            const file = input.files?.[0]
            if (!file) return
            if (owner !== PJ.p || !currentTimeline(ctx) || pjJobHere())
              return toast(
                ui('The project changed. Choose the file again.', '项目已更改，请重新选择文件。'),
              )
            void pjImport([file], track, start, revision)
          }
          input.click()
        },
      }
    },
  })
}

// Rebuilt on invocation. Only semantic keys and ordinal take numbers leave this view.
// The transcript, script, media keys and job ID stay in the editor.
export function timelineCommands(ctx: Context, menu: Map<string, Command>) {
  const current = () => currentTimeline(ctx)
  if (ctx.direct || ctx.dirty || ctx.rangeStart !== undefined) return
  if (ctx.workspace === 'exports') return exportCommands(ctx, menu)
  if (ctx.workspace === 'script') return recordingCommands(ctx, menu)
  if ((current() && PJ.p) || ctx.workspace === 'studio') fileActions(ctx, menu)
  if (!current()) return
  const ui = (en: string, zh: string) => (ctx.lang === 'zh' ? zh : en)
  menu.set('reload_timeline', { title: ui('Reload timeline', '重新加载时间线'), run: pjLoad })
  const job = pjJobHere()
  const guard = localGuard(PJ, 'timeline.job', job)
  if (job) {
    menu.set('open_project_job', {
      title: ui('Show running task', '查看进行中的任务'),
      guard,
      run: pjShowJob,
    })
    menu.set('cancel_project_job', {
      title: ui('Stop running project task', '停止正在运行的项目任务'),
      guard,
      async run() {
        if (
          !(await ask(
            ui('Stop this task?', '停止此任务？'),
            ui('Finished steps will remain on the timeline.', '已完成的步骤将保留在时间线上。'),
            ui('Stop', '停止'),
            true,
          ))
        )
          return
        if (!current() || pjJobHere() !== job || !guardCurrent(PJ, 'timeline.job', guard, job))
          return toast(ui('The running task changed.', '运行中的任务已更改。'))
        await pjStopJob()
      },
    })
  }

  const cid = ctx.clip
  const selection = localGuard(PJ, 'timeline.selection', ctx.project, cid, PJ.sel)
  if (!cid || PJ.sel !== cid) return
  const clip = pjClip(cid)
  if (!clip) return
  const track = pjTrackOf(clip)
  if (!track || track.hidden) return
  const key = pjTake(clip)
  const takeGuard = localGuard(clip, 'timeline.current', selection, key)
  if (key) {
    menu.set('audition_project_take', {
      title: ui('Listen to current take alone', '单独试听当前录音'),
      guard: takeGuard,
      run: () => pjAudition(key),
    })
  }
  if (track.locked || clip.locked || pjClipBusy(cid)) return
  const script = clip.payload?.text
  if (clip.kind === 'speech' && script?.trim() && !pjJobHere()) {
    const planGuard = localGuard(clip, 'timeline.speech', takeGuard, script)
    menu.set('open_regenerate_speech_plan', {
      title: ui('Review speech generation plan', '查看语音生成计划'),
      guard: planGuard,
      run: () => {
        const what = ui('Generate a new take', '生成新的录音') + ' · ' + script
        showPlan([{ op: 'speak/1', clip: cid, args: {}, what }], async (steps) => {
          // The plan dialog may remain open through a reload or a delayed autosave.
          if (
            !current() ||
            PJ.sel !== cid ||
            pjClip(cid) !== clip ||
            clip.payload?.text !== script ||
            pjTake(clip) !== key ||
            !guardCurrent(PJ, 'timeline.selection', selection, ctx.project, cid, PJ.sel) ||
            !guardCurrent(clip, 'timeline.current', takeGuard, selection, key) ||
            !guardCurrent(clip, 'timeline.speech', planGuard, takeGuard, script) ||
            clip.locked ||
            pjTrackOf(clip) !== track ||
            track.locked ||
            track.hidden ||
            pjJobHere() ||
            pjClipBusy(cid)
          )
            throw new Error(ui('The clip changed. Reopen the plan.', '片段已更改，请重新打开计划。'))
          await pjRunPlan(steps)
        })
      },
    })
  }
  const transcript = pjHeard(clip)
  if (key && transcript?.segments?.length) {
    menu.set('open_project_word_editor', {
      title: ui('Edit word by word…', '逐字编辑…'),
      guard: takeGuard,
      run: () => pjEditWords(cid),
    })
    const trim = pjTrim(clip)
    if (
      clip.kind === 'audio' &&
      clip.status === 'ok' &&
      transcript.take === key &&
      !trim &&
      clip.trim?.end_s == null &&
      !clip.trim?.fade_out_s
    )
      menu.set('open_transcript_cuts', {
        title: ui('Edit transcript…', '编辑转写…'),
        guard: takeGuard,
        run: () => pjTranscriptCuts(cid),
      })
    const cursor = PJ.t - pjStart(clip) + trim
    const end = trim + pjDur(clip)
    let next: number | undefined, previous: number | undefined
    for (const { start } of transcript.segments) {
      if (start < trim || start >= end) continue
      if (start < cursor - 0.001) previous = start
      if (start > cursor + 0.001) {
        next = start
        break
      }
    }
    if (next !== undefined)
      menu.set('next_transcript_segment', {
        title: ui('Next transcript segment', '下一段转写'),
        guard: localGuard(clip, 'timeline.next', takeGuard, next),
        run: () => pjSeg(cid, next),
      })
    if (previous !== undefined)
      menu.set('previous_transcript_segment', {
        title: ui('Previous transcript segment', '上一段转写'),
        guard: localGuard(clip, 'timeline.previous', takeGuard, previous),
        run: () => pjSeg(cid, previous),
      })
  }

  // Reserve room for other controls even if the clip has hundreds of takes.
  const takes = clip.takes || []
  if (takes.length < 2 || !key) return
  const audition = (i: number, slot = String(i)) => {
    const take = takes[i]
    return {
      title: ui(`Listen to take ${i + 1} alone`, `单独试听第 ${i + 1} 版录音`),
      guard: localGuard(clip, 'timeline.take.' + slot, takeGuard, i, take),
      run: () => pjAudition(take),
    }
  }
  if (takes.length > 12 || menu.size + takes.length > 48) {
    const i = takes.indexOf(PJ.aud && takes.includes(PJ.aud) ? PJ.aud : key)
    if (i > 0) menu.set('audition_previous_project_take', audition(i - 1, 'previous'))
    if (i + 1 < takes.length) menu.set('audition_next_project_take', audition(i + 1, 'next'))
    return
  }
  for (let i = 0; i < takes.length; i++) menu.set('audition_project_take_' + (i + 1), audition(i))
}
