<script setup lang="ts">
// An approved job's progress, from its run's measured events only: a determinate bar when a total or a
// fraction was measured, otherwise an indeterminate one; counts only when they were counted.
import { computed } from 'vue'
import type { RunState } from './activity'
import {
  countsText,
  progressFraction,
  progressText,
  shortSeconds,
  stepLabel,
  type Lang,
} from './liveStatus'

const props = defineProps<{
  state: RunState
  lang: Lang
  now: number
  ui: (en: string, zh: string) => string
}>()
// The step doing the work: the latest running job step, else the latest job step, else the latest step.
const step = computed(() => {
  const steps = props.state.order.map((id) => props.state.steps[id]).filter(Boolean)
  return (
    [...steps].reverse().find((s) => s.kind === 'job' && s.status === 'running') ??
    [...steps].reverse().find((s) => s.kind === 'job') ??
    steps.at(-1)
  )
})
const title = computed(() => props.state.title || (step.value ? stepLabel(step.value, props.lang) : ''))
const subtitle = computed(() => {
  const label = step.value && stepLabel(step.value, props.lang)
  return label && label !== title.value ? label : ''
})
const fraction = computed(() => (step.value ? progressFraction(step.value) : undefined))
const amount = computed(() => (step.value ? progressText(step.value, props.lang) : ''))
const counts = computed(() => (step.value ? countsText(step.value, props.lang) : ''))
const elapsed = computed(() =>
  props.state.status === 'running'
    ? shortSeconds(Math.max(0, (props.now - props.state.started) / 1000))
    : '',
)
</script>

<template>
  <section v-if="step" class="run-progress" :aria-label="title || ui('Progress', '进度')">
    <div class="run-progress-head">
      <strong>{{ title }}</strong>
      <span v-if="amount" class="run-progress-amount">{{ amount }}</span>
      <span class="run-progress-time" aria-hidden="true">{{ elapsed }}</span>
    </div>
    <div
      class="run-progress-bar"
      :class="{ indeterminate: fraction === undefined }"
      role="progressbar"
      :aria-label="title || ui('Progress', '进度')"
      aria-valuemin="0"
      aria-valuemax="100"
      :aria-valuenow="fraction === undefined ? undefined : Math.floor(fraction * 100)"
      :aria-valuetext="amount || undefined"
    >
      <span :style="fraction === undefined ? undefined : { width: fraction * 100 + '%' }" />
    </div>
    <small v-if="subtitle" class="run-progress-step">{{ subtitle }}</small>
    <small v-if="step.current" class="run-progress-current">{{ step.current }}</small>
    <small v-if="counts" class="run-progress-counts">{{ counts }}</small>
  </section>
</template>
