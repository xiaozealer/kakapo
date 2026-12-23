// Local language runtimes as the chat hub reports them (`runtime`, and the compatible `runtimes`, recommended first).
import type { ChatSnapshot, Transfer } from './catalog'

const NAMES: Record<string, string> = {
  mlx: 'MLX',
  'mlx-lm': 'MLX-LM',
  'mlx-audio': 'MLX Audio',
  'audio-cpp': 'audio.cpp',
  'mlx-vlm': 'MLX-VLM',
  torch: 'PyTorch',
  transformers: 'Transformers',
}

/** A runtime's display name; an unknown one is shown as the server names it. */
export function runtimeName(id: string) {
  return NAMES[id.toLowerCase()] ?? id
}

/** The runtimes a model can be installed with: the compatible ones in the server's order, with the selected one
 *  included even when the list leaves it out. More than one means the user may override the selection. */
export function runtimeChoices({ runtime, runtimes }: Pick<ChatSnapshot, 'runtime' | 'runtimes'>) {
  const listed = (runtimes ?? []).filter(Boolean)
  return [...new Set(listed.includes(runtime) ? listed : [runtime, ...listed])]
}

/** The recommended runtime: the first compatible one, else the selected one. */
export function recommendedRuntime({ runtime, runtimes }: Pick<ChatSnapshot, 'runtime' | 'runtimes'>) {
  return runtimes?.find(Boolean) ?? runtime
}

/** The download request: `runtime` is sent only when the user picked one other than the selected default, so
 *  requests without a choice stay exactly as before. */
export function downloadRequest({ repo, revision, runtime }: ChatSnapshot, chosen?: string) {
  return chosen && chosen !== runtime ? { repo, revision, runtime: chosen } : { repo, revision }
}

/** The runtime a running transfer is setting up, or '' while it downloads (or reports no runtime). */
export function settingUp({ phase, runtime }: Pick<Transfer, 'phase' | 'runtime'>) {
  return phase === 'setup' && runtime ? runtime : ''
}
