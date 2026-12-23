<script setup lang="ts">
import { tr } from '../../api/shared'
const props = defineProps<{ db: number; label: string }>()
const emit = defineEmits<{ change: [db: number] }>()
function change(event: Event) {
  const input = event.target as HTMLInputElement
  const value = input.valueAsNumber
  if (!Number.isFinite(value) || value < -60 || value > 24) {
    input.value = String(props.db)
    return
  }
  if (value !== props.db) emit('change', value)
}
</script>
<template>
  <label class="track-level">
    <input
      type="number"
      min="-60"
      max="24"
      step=".5"
      :value="db"
      :aria-label="label"
      :title="tr('Double-click for 0 dB')"
      @change="change"
      @dblclick="emit('change', 0)"
      @keydown.enter="($event.target as HTMLInputElement).blur()"
    />
    dB
  </label>
</template>
<style scoped>
.track-level {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  color: var(--label2);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}
.track-level input {
  min-width: 0;
  width: 62px;
  text-align: right;
  font: inherit;
  border: 0;
  background: var(--fill);
  color: var(--label);
  border-radius: 5px;
  padding: 2px 4px;
}
.track-level input:hover {
  background: var(--hover);
}
</style>
