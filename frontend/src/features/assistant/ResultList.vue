<script setup lang="ts" generic="T">
import { computed, ref, watch } from 'vue'
import { useStudio } from '../../stores/studio'
import { MarkdownInline } from './markdown'

const props = defineProps<{ items: T[]; size?: number; current?: number }>()
const studio = useStudio()
const pageSize = computed(() => props.size ?? 8)
const start = ref(0)
const end = computed(() => Math.min(props.items.length, start.value + pageSize.value))
watch(
  () => props.current,
  (i) => {
    if (i !== undefined) start.value = Math.floor(Math.max(0, i) / pageSize.value) * pageSize.value
  },
  { immediate: true },
)
</script>

<template>
  <div v-if="items.length > pageSize" class="result-pages">
    <button class="link" :disabled="!start" @click="start -= pageSize">
      {{ studio.lang === 'zh' ? '上一页' : 'Previous' }}
    </button>
    <span aria-live="polite">{{ start + 1 }}–{{ end }} / {{ items.length }}</span>
    <button class="link" :disabled="end === items.length" @click="start += pageSize">
      {{ studio.lang === 'zh' ? '下一页' : 'Next' }}
    </button>
  </div>
  <slot :rows="items.slice(start, end)">
    <ul>
      <!-- Rows are text from the same replies as the prose around them: the same inline Markdown. -->
      <li v-for="(item, i) in items.slice(start, end)" :key="start + i">
        <MarkdownInline v-if="typeof item === 'string'" :text="item" />
        <template v-else>{{ item }}</template>
      </li>
    </ul>
  </slot>
</template>

<style scoped>
.result-pages {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  font-size: 12px;
  color: var(--label2);
  font-variant-numeric: tabular-nums;
  padding: 5px 0;
}
</style>
