<script setup lang="ts">
import { computed } from 'vue'
import { useStudio } from '../../stores/studio'
import { changeGoal, reports } from './inbox'
import { measured, rateLabel, type Targets } from './pace'

const studio = useStudio()
const ui = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
const props = defineProps<{ url: string; compact?: boolean }>()
const emit = defineEmits<{ changed: [] }>()
const report = computed(() => reports.value.get(props.url))
const pacing = computed(() => measured(report.value?.entries ?? []))
function updatePace(unit: keyof Targets, event: Event) {
  const input = event.target as HTMLInputElement
  if (!input.reportValidity()) return
  changeGoal(props.url, unit, input.value ? input.valueAsNumber : undefined)
  emit('changed')
}
</script>
<template>
  <details v-if="report && pacing.length" class="pace-box" :class="{ compact }">
    <summary>
      {{ compact ? ui('Minimum pace', '最低语速') : ui('Narration pace', '旁白语速') }}
      <span v-for="p in pacing" :key="p.unit"> · {{ p.rate }} {{ rateLabel(p.unit, ui) }}</span>
    </summary>
    <p v-if="compact">
      {{
        ui(
          'Verified narration only. Clear a minimum to turn it off for this session.',
          '仅限核实过的旁白。清空下限即可在本次会话中关闭。',
        )
      }}
    </p>
    <p v-else>
      {{
        ui(
          'Pace includes pauses within verified lines. Set a minimum for this session. On a slow line, choose Review take to check for a faster preview.',
          '按原文相符的旁白估算，包含句中停顿。设置本次会话的语速下限后，选中偏慢的句子，点“检查录音”查看是否可以试听加速版。',
        )
      }}
    </p>
    <!-- Preserve drafts on repaint. Reseed on committed changes from other controls. -->
    <label v-for="p in pacing" :key="url + '/' + p.unit + '/' + report.targets[p.unit]">
      {{ ui('Minimum', '下限') }}
      <input
        type="number"
        min="1"
        max="1000"
        :placeholder="ui('Off', '关闭')"
        :value.attr="report.targets[p.unit]"
        @change="updatePace(p.unit, $event)"
      />
      {{ rateLabel(p.unit, ui) }} · {{ p.count }}
      {{ p.count === 1 ? ui('line', '句') : ui('lines', '句') }}
    </label>
  </details>
</template>
<style scoped>
.pace-box {
  margin-top: 14px;
  padding: 10px 12px;
  font-size: 12px;
  border: 1px solid var(--sep);
  border-radius: 9px;
}
.pace-box summary {
  font-weight: 600;
  cursor: pointer;
}
.pace-box span {
  color: var(--label2);
  font-weight: 400;
  font-variant-numeric: tabular-nums;
}
.pace-box p,
.pace-box label {
  margin-top: 7px;
}
.pace-box label {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.pace-box input {
  width: 72px;
  padding: 5px 8px;
  border-radius: 6px;
  border: 1px solid var(--sep);
  background: var(--win);
  color: var(--label);
}
.pace-box.compact {
  margin: 0 5px 6px;
  padding: 9px;
}
.pace-box p {
  margin-bottom: 0;
  font-size: 12px;
  color: var(--label2);
  line-height: 1.5;
}
</style>
