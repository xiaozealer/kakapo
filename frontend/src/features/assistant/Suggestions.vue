<script setup lang="ts">
import type { Suggestion } from './protocol'
defineProps<{ items: Suggestion[]; busy: boolean; lineInspector?: boolean }>()
const emit = defineEmits<{ choose: [message: string] }>()
</script>
<template>
  <div
    v-if="items.length || lineInspector"
    class="assistant-suggestions"
    :class="{ 'assistant-line-suggestions': lineInspector }"
  >
    <button
      v-for="option in items"
      :key="option.message"
      type="button"
      :disabled="busy"
      :title="option.message"
      @click="emit('choose', option.message)"
    >
      {{ option.label }}
    </button>
  </div>
</template>
