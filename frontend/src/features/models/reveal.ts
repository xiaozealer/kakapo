import { ref } from 'vue'

// The model a deep link (openSetup's plugin) asks the library to show: its size is picked and its alternatives unfold
// before the page looks for its row.
export const localImportRequest = ref<{ repo: string; role?: import('./catalog').Role }>()
export const revealedModel = ref('')
export function revealModel(id: string) {
  revealedModel.value = id
}
// Focus the row itself, never its button, so a second Enter cannot act on it.
export function focusRow(row?: HTMLElement | null) {
  if (!row) return
  row.tabIndex = -1
  row.focus({ preventScroll: true })
  row.scrollIntoView({ block: 'center' })
}
