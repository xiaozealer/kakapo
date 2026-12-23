import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { libraryProposals } from '../src/actions/libraryOperations'
import type { Command, ControlUndo } from '../src/api/commands'
import type { Context, Reply } from '../src/features/assistant/protocol'

vi.mock('../src/features/assistant/scope', () => ({ dirty: () => unsaved }))

let unsaved: boolean
let info: { bank: { current: string; default: string }; voices: { name: string }[]; speech: string }
let latest: Reply
let pool: string[] | null
const studio: Context = { workspace: 'studio', lang: 'en' }
const script: Context = { workspace: 'script', lang: 'en', book: '123456abcdef', chapter: 1 }
const voices: Context = { workspace: 'voices', lang: 'zh', voice: 'Nia' }

function proposal(command: string, payload: Record<string, unknown>, ctx: Context = studio) {
  const control = command === 'voice' ? 'review_voice_operation' : 'review_model_operation'
  latest = {
    title: 'Prepare',
    scope: 'Current',
    detail: 'Review your choice',
    used: 'rules',
    action: String(payload.op),
    command: control,
    commandArgs: {
      step: payload,
      revision: 'a'.repeat(64),
      ...(command === 'voice' ? { bank: 'Local' } : {}),
    },
  }
  return proposed(ctx, latest)
}

function proposed(ctx: Context, reply: Reply) {
  const commands = new Map<string, Command>()
  libraryProposals(ctx, commands)
  for (const item of commands.values()) expect(item.proposalOnly).toBe(true)
  return commands.get(reply.command ?? '')?.forProposal?.(reply)
}

beforeEach(() => {
  unsaved = false
  pool = null
  info = {
    bank: { current: 'Local', default: 'Default' },
    voices: [{ name: 'Nia' }, { name: 'Lee' }],
    speech: 'Test',
  }
  vi.stubGlobal('INFO', info)
  vi.stubGlobal('castable', () => info.voices)
  vi.stubGlobal('castPool', () => pool)
  vi.stubGlobal('setPool', (p: typeof pool) => {
    pool = p
  })
  vi.stubGlobal('fetch', async () => new Response(JSON.stringify(latest)))
  vi.stubGlobal('GROUPS', () => ({ speech: 'Speech' }))
  vi.stubGlobal('PLUG', { data: { findable: ['speech'] }, jobs: {} })
  vi.stubGlobal('SETUP', { queue: [], resume: null })
  vi.stubGlobal('HUB', { busy: false })
  vi.stubGlobal('PLUGADD', {})
  vi.stubGlobal('document', { getElementById: () => ({ hasAttribute: () => true }) })
})
afterEach(() => vi.unstubAllGlobals())

test('a casting-pool change and undo belong to one active bank and pool', () => {
  const card: Reply = {
    command: 'apply_casting_pool',
    action: 'casting_pool',
    commandArgs: { before: null, after: ['Lee'], available: ['Lee', 'Nia'], bank: 'Local' },
    title: '',
    detail: '',
    scope: '',
    used: 'model',
  }
  const apply = () => proposed(script, card)!.run() as unknown as ControlUndo
  expect(proposed({ ...script, line: 2 }, card)).toBeUndefined()
  expect(
    proposed(script, {
      ...card,
      commandArgs: { bank: 'Local', available: ['Lee', 'Nia'], before: null, after: ['Sam'] },
    }),
  ).toBeUndefined()
  const receipt = apply()
  expect(pool).toEqual(['Lee'])
  expect(receipt.undo()).toBe(true)
  expect(pool).toBeNull()
  const changed = apply()
  info.bank.current = 'other'
  expect(changed.undo()).toBe(false)
  info.bank.current = 'Local'
  pool = []
  expect(changed.undo()).toBe(false)
})

test('record and import prepare an exact new name or selected existing voice, without recording', async () => {
  const open = vi.fn()
  const input = { value: '' }
  vi.stubGlobal('document', { querySelector: () => input })
  vi.stubGlobal('openAdd', open)
  for (const k of ['REC', 'SPLIT']) vi.stubGlobal(k, null)
  vi.stubGlobal('TAKES', [])
  const step = { op: 'capture_voice', source: 'record', name: '雨', append: false }
  await proposal('voice', step)!.run()
  expect(input.value).toBe('雨')
  expect(open).toHaveBeenCalledWith('record', null, null)
  await expect(proposal('voice', step)!.run()).rejects.toMatchObject({ status: 409 })
  input.value = ''
  const append = { ...step, source: 'files', name: 'Nia', append: true }
  await proposal('voice', append, voices)!.run()
  expect(open).toHaveBeenCalledWith('files', null, 'Nia')
  expect(proposal('voice', { ...append, name: 'Lee' }, voices)).toBeUndefined()
  expect(proposal('voice', { ...step, name: '../wrong' })).toBeUndefined()
  expect(open).toHaveBeenCalledTimes(2)
})

