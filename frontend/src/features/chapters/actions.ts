import { h, render } from 'vue'
import { lineControls, type LineActionProps } from '../../api/editor'
import LineActions from './LineActions.vue'

// Line editing and playback need the buttons synchronously, including before
// the next paint. Keep their lifetime tied to the editor's existing row nodes.
const targets = new Map<HTMLElement, LineActionProps>()
export function lineActions(target: HTMLElement, index: number) {
  const before = targets.get(target)
  const props = lineControls.props(index)
  // Playback notifies the entire list even when only one play icon changed.
  if (
    before &&
    (Object.keys(props) as (keyof LineActionProps)[]).every((key) => before[key] === props[key])
  )
    return
  if (!before) target.replaceChildren()
  targets.set(target, props)
  render(h(LineActions, props), target)
}
export function clearActions() {
  for (const target of targets.keys()) render(null, target)
  targets.clear()
}
