<script setup lang="ts">
import { computed } from 'vue'
import { useStudio } from '../../stores/studio'
import type { EditSubject, MixChange } from './protocol'
import ResultList from './ResultList.vue'

const props = defineProps<{ items: EditSubject[] }>()
const studio = useStudio()
const ui = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
const removals = computed(() => props.items.filter((s) => s.change === 'removed').length)
const heading = computed(() => {
  const n = props.items.length
  const removed = removals.value
  if (removed) return ui(`${n} affected · ${removed} removed`, `涉及 ${n} 项 · 移除 ${removed} 项`)
  return ui(`${n} affected items`, `涉及 ${n} 项`)
})

function describe(s: EditSubject) {
  const type = {
    project: ui('Project', '项目'),
    track: ui('Track', '音轨'),
    clip: ui('Clip', '片段'),
    book: ui('Book', '书籍'),
    chapter: s.id === 'new' ? ui('Chapter', '章节') : ui(`Chapter ${s.id}`, `第 ${s.id} 章`),
    line: ui(`Line ${s.id}`, `第 ${s.id} 行`),
  }[s.kind]
  const parts = []
  if (s.chapter && s.kind !== 'chapter') parts.push(ui(`Ch. ${s.chapter}`, `第 ${s.chapter} 章`))
  parts.push(type)
  if (s.kind === 'track' || s.kind === 'clip') parts.push(s.label === s.id ? s.id : `${s.label} (${s.id})`)
  else if (s.label && s.label !== s.id) parts.push(s.label)
  if (s.start_s != null && s.end_s != null)
    parts.push(`${+s.start_s.toFixed(3)}–${+s.end_s.toFixed(3)} ${ui('s', '秒')}`)
  if (s.from_position != null && s.position != null) parts.push(`#${s.from_position} → #${s.position}`)
  return parts.join(' · ')
}

function describeControl(change: MixChange) {
  const label = {
    gain_db: ui('Level', '音量'),
    pan: ui('Pan', '声像'),
    mute: ui('Mute', '静音'),
    solo: ui('Solo', '独奏'),
  }[change.field]
  if (!label) return ui('Setting changed', '设置已更改')
  const value = (v: number | boolean) => {
    if (typeof v === 'boolean') return v ? ui('On', '开') : ui('Off', '关')
    return String(v)
  }
  const from = change.from === undefined ? '' : value(change.from) + ' → '
  const unit = change.field === 'gain_db' ? ' dB' : ''
  return label + ' ' + from + value(change.to) + unit
}

function change(s: EditSubject) {
  if (s.within) return ui('Anything in', '其中任意内容')
  if (s.change === 'removed') return ui('Remove', '移除')
  if (s.change === 'added') return ui('Add', '添加')
  if (s.change === 'reordered') return ui('Reorder', '调整顺序')
  return ui('Edit', '修改')
}
</script>

<template>
  <section class="edit-scope" :aria-label="ui('Affected items', '涉及的项目')">
    <component :is="items.length > 1 ? 'details' : 'div'">
      <summary v-if="items.length > 1" :class="{ removal: removals }">{{ heading }}</summary>
      <ResultList :items="items" :size="6">
        <template #default="{ rows }">
          <div v-for="item in rows" :key="[item.chapter, item.kind, item.id].join('/')" class="subject">
            <span :class="{ removal: item.change === 'removed' }">{{ change(item) }}</span>
            <span>
              {{ describe(item) }}
              <span v-if="item.controls?.length" class="mix-values">{{
                item.controls.map(describeControl).join(' · ')
              }}</span>
            </span>
          </div>
        </template>
      </ResultList>
    </component>
  </section>
</template>

<style scoped>
.edit-scope {
  padding: 8px 10px;
  border-radius: 9px;
  background: var(--sel);
  font-size: 12px;
  line-height: 1.45;
  font-variant-numeric: tabular-nums;
}
summary,
.subject > :first-child {
  color: var(--accent-text);
  font-weight: 600;
}
summary {
  cursor: pointer;
}
.subject {
  display: flex;
  gap: 8px;
}
.subject > :first-child {
  flex: none;
}
.subject > :last-child {
  min-width: 0;
  overflow-wrap: anywhere;
}
.mix-values {
  display: block;
  font-weight: 500;
}
details .subject {
  padding: 6px 0 1px;
}
.edit-scope .removal {
  color: var(--red);
}
</style>
