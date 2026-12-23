import type { Command } from '../api/commands'
import type { Context } from '../features/assistant/protocol'
declare const EX: { busy?: string; renaming?: string; data?: { reveal?: boolean } }
declare const PJ: { list?: { id: string }[] }
declare function exShown(): boolean
declare function exFind(
  id: string,
): { id: string; made: number; bytes: number; kind: string; project?: string } | undefined
declare function exOpen(id: string): Promise<void>
declare function openProject(id: string): Promise<void>
declare function api(url: string, args: unknown): Promise<unknown>
declare function toast(message: string): void

// The export page alone may resolve the host's opaque id. Never use a
// model-supplied path, fall back to copying it, or open an unlisted project.
export function exportCommands(ctx: Context, menu: Map<string, Command>) {
  if (
    ctx.workspace !== 'exports' ||
    ctx.project ||
    ctx.book ||
    ctx.direct ||
    ctx.dirty ||
    !exShown() ||
    EX.busy ||
    EX.renaming
  )
    return
  const ui = (en: string, zh: string) => (ctx.lang === 'zh' ? zh : en)
  menu.set('export_handoff', {
    title: ui('Saved exports', '已导出音频'),
    proposalOnly: true,
    run: () => {},
    forProposal(reply) {
      if (reply.action !== 'open_export' || !reply.commandArgs || typeof reply.commandArgs !== 'object')
        return
      const { mode, id, made, bytes, source } = reply.commandArgs as Record<string, unknown>
      if (typeof id !== 'string' || !/^(?:[xd]-[a-f0-9]{12}|b-[a-f0-9]{12}-[1-9]\d*)$/.test(id)) return
      const item = exFind(id)
      if (!item || item.bytes !== bytes || item.made !== made) return
      if (mode === 'reveal' && EX.data?.reveal)
        return {
          title: ui('Show in folder', '在文件夹中显示'),
          async run() {
            try {
              await api('/api/exports/reveal', { id })
            } catch {
              toast(
                ui('Reveal this file on the computer running Studio.', '请在运行工作室的本机显示此文件。'),
              )
            }
          },
        }
      if (mode !== 'source') return
      if (item.kind === 'book')
        return { title: ui('Open source chapter', '打开源章节'), run: () => exOpen(id) }
      const project = item.project
      if (
        item.kind === 'project' &&
        project &&
        source === project &&
        PJ.list?.some((p) => p.id === project)
      )
        return { title: ui('Open source project', '打开源项目'), run: () => openProject(project) }
    },
  })
}
