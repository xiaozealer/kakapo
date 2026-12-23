<script setup lang="ts">
// One step of a run: what it was, how it went and how long it took. Details (status code, the outcome the
// step reported, its measured progress and nested steps) open on demand.
import { computed, ref } from 'vue'
import { ChevronRight } from '@lucide/vue'
import {
  attemptText,
  countsText,
  progressText,
  shortSeconds,
  statusWord,
  stepLabel,
  type Lang,
  type Row,
} from './liveStatus'

const props = defineProps<{ row: Row; lang: Lang; now?: number; ui: (en: string, zh: string) => string }>()
const open = ref(false)
const running = computed(() => props.row.status === 'running')
const label = computed(() => stepLabel(props.row, props.lang))
const progress = computed(() => (running.value ? progressText(props.row.progress, props.lang) : ''))
const counts = computed(() => countsText(props.row.progress, props.lang))
const retry = computed(() => attemptText(props.row.attempt, props.lang))
const time = computed(() => {
  const { elapsed, started } = props.row
  if (typeof elapsed === 'number') return shortSeconds(elapsed)
  if (running.value && started && props.now) return shortSeconds(Math.max(0, (props.now - started) / 1000))
  return ''
})
const more = computed(
  () =>
    !!props.row.code ||
    !!props.row.children.length ||
    !!counts.value ||
    !!props.row.progress.current ||
    !!props.row.progress.stage ||
    (props.row.detail?.length ?? 0) > 40,
)
const mark = { running: '', ok: '✓', failed: '✕', refused: '⊘', interrupted: '◼', unknown: '?' }
</script>

<template>
  <li class="activity-row" :class="[row.status, 'kind-' + row.kind]">
    <component
      :is="more ? 'button' : 'div'"
      class="activity-line"
      v-bind="more ? { type: 'button', 'aria-expanded': open } : {}"
      @click="more && (open = !open)"
    >
      <span class="activity-mark" aria-hidden="true">
        <span v-if="running" class="activity-dot" />
        <template v-else>{{ mark[row.status] }}</template>
      </span>
      <span class="activity-label">
        <span class="activity-text" :class="{ 'activity-shimmer': running }"
          >{{ label }}{{ running ? '…' : '' }}</span
        >
        <span v-if="row.detail" class="activity-detail"> · {{ row.detail }}</span>
        <span v-if="progress" class="activity-detail"> · {{ progress }}</span>
        <span v-if="retry" class="activity-retry"> · {{ retry }}</span>
        <span class="assistant-vh"> ({{ statusWord(row.status, lang) }})</span>
      </span>
      <span class="activity-time" :aria-hidden="running ? 'true' : undefined">{{ time }}</span>
      <ChevronRight v-if="more" :size="13" class="activity-chevron" aria-hidden="true" />
    </component>
    <div v-if="more && open" class="activity-more">
      <dl>
        <template v-if="row.status !== 'running' && row.status !== 'ok'">
          <dt>{{ ui('Outcome', '结果') }}</dt>
          <dd>{{ statusWord(row.status, lang) }}</dd>
        </template>
        <template v-if="row.code">
          <dt>{{ ui('Code', '代码') }}</dt>
          <dd>
            <code>{{ row.code }}</code>
          </dd>
        </template>
        <template v-if="row.detail">
          <dt>{{ ui('Detail', '详情') }}</dt>
          <dd>{{ row.detail }}</dd>
        </template>
        <template v-if="counts">
          <dt>{{ ui('Items', '项目') }}</dt>
          <dd>{{ counts }}</dd>
        </template>
        <template v-if="row.progress.stage">
          <dt>{{ ui('Stage', '阶段') }}</dt>
          <dd>{{ row.progress.stage }}</dd>
        </template>
        <template v-if="row.progress.current">
          <dt>{{ ui('Current', '当前') }}</dt>
          <dd>{{ row.progress.current }}</dd>
        </template>
      </dl>
      <ol v-if="row.children.length" class="activity-log activity-children">
        <ActivityRow
          v-for="child in row.children"
          :key="child.id"
          :row="child"
          :lang="lang"
          :ui="ui"
          :now="child.status === 'running' ? now : undefined"
        />
      </ol>
    </div>
  </li>
</template>
