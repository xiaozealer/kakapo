<script setup lang="ts">
import {
  AudioLines,
  Ear,
  Flag,
  Languages,
  Pause,
  Play,
  RotateCw,
  SlidersHorizontal,
  Sparkles,
  Square,
} from '@lucide/vue'
import { lineControls as controls, type LineActionProps } from '../../api/editor'
import { messages } from '../../locales/messages'
import { computed } from 'vue'
import { findingTime } from './findingTime'
import { issueName } from './review'
import { category } from './chapterReview'
import { rowFlags, same } from '../production/inbox'
import { lineTimes, production } from '../production/workspace'

const props = defineProps<LineActionProps>()
const labels = computed(() => messages[props.lang])
const flag = computed(() => (props.ready && !props.busy ? rowFlags.value.get(props.index) : undefined))
const position = computed(() => flag.value && findingTime(flag.value))
const variant = computed(() => flag.value && category(flag.value.row) === 'wording')
const time = computed(() => {
  const entry = lineTimes.value?.[props.index]
  if (!entry || !props.ready || props.busy) return ''
  const t = Math.floor(entry.start_s)
  return (
    Math.floor(t / 60)
      .toString()
      .padStart(2, '0') +
    ':' +
    String(t % 60).padStart(2, '0')
  )
})
function inspect() {
  const source = production.source()
  if (source && same(source.lines[props.index], flag.value?.source)) source.select(props.index, false)
}
const label = (key: string) => controls.label(key, props.index)
const generateLabel = () =>
  props.busy
    ? label('Stop generating line {n}')
    : props.ready
      ? label('Regenerate line {n}')
      : labels.value.generateLine.replace('{n}', String(props.index + 1))
</script>
<template>
  <button
    v-if="flag"
    class="line-flag"
    :class="{ variant }"
    :aria-label="[issueName(flag.row.issues![0].code), position?.label].filter(Boolean).join(' · ')"
    :data-at="position?.stamp"
    data-act="review"
    :title="
      [production.advice(flag.row.issues![0].code, flag.row.closer_voice), position?.label].join(' · ')
    "
    @click="inspect"
  >
    <Languages v-if="variant" :size="13" /><Flag v-else :size="13" /><span>{{
      issueName(flag.row.issues![0].code)
    }}</span>
  </button>
  <span
    v-else-if="time"
    class="line-clock"
    :title="props.lang === 'zh' ? '时间线位置' : 'Timeline position'"
    >{{ time }}</span
  >
  <button
    v-if="orig"
    class="ib"
    data-act="orig"
    :title="labels.original"
    :aria-label="label('Original recording of line {n}')"
    :data-src="orig"
    @click="controls.original(orig, index)"
  >
    <Ear :size="15" />
  </button>
  <button
    class="ib"
    data-act="direct"
    :title="labels.direct"
    :aria-label="label('Direct line {n}')"
    :disabled="busy || directing"
    @click="controls.direct(index)"
  >
    <span v-if="directing" class="spin"></span><Sparkles v-else :size="15" />
  </button>
  <button
    class="ib"
    data-act="gen"
    :class="{ stop: busy }"
    :title="busy ? labels.stop : ready ? labels.regen : labels.generate"
    :aria-label="generateLabel()"
    @click="busy ? controls.cancel() : controls.generate(index)"
  >
    <Square v-if="busy" :size="12" fill="currentColor" /><RotateCw
      v-else-if="ready"
      :size="15"
    /><AudioLines v-else :size="16" />
  </button>
  <button
    class="ib"
    data-act="edit"
    :class="{ on: edited }"
    :title="editLabel ? labels.edit + ' · ' + editLabel : labels.edit"
    :aria-label="label('Edit the recording of line {n}')"
    :disabled="busy"
    @click="controls.edit(index)"
  >
    <SlidersHorizontal :size="15" />
  </button>
  <button
    class="ib play"
    data-act="play"
    :class="{ on: playing }"
    :aria-label="label(playing ? 'Pause line {n}' : 'Play line {n}')"
    :title="(playing ? labels.pause : labels.play) + (lang === 'zh' ? ' (空格)' : ' (Space)')"
    :disabled="busy"
    @click="controls.play(index)"
  >
    <Pause v-if="playing" :size="13" fill="currentColor" /><Play v-else :size="13" fill="currentColor" />
  </button>
</template>

<style scoped>
.line-flag[data-at]:after {
  content: attr(data-at);
  font-size: 11px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
@container (max-width:500px) {
  .line-flag[data-at]:after {
    display: none;
  }
}
</style>
