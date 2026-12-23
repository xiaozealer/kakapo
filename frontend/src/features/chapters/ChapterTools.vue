<script setup lang="ts">
import { Search, ChevronUp, ChevronDown, CircleDashed, SlidersHorizontal } from '@lucide/vue'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useStudio } from '../../stores/studio'
import { editor } from '../../api/editor'
import ScriptFindings from './ScriptFindings.vue'
import { overview, adjacent } from './navigation'
const { t } = useI18n()
const studio = useStudio(),
  query = ref('')
const rows = computed(() => studio.chapter.rows)
const inline = defineModel<boolean>('inline', { default: false })
const controlsLabel = computed(() =>
  studio.lang === 'zh' ? '逐句显示声音和表演设置' : 'Show voice and direction controls on recorded lines',
)
const stats = computed(() => overview(rows.value, query.value))
const current = computed(() => stats.value.matches.indexOf(studio.selected) + 1)
watch(
  () => studio.chapter.key,
  () => (query.value = ''),
)
function jump(list: number[], back = false, focus = false) {
  const target = adjacent(list, studio.selected, back)
  if (target !== undefined) editor.jump(target, focus)
}
</script>
<template>
  <div v-if="rows.length" class="navigation">
    <div class="summary">
      <span
        class="meter"
        :style="{
          background:
            'conic-gradient(var(--accent) ' + (100 * stats.ready) / rows.length + '%,var(--fill2) 0)',
        }"
      ></span>
      {{ t('generated', { done: stats.ready, total: rows.length }) }}
    </div>
    <button
      v-if="stats.missing.length"
      class="jump"
      data-studio-command="next_missing_line"
      :title="t('missing')"
      :aria-label="t('missing')"
      @click="jump(stats.missing, false, true)"
    >
      <CircleDashed :size="14" /><span>{{ t('missing') }}</span>
    </button>
    <ScriptFindings :alerts="stats.review" />
    <div class="find">
      <Search :size="14" /><input
        type="search"
        v-model="query"
        :placeholder="t('find')"
        :aria-label="t('find')"
        @keydown.enter.prevent="jump(stats.matches, $event.shiftKey)"
        @keydown.esc="query = ''"
      />
      <template v-if="query.trim()">
        <span aria-live="polite">{{ current }}/{{ stats.matches.length }}</span>
        <button
          class="ib sm"
          :aria-label="t('prev')"
          :disabled="!stats.matches.length"
          @click="jump(stats.matches, true)"
        >
          <ChevronUp :size="14" />
        </button>
        <button
          class="ib sm"
          :aria-label="t('next')"
          :disabled="!stats.matches.length"
          @click="jump(stats.matches)"
        >
          <ChevronDown :size="14" />
        </button>
      </template>
    </div>
    <button
      v-if="stats.ready"
      class="ib style-toggle"
      data-inline
      data-studio-command="toggle_inline_controls"
      :title="controlsLabel"
      :aria-label="controlsLabel"
      :aria-pressed="inline"
      @click="inline = !inline"
    >
      <SlidersHorizontal :size="15" />
    </button>
  </div>
</template>
<style scoped>
.navigation,
.summary,
.jump,
.find {
  display: flex;
  align-items: center;
  gap: 7px;
}
.navigation {
  min-height: 45px;
  gap: 12px;
  padding: 7px 20px;
  border-bottom: 1px solid var(--sep);
  background: var(--win);
  font-size: 12px;
  flex-wrap: wrap;
}
.summary {
  font-weight: 550;
}
.find {
  font-variant-numeric: tabular-nums;
  color: var(--label2);
}
.meter {
  width: 15px;
  height: 15px;
  border-radius: 50%;
  display: grid;
  place-items: center;
}
.meter:after {
  content: '';
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: var(--win);
}
.jump {
  border: none;
  color: var(--accent-text);
  background: none;
  padding: 5px;
  border-radius: 6px;
}
.jump:hover {
  background: var(--fill);
}
.find {
  background: var(--fill);
  border-radius: 8px;
  margin-left: auto;
  padding: 0 6px 0 9px;
  gap: 3px;
  height: 29px;
  max-width: 230px;
}
.find input {
  min-width: 60px;
  width: 140px;
  background: none;
  border: none;
  box-shadow: none;
}
.find:focus-within {
  box-shadow: var(--ring);
}
.style-toggle[aria-pressed='true'] {
  color: var(--accent-text);
  background: var(--sel);
}
@container (max-width:670px) {
  .jump span {
    display: none;
  }
  .navigation {
    gap: 5px;
    padding-inline: 10px;
  }
  .find input {
    width: 98px;
  }
}
</style>
