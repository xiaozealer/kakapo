<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { ChevronLeft, ChevronRight, Volume2 } from '@lucide/vue'
import { useStudio } from '../../stores/studio'
import { seconds } from '../timeline/transcript'
import { passageGroups, passageList, type Finding, type Row } from './recordingReview'
const props = defineProps<{ row: Row; issue: Finding; disabled: boolean }>()
const position = defineModel<number>({ required: true })
const pageSize = 24
const page = ref(0)
const studio = useStudio()
const ui = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
const passages = computed(() => passageList(props.row, props.issue))
const pages = computed(() => Math.ceil(passages.value.length / pageSize))
const list = ref<HTMLElement>()
const visible = computed(() =>
  passageGroups(passages.value.slice(page.value * pageSize, (page.value + 1) * pageSize)),
)
const clock = (start: number) => seconds(props.row.start + start - props.row.from)
watch(
  position,
  async (index, previous) => {
    page.value = Math.floor(index / pageSize)
    if (previous == null) return
    await nextTick()
    list.value?.querySelector('[data-passage="' + index + '"]')?.scrollIntoView({ block: 'nearest' })
  },
  { immediate: true },
)
</script>
<template>
  <section ref="list" class="turns" :aria-label="ui('Affected passages', '涉及的片段')">
    <div class="passage-head">
      <strong>{{ ui('Affected passages', '涉及的片段') }} · {{ passages.length }}</strong>
      <template v-if="pages > 1">
        <button class="ib" :disabled="!page" :aria-label="ui('Previous page', '上一页')" @click="page--">
          <ChevronLeft :size="15" />
        </button>
        {{ page + 1 }} / {{ pages }}
        <button
          class="ib"
          :disabled="page + 1 >= pages"
          :aria-label="ui('Next page', '下一页')"
          @click="page++"
        >
          <ChevronRight :size="15" />
        </button>
      </template>
    </div>
    <div v-for="group in visible" :key="group[0].index" :class="{ phrase: group.length > 1 }">
      <span v-if="group.length > 1" class="text">{{ group[0].text }}</span>
      <button
        class="passage"
        v-for="p in group"
        :key="p.index"
        :data-passage="p.index"
        :aria-label="group.length > 1 ? clock(p.start) + ' · ' + p.text : undefined"
        :aria-pressed="position === p.index"
        :disabled="disabled"
        @click="position = p.index"
      >
        <time>{{ clock(p.start) }}</time>
        <span v-if="group.length === 1">{{ p.text || ui('Passage ', '语音片段 ') + (p.index + 1) }}</span>
        <time>{{ p.duration.toFixed(1) }} s</time>
        <Volume2 v-if="position === p.index" :size="14" />
      </button>
    </div>
  </section>
</template>
<style scoped>
.turns {
  margin-top: 20px;
}
.passage-head {
  display: flex;
  align-items: center;
  gap: 5px;
  color: var(--label2);
  font-size: 12px;
  margin: 0 7px 6px;
}
.passage-head strong {
  color: var(--label);
  font-weight: 560;
  margin-right: auto;
}
.phrase {
  display: flex;
  gap: 7px;
  flex-wrap: wrap;
  padding: 10px 8px;
  border-bottom: 1px solid var(--sep);
}
.phrase .text {
  width: 100%;
  line-height: 1.4;
}
.phrase .passage {
  border-radius: 7px;
  background: var(--fill);
  border: 0;
  width: auto;
  min-height: 32px;
  display: inline-flex;
  padding: 6px 9px;
}
.phrase time:first-child {
  font-weight: 560;
  color: var(--label);
}
.phrase .passage[aria-pressed='true'] time {
  color: var(--accent-text);
}
.passage {
  width: 100%;
  min-height: 44px;
  display: grid;
  grid-template-columns: 56px minmax(0, 1fr) auto 14px;
  gap: 9px;
  align-items: center;
  padding: 10px 8px;
  border: none;
  border-bottom: 1px solid var(--sep);
  background: transparent;
  text-align: left;
}
.passage span {
  display: -webkit-box;
  overflow: hidden;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}
.passage time {
  font-size: 12px;
  color: var(--label2);
  font-variant-numeric: tabular-nums;
}
.passage[aria-pressed='true'] {
  background: var(--sel);
  color: var(--accent-text);
  border-radius: 8px;
  border-bottom-color: transparent;
}
.passage:hover:not([aria-pressed='true']) {
  background: var(--hover);
}
@media (pointer: coarse) {
  .phrase .passage {
    min-height: 44px;
  }
  .passage-head button {
    min-height: 42px;
    width: 42px;
  }
}
</style>
