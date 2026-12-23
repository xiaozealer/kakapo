<script setup lang="ts">
// A finished run, collapsed: "✓ Worked for 42 seconds · 12 actions ›". Expanding shows every step.
// Failures, refusals, interruptions and results nobody could verify stay visible while it is collapsed.
import { computed, ref } from 'vue'
import { ChevronRight } from '@lucide/vue'
import type { Summary } from './activity'
import ActivityRow from './ActivityRow.vue'
import { notable, stepRows, summaryLine, type Lang } from './liveStatus'

const props = defineProps<{ summary: Summary; lang: Lang; ui: (en: string, zh: string) => string }>()
const open = ref(false)
const rows = computed(() => stepRows(Array.isArray(props.summary.steps) ? props.summary.steps : []))
const visible = computed(() => notable(rows.value))
const line = computed(() => summaryLine(props.summary, props.lang))
</script>

<template>
  <div v-if="rows.length" class="activity-summary" :class="{ open, troubled: visible.length }">
    <button type="button" class="activity-toggle" :aria-expanded="open" @click="open = !open">
      <span class="activity-mark" aria-hidden="true">{{ visible.length ? '!' : '✓' }}</span>
      <span>{{ line }}</span>
      <ChevronRight :size="13" class="activity-chevron" aria-hidden="true" />
    </button>
    <ol v-if="open" class="activity-log">
      <ActivityRow v-for="row in rows" :key="row.id" :row="row" :lang="lang" :ui="ui" />
    </ol>
    <ol v-else-if="visible.length" class="activity-log activity-notable">
      <ActivityRow v-for="row in visible" :key="row.id" :row="row" :lang="lang" :ui="ui" />
    </ol>
    <small v-if="open && summary.truncated" class="activity-truncated">
      {{ ui('Only the first steps were kept.', '仅保留了前面的步骤。') }}
    </small>
  </div>
</template>
