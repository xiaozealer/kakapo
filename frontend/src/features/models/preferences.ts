import { computed, ref } from 'vue'

export type SettingsSection = 'general' | 'ai' | 'speech' | 'defaults' | 'library' | 'plugins' | 'runtimes'
export const settingsSection = ref<SettingsSection>('general')
declare function openSetup(task?: string, section?: SettingsSection): Promise<void>
declare function pref(key: string, value?: string): string | null

export const openPreferences = (section: SettingsSection = 'general') => openSetup(undefined, section)

// Consumed once, after the user clicks an online search in AI Kakapo.
export const marketplaceSearch = ref<string>()

export type HistoryLimit = number | 'full'
export const historyChoices: HistoryLimit[] = [2, 4, 8, 16, 32, 64, 'full']
const history = ref<HistoryLimit>()
export function useHistoryLimit() {
  if (history.value === undefined) {
    const raw = pref('assistantHistoryTurns')
    const saved = raw === 'full' ? raw : Number(raw)
    history.value = historyChoices.includes(saved) ? saved : 8
  }
  return computed({
    get: () => history.value!,
    set(value: HistoryLimit) {
      if (!historyChoices.includes(value)) return
      history.value = value
      pref('assistantHistoryTurns', String(value))
    },
  })
}

export type AssistantMode = 'plan' | 'interactive' | 'autonomous'
const draftsWithoutClick = ref<boolean>()
/** Settings › AI: new conversations start in Autonomous when on, Interactive when off. */
export function useDraftsWithoutClick() {
  if (draftsWithoutClick.value === undefined) draftsWithoutClick.value = pref('assistantDraftsWithoutClick') === 'on'
  return computed({
    get: () => draftsWithoutClick.value!,
    set(value: boolean) {
      draftsWithoutClick.value = value
      pref('assistantDraftsWithoutClick', value ? 'on' : 'off')
    },
  })
}
export const defaultMode = (): AssistantMode => (useDraftsWithoutClick().value ? 'autonomous' : 'interactive')
