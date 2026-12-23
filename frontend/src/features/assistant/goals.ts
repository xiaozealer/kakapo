// The conversation's goal and its chapter subagents' drafts (docs/ASSISTANT_MODELS.md, Goals and Subagents):
// labels shared by the panel's goal row and chapter draft list.

type Lang = 'en' | 'zh'

export type GoalStatus = 'active' | 'paused' | 'done' | 'stopped'

export interface Goal {
  objective: string
  status: GoalStatus
  rounds: number
  reason?: string
  /** The server's decision: the next round may start by itself (Autonomous mode, nothing waiting on the user). */
  continue: boolean
}

const STATUS: Record<GoalStatus, [string, string]> = {
  active: ['working', '进行中'],
  paused: ['paused', '已暂停'],
  done: ['done', '已完成'],
  stopped: ['stopped', '已停止'],
}

// The server's fixed reasons (goals.py), in the panel's language.
const REASONS: Record<string, string> = {
  'awaiting approval': '等待你的确认',
  "awaiting the user's answer": '等待你的回答',
  'paused by the user': '已由你暂停',
  'stopped by the user': '已由你停止',
  'Studio restarted; the user resumes it': '工作室已重启，可继续',
  'waiting for the user to start it': '等待你开始',
  'a budget ran out': '预算已用完',
}

export function goalLine(goal: Goal | undefined, lang: Lang): string {
  if (!goal) return ''
  const zh = lang === 'zh'
  const status = STATUS[goal.status]?.[zh ? 1 : 0] ?? goal.status
  let reason = goal.reason ?? ''
  if (zh && reason)
    reason = REASONS[reason] ?? (reason.startsWith('no new finished stage') ? '多轮没有进展' : reason)
  const rounds = goal.rounds ? (zh ? ` · 第 ${goal.rounds} 轮` : ` · round ${goal.rounds}`) : ''
  return (zh ? '目标 · ' : 'Goal · ') + status + rounds + (reason ? ` · ${reason}` : '')
}

/** The exchange whose goal the panel shows and controls: the newest one with an answer. A round still running,
 *  or one stopped or failed before it answered, leaves the goal row where it was, so the user can pause it. */
export function goalHolder<T extends { reply?: { goal?: Goal } }>(turns: readonly T[]): T | undefined {
  for (let i = turns.length - 1; i >= 0; i--) if (turns[i].reply) return turns[i].reply!.goal ? turns[i] : undefined
  return undefined
}

export interface GoalButtons {
  pause: boolean
  resume: boolean
  stop: boolean
  /** The resume button's words: a goal the model set after the user stopped the last one is started, not resumed. */
  resumeLabel: [string, string]
}

/** The goal row's buttons. Pause and Stop work while a round runs; Resume waits for the panel to be idle and for
 *  the card's approval to be answered (the server refuses it until then). */
export function goalButtons(
  goal: Goal | undefined,
  { busy, stale, waiting }: { busy: boolean; stale?: boolean; waiting?: boolean },
): GoalButtons {
  const live = !!goal && (goal.status === 'active' || goal.status === 'paused')
  const starts = goal?.reason === 'waiting for the user to start it'
  return {
    pause: live && goal!.status === 'active',
    resume: live && goal!.status === 'paused' && !busy && !stale && !waiting,
    stop: live,
    resumeLabel: starts ? ['Start', '开始'] : ['Resume', '继续'],
  }
}

/** Whether the panel may send a goal's next round from this exchange now. A declined card is dismissed in the
 *  panel, but declining answered what the goal waited for: it continues from that turn. */
export function mayContinue(
  entry: { stale?: boolean; dismissed?: boolean },
  { current, busy, declined = false }: { current: boolean; busy: boolean; declined?: boolean },
): boolean {
  return current && !busy && !entry.stale && (!entry.dismissed || declined)
}

/** Whether the panel sends the next round of a goal by itself. Only the server's decision and Autonomous mode. */
export function continues(goal: Goal | undefined, mode: string): boolean {
  return !!goal && goal.status === 'active' && goal.continue && mode === 'autonomous'
}
