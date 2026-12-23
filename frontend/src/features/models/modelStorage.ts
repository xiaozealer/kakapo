import { computed, reactive, ref } from 'vue'
import { serverText, tr } from '../../api/shared'

export interface Download {
  id: string
  kind: 'chat' | 'plugin' | 'cache' | 'leftovers' | 'partial' | 'local'
  roles: string[]
  plugin?: string
  name: string
  bytes: number
  paths: string[]
  blocked: '' | 'shared' | 'external'
}
interface Report {
  bytes: number
  rows: Download[]
  previous: string[]
}
declare function api(url: '/api/models/storage'): Promise<Report>
declare function api(
  url: '/api/models/storage/remove',
  body: { id: string; confirm_roles: boolean; confirm_folder: boolean },
): Promise<Report & { removed_bytes: number }>
declare function ask(title: string, detail: string, yes: string, destructive: boolean): Promise<boolean>

export const fileSize = (bytes: number) =>
  bytes >= 2 ** 30 ? (bytes / 2 ** 30).toFixed(2) + ' GiB' : Math.ceil(bytes / 2 ** 20) + ' MiB'

export function useModelStorage(
  lang: () => 'en' | 'zh',
  busy: () => boolean,
  removed: (speech: boolean) => Promise<void>,
) {
  const ui = (en: string, zh: string) => (lang() === 'zh' ? zh : en)
  const report = ref<Report>()
  const pending = ref(false)
  const notice = ref('')
  const error = ref('')
  const locked = computed(() => busy() || pending.value)
  const action = (r: Download) =>
    r.kind === 'partial'
      ? ui('Discard download', '放弃下载')
      : r.kind === 'leftovers' || r.kind === 'cache'
        ? ui('Delete cache', '删除缓存')
        : ui('Uninstall', '卸载')
  const label = (r: Download) =>
    r.kind === 'leftovers' ? ui('Unreferenced Hugging Face files', '无引用的 Hugging Face 文件') : r.name

  // One index for both catalogue and local rows. Only loose cache files appear in Clean up.
  const index = computed(() => {
    const plugins = new Map<string, Download>()
    const folders = new Map<string, Download>()
    const leftover: Download[] = []
    for (const row of report.value?.rows ?? []) {
      if (row.plugin) plugins.set(row.plugin, row)
      else if (row.kind === 'chat' || row.kind === 'local') folders.set(row.paths[0], row)
      else leftover.push(row)
    }
    const bytes = leftover.reduce((n, r) => n + (r.blocked ? 0 : r.bytes), 0)
    return { plugins, folders, leftover, bytes }
  })
  let generation = 0
  async function refresh() {
    if (pending.value) return
    const current = ++generation
    try {
      const result = await api('/api/models/storage')
      if (current === generation) {
        report.value = result
        error.value = ''
      }
    } catch (e) {
      if (current === generation) error.value = serverText(e instanceof Error ? e.message : String(e))
    }
  }
  function roles(r: Download) {
    const names: Record<string, string> = {
      assistant: ui('AI agent', 'AI 助手'),
      director: tr('Director'),
      reviewer: tr('Reviewer'),
      speech: ui('Narration', '旁白'),
      loaded: ui('Loaded', '已加载'),
    }
    return r.roles.map((key) => names[key] ?? key.replace('step/', '')).join(' · ')
  }
  async function remove(row: Download) {
    if (locked.value || row.blocked) return
    let detail =
      row.kind === 'cache'
        ? ui('Another tool may need to download these files again.', '其他工具可能需要重新下载这些文件。')
        : ui(
            'Studio keeps shared files, plugins, runtimes and projects.',
            '共享文件、插件、运行时和项目会保留。',
          )
    if (row.kind === 'local')
      detail =
        ui(
          'Delete the entire local folder, including any custom files. Studio has no verified download source for this copy.',
          '将删除整个本地文件夹及自定义文件。此副本没有可验证的下载来源。',
        ) +
        ' ' +
        row.paths[0]
    if (row.roles.length)
      detail +=
        ' ' +
        roles(row) +
        '. ' +
        ui(
          'Studio will unload this model and reset affected roles to an available default, if any.',
          '将卸载此模型，并为相关角色恢复可用的默认模型（如有）。',
        )
    if (
      !(await ask(
        ui('Delete ', '删除 ') + label(row) + ' (' + fileSize(row.bytes) + ')?',
        detail,
        action(row),
        true,
      ))
    )
      return
    if (locked.value) return
    generation++
    pending.value = true
    error.value = notice.value = ''
    try {
      const result = await api('/api/models/storage/remove', {
        id: row.id,
        confirm_roles: !!row.roles.length,
        confirm_folder: row.kind === 'local',
      })
      report.value = result
      notice.value = ui('Removed ', '已删除 ') + label(row) + ' · ' + fileSize(result.removed_bytes)
      await removed(row.roles.includes('speech'))
    } catch (e) {
      error.value = serverText(e instanceof Error ? e.message : String(e))
    } finally {
      pending.value = false
    }
  }

  return reactive({
    lang: computed(lang),
    roles,
    report,
    index,
    error,
    notice,
    pending,
    locked,
    action,
    label,
    remove,
    refresh,
  })
}
export type Storage = ReturnType<typeof useModelStorage>
