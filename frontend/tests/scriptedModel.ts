import { expect, type APIRequestContext } from '@playwright/test'

// The browser test server (tests/serve.py) stands in for the local chat model
// with a queue of scripted assistant/1 turns. Studio still validates each
// call and runs the real preview, approval and undo. Without scripted turns
// the assistant has no model and shows its real "choose a model" card.
type Args = Record<string, unknown>
export type Turn =
  | { kind: 'tool'; name: string; arguments: Args }
  | { kind: 'reply' | 'clarify' | 'unavailable'; text: string }
export interface Frame {
  user: string
  workspace: string
  phase?: string
  selection: Args
  tools: Record<string, { operations?: Record<string, unknown> }>
  [key: string]: unknown
}

export const tool = (name: string, args: Args = {}): Turn => ({ kind: 'tool', name, arguments: args })
export const plan = (...steps: Args[]): Turn => tool('plan', { steps })
export const reply = (text: string): Turn => ({ kind: 'reply', text })

/** A structured answer to one of the Director's other requests, matched by the schema field it fills. */
export interface Reading {
  field: string
  answer: Args
}

export async function script(request: APIRequestContext, turns: Turn[], readings: Reading[] = []) {
  await expect(await request.post('/api/test/model/script', { data: { turns, readings } })).toBeOK()
}

export async function resetModel(request: APIRequestContext) {
  await expect(await request.post('/api/test/model/reset')).toBeOK()
}

/** Every turn the model was given since the last reset, and how many scripted turns remain. */
export async function frames(request: APIRequestContext): Promise<{ frames: Frame[]; queued: number }> {
  const response = await request.get('/api/test/model/frames')
  await expect(response).toBeOK()
  return response.json()
}
