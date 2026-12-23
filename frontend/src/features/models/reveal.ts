import { ref } from 'vue'

// The model a deep link (openSetup's plugin) asks the library to show: its size is picked and its alternatives unfold
// before the page looks for its row.
export const revealedModel = ref('')
export function revealModel(id: string) {
  revealedModel.value = id
}