test('destructive operations require current server state and another explicit confirmation', async () => {
  const remove = vi.fn()
  const ask = vi.fn().mockResolvedValue(false)
  vi.stubGlobal('deleteBank', remove)
  vi.stubGlobal('ask', ask)
  const step = { op: 'delete_bank', name: 'Local' }
  await proposal('voice', step)!.run()
  expect(ask).toHaveBeenCalledOnce()
  expect(remove).not.toHaveBeenCalled()
  ask.mockImplementationOnce(async () => {
    latest = { ...latest, commandArgs: {} }
    return true
  })
  await expect(proposal('voice', step)!.run()).rejects.toMatchObject({ status: 409 })
  expect(remove).not.toHaveBeenCalled()
  ask.mockResolvedValue(true)
  await proposal('voice', step)!.run()
  expect(remove).toHaveBeenCalledWith('Local')
  const staged = proposal('voice', step)!
  info.bank.current = 'other'
  await expect(staged.run()).rejects.toMatchObject({ status: 409 })
  expect(remove).toHaveBeenCalledOnce()
})

test('bank transfer, extraction and starter proposals never auto-confirm', async () => {
  const ask = vi.fn().mockResolvedValue(false)
  const click = vi.fn()
  vi.stubGlobal('ask', ask)
  vi.stubGlobal('document', { getElementById: () => ({ click, matches: () => false }) })
  vi.stubGlobal('cancelBuild', click)
  vi.stubGlobal('continueBuild', click)
  for (const mode of ['import', 'save']) await proposal('voice', { op: 'bank_archive', mode })!.run()
  for (const mode of ['resume', 'stop'])
    await proposal('voice', { op: 'voice_extraction', mode, name: 'Active' })!.run()
  expect(ask).toHaveBeenCalledTimes(4)
  expect(click).not.toHaveBeenCalled()
  expect(proposal('voice', { op: 'starter_voices' })).toBeUndefined()
  info.voices = []
  const starter = vi.fn()
  vi.stubGlobal('starterVoices', starter)
  await proposal('voice', { op: 'starter_voices' })!.run()
  expect(starter).toHaveBeenCalledWith(expect.any(Function))
})

test('online search is a draft and plugin installation stops at the picker', async () => {
  const find = vi.fn(),
    choose = vi.fn(),
    open = vi.fn()
  vi.stubGlobal('loadPlugins', vi.fn())
  vi.stubGlobal('findModel', find)
  vi.stubGlobal('plugAddOpen', open)
  vi.stubGlobal('document', {
    getElementById: () => ({ hasAttribute: () => true }),
    querySelector: (id: string) => (id === '#pazip' ? { click: choose, focus: vi.fn() } : null),
  })
  await proposal('model', { op: 'online_model_search', task: 'speech', query: 'speaker' })!.run()
  expect(find).toHaveBeenCalledWith('speech', null, 'speaker')
  await proposal('model', { op: 'add_plugin', source: 'zip' })!.run()
  expect(choose).toHaveBeenCalledOnce()
  expect(open).toHaveBeenCalledOnce()
  expect(proposal('model', { op: 'add_plugin', source: 'https://example.org' })).toBeUndefined()
})

test('model setup only after explicit confirmation against the current model row', async () => {
  const setup = vi.fn(),
    ask = vi.fn().mockResolvedValue(false)
  vi.stubGlobal('ask', ask)
  vi.stubGlobal('plugBusy', () => false)
  vi.stubGlobal('openSetup', vi.fn())
  vi.stubGlobal('plugGet', () => ({ id: 'read.aloud' }))
  vi.stubGlobal('plugGo', setup)
  const status = { action: 'setup' }
  vi.stubGlobal('modelStatus', () => status)
  const step = { op: 'model_setup', mode: 'setup', model: 'read.aloud' }
  await proposal('model', step)!.run()
  expect(setup).not.toHaveBeenCalled()
  ask.mockResolvedValue(true)
  await proposal('model', step)!.run()
  expect(setup).toHaveBeenCalledWith('read.aloud')
  ask.mockImplementationOnce(async () => {
    status.action = 'current'
    return true
  })
  await expect(proposal('model', step)!.run()).rejects.toMatchObject({ status: 409 })
  expect(setup).toHaveBeenCalledOnce()
})

