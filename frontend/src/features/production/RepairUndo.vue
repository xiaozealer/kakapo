<script setup lang="ts">
import { ref, watch } from 'vue'
import { RotateCcw } from '@lucide/vue'
import { ui } from '../chapters/review'
import { activeReview } from './inbox'
import { canReopen, ignoring, reopenRepair, selection } from './repairs'

const emit = defineEmits<{ open: [] }>()
const problem = ref('')
watch(activeReview, () => {
  problem.value = ''
})
watch(canReopen, (ready) => {
  if (ready) problem.value = ''
})
function reopen() {
  problem.value = ''
  try {
    reopenRepair()
    emit('open')
  } catch (e) {
    problem.value = (e as Error).message
  }
}
</script>
<template>
  <button
    v-if="canReopen"
    class="btn"
    :disabled="!!ignoring || !!selection"
    :title="ui('Compare the last repair before undoing it', '撤销前对比上次修复的录音')"
    @click="reopen"
  >
    <RotateCcw :size="14" />{{ ui('Undo repair…', '撤销修复…') }}
  </button>
  <span v-if="problem" role="alert">{{ problem }}</span>
</template>
