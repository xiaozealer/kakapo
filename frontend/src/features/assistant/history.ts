import type { Context } from './protocol'

// Whether a conversation's history follows the user to a new selection. Only a click within the same
// editor carries it: another clip or range in the same project, or another line or range in the same
// chapter. The shared cases are in scripts/assistant_benchmark/history_contract.json.
export function carriesHistory(from: Context, to: Context) {
  if (from.workspace !== to.workspace || from.enhance === 'book' || to.enhance === 'book') return false
  if (from.project && from.project === to.project)
    return from.clip !== to.clip || from.rangeStart !== to.rangeStart || from.rangeEnd !== to.rangeEnd
  if (from.book && from.book === to.book && from.chapter && from.chapter === to.chapter)
    return (
      from.line !== to.line ||
      from.startLine !== to.startLine ||
      from.endLine !== to.endLine ||
      from.enhance !== to.enhance
    )
  return false
}