test('stopping one installation cannot stop a replacement job or clear a queued workflow', async () => {
  const stop = vi.fn()
  const ask = vi.fn().mockResolvedValue(true)
  const job = { job: 'first', state: 'running' }
  const setup = { queue: [] as string[], resume: null }
  vi.stubGlobal('SETUP', setup)
  vi.stubGlobal('PLUG', { jobs: { 'read.aloud': job } })
  vi.stubGlobal('ask', ask)
  vi.stubGlobal('openSetup', vi.fn())
  vi.stubGlobal('plugGet', () => ({ id: 'read.aloud' }))
  vi.stubGlobal('plugStop', stop)
  vi.stubGlobal('modelStatus', () => ({ action: 'stop' }))
  const step = { op: 'model_setup', mode: 'stop', model: 'read.aloud' }
  ask.mockImplementationOnce(async () => {
    job.job = 'replacement'
    return true
  })
  await expect(proposal('model', step)!.run()).rejects.toMatchObject({ status: 409 })
  ask.mockImplementationOnce(async () => {
    setup.queue.push('keep.this')
    return true
  })
  await expect(proposal('model', step)!.run()).rejects.toMatchObject({ status: 409 })
  expect(setup.queue).toEqual(['keep.this'])
  expect(stop).not.toHaveBeenCalled()
  setup.queue = []
  await proposal('model', step)!.run()
  expect(stop).toHaveBeenCalledWith('read.aloud')
})

test('model settings visit the task, and removal rechecks the model after confirmation', async () => {
  const setup = vi.fn()
  const removed = vi.fn()
  let removable = true
  vi.stubGlobal('openSetup', setup)
  vi.stubGlobal('plugGet', () => ({ id: 'read.aloud' }))
  vi.stubGlobal('modelStatus', () => ({ removable }))
  vi.stubGlobal('plugRemove', async (id: string, check: () => Promise<void>) => {
    removable = false
    await check()
    removed(id)
  })
  await proposal('model', { op: 'model_settings', task: 'speech' })!.run()
  expect(setup).toHaveBeenCalledWith('speech')
  expect(proposal('model', { op: 'model_settings', task: 'unknown' })).toBeUndefined()
  const removal = { op: 'model_setup', mode: 'remove', model: 'read.aloud' }
  await expect(proposal('model', removal)!.run()).rejects.toMatchObject({ status: 409 })
  expect(removed).not.toHaveBeenCalled()
})

test('voice removal requires a matching selection and preserves newly unsaved edits', async () => {
  const removed = vi.fn()
  vi.stubGlobal('removeVoice', async (voice: string, sure: boolean, check: () => Promise<void>) => {
    expect(sure).toBe(false)
    unsaved = true
    await check()
    removed(voice)
  })
  const step = { op: 'remove_voice', voice: 'Nia' }
  expect(proposal('voice', step, { ...voices, voice: 'Lee' })).toBeUndefined()
  await expect(proposal('voice', step, voices)!.run()).rejects.toMatchObject({ status: 409 })
  expect(removed).not.toHaveBeenCalled()
})

test('building a voice bank prepares a name and preserves an existing draft', async () => {
  const build = vi.fn()
  const focus = vi.fn()
  const input = { value: 'Unfinished' }
  const form = { querySelector: (key: string) => (key === '#buildfiles' ? { focus } : null) }
  vi.stubGlobal('document', {
    querySelector: (id: string) => (id === '#buildname' ? input : form),
    getElementById: (id: string) => (id === 'bank-build' ? { click: build } : { hasAttribute: () => true }),
  })
  const step = { op: 'build_voice_bank', name: 'Guest interviews' }
  await expect(proposal('voice', step)!.run()).rejects.toMatchObject({ status: 409 })
  expect(build).not.toHaveBeenCalled()
  expect(input.value).toBe('Unfinished')
  input.value = ''
  await proposal('voice', step)!.run()
  expect(build).toHaveBeenCalledOnce()
  expect(focus).toHaveBeenCalledOnce()
  expect(input.value).toBe(step.name)
})
