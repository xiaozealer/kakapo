import { request, type Context, type Reply } from '../features/assistant/protocol'

// The editor never manufactures a callback, a model name, a path or an approval.
type Scalar = string | number | boolean
export type Value = Scalar | Scalar[]
export interface Field {
  type: 'string' | 'number' | 'integer' | 'boolean' | 'array'
  title?: string
  description?: string
  enum?: Scalar[]
  const?: Scalar
  default?: Value | null
  minimum?: number
  maximum?: number
  exclusiveMinimum?: number
  exclusiveMaximum?: number
  minLength?: number
  maxLength?: number
  minItems?: number
  maxItems?: number
  items?: Field
}
export interface Action {
  id: string
  group: string
  scope: string
  next: string[]
  changes?: string[]
  label: string
  description: string
  parameters: { properties: Record<string, Field>; required?: string[] }
  mode: 'alone' | 'transaction' | 'chain' | 'last'
  transaction: string
  needs_message: boolean
  requires_previous?: boolean
  preset?: Record<string, Value>
}
export interface Step {
  op: string
  [key: string]: Value
}
export interface Pending {
  id: string
  title: string
  steps: Step[]
  message: string
}
export interface Catalogue {
  actions: Action[]
  revision: string
  max_steps: number
  pending: Pending[]
}
export interface Proposal {
  stamp: string
  title: string
  context: Context
  // A form carries its catalogue revision. A fixed Studio control may omit it.
  request: { revision?: string; steps: Step[]; message?: string } | { pending: string }
}

export const registry = {
  list(context: Context, signal?: AbortSignal) {
    return request<Catalogue>('/list', { context }, signal, '/api/actions')
  },
  preview({ context, request: proposal }: Proposal, session?: string) {
    if ('pending' in proposal)
      return request<Reply>(
        '/pending/' + encodeURIComponent(proposal.pending),
        { context },
        undefined,
        '/api/actions',
      )
    return request<Reply>('/preview', { context, ...proposal, session }, undefined, '/api/actions')
  },
  dismiss(id: string, context: Context) {
    return request(
      '/pending/' + encodeURIComponent(id),
      { context, dismiss: true },
      undefined,
      '/api/actions',
    )
  },
}

// This is only for presentation. Studio validates every step and executor on receipt.
export function additions(catalogue: Catalogue, chosen: Action[]) {
  const last = chosen.at(-1)
  if (!last || chosen.length >= catalogue.max_steps) return []
  return catalogue.actions.filter((a) => last.next.includes(a.id))
}

export function defaults(action: Action): Step {
  const step: Step = { op: action.id }
  for (const [name, field] of Object.entries(action.parameters.properties)) {
    const value = action.preset?.[name] ?? field.const ?? field.default
    if (value != null) step[name] = Array.isArray(value) ? [...value] : value
  }
  return step
}

export function scalar(field: Field, raw: string): Scalar {
  if (field.type === 'string') return raw
  if (field.type === 'boolean') return raw === 'true'
  // Select elements don't implement valueAsNumber. Reconstruct the JSON
  // scalar from its schema, including 0 and numeric enum choices.
  return raw.trim() ? Number(raw) : NaN
}

export function choices(field: Field): Scalar[] | undefined {
  if (field.const !== undefined) return [field.const]
  return field.enum || (field.type === 'boolean' ? [true, false] : undefined)
}

function accepts(field: Field, value: Value): boolean {
  if (Array.isArray(value))
    return (
      field.type === 'array' &&
      !!field.items &&
      value.length >= (field.minItems ?? 0) &&
      value.length <= (field.maxItems ?? Infinity) &&
      value.every((v) => accepts(field.items!, v))
    )
  const menu = choices(field)
  if (menu && !menu.includes(value)) return false
  if (typeof value === 'boolean') return field.type === 'boolean'
  if (typeof value === 'string')
    return (
      field.type === 'string' &&
      value.trim().length >= (field.minLength ?? 0) &&
      value.length <= (field.maxLength ?? Infinity)
    )
  return (
    (field.type === 'number' || (field.type === 'integer' && Number.isInteger(value))) &&
    Number.isFinite(value) &&
    value >= (field.minimum ?? -Infinity) &&
    value <= (field.maximum ?? Infinity) &&
    value > (field.exclusiveMinimum ?? -Infinity) &&
    value < (field.exclusiveMaximum ?? Infinity)
  )
}

export function valid(action: Action, step: Step) {
  if (step.op !== action.id) return false
  if (action.changes?.length && !action.changes.some((key) => step[key] !== undefined)) return false
  const { properties, required = [] } = action.parameters
  return Object.entries(properties).every(([name, field]) => {
    const value = step[name]
    if (value === undefined) return !required.includes(name)
    if (typeof value === 'string' && !value.trim() && (required.includes(name) || value !== ''))
      return false
    return accepts(field, value)
  })
}
