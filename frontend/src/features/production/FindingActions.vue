<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { ArrowRight, EyeOff, RefreshCw, Sparkles, Wand2 } from '@lucide/vue'
import { type Row } from '../chapters/chapterReview'
import { ui } from '../chapters/review'
import { editor, lineControls } from '../../api/editor'
import { guidance, previewable, previewTitle, repairKind } from './findings'
import { ask, ignore, ignoring, preview, valid, changed } from './repairs'
import { production } from './workspace'

const props = defineProps<{ row: Row; inline?: boolean; notes?: boolean; busy?: boolean }>()
const emit = defineEmits<{ pause: []; notes: [] }>()
const error = ref('')
const available = computed(() => previewable(props.row))
const kind = computed(() => repairKind(props.row.issues))
const voice = computed(() => kind.value === 'voice' || kind.value === 'cast')
const words = computed(() => kind.value === 'words' || kind.value === 'variant')
const manualLabel = computed(() => {
  if (!props.inline) return ui('Inspect line', '查看本句')
  if (voice.value) return ui('Check voice assignment', '检查音色分配')
  if (words.value && props.notes) return ui('Pronunciation notes', '发音笔记')
  if (kind.value === 'level' || (words.value && !props.notes) || kind.value === 'duplicate')
    return ui('Edit recording', '编辑录音')
  if (kind.value === 'signal') return ui('Inspect recording', '查看录音')
  return ui('Edit direction', '调整表演指导')
})
watch(
  () => props.row,
  () => {
    error.value = ''
  },
)
async function act(mode: 'preview' | 'ignore' | 'assistant' | 'manual') {
  emit('pause')
  error.value = ''
  const row = props.row
  try {
    if (mode === 'preview') return preview([row])
    if (mode === 'ignore') return await ignore(row)
    if (mode === 'assistant') return ask(row)
    const source = production.source()
    if (!source || !valid(source, [row])) throw changed()
    if (!props.inline) return source.select(row.index, false)
    if (editor.selected() !== row.index) throw changed()
    if (words.value && props.notes) return emit('notes')
    if (kind.value === 'level' || words.value || kind.value === 'duplicate')
      return lineControls.edit(row.index)
    document.getElementById('direct-line-tab')?.click()
    await nextTick()
    if (editor.selected() !== row.index || !valid(source, [row])) return
    const field = document.querySelector<HTMLElement>(
      voice.value
        ? '#insp select[onchange^="setVoice"]'
        : kind.value === 'signal'
          ? '#insp button[onclick^="openEdit"]'
          : '#insp textarea, #insp select[onchange^="setMood("]',
    )
    field?.focus()
    field?.scrollIntoView({ block: 'nearest' })
  } catch (e) {
    error.value =
      e instanceof Error && !(e instanceof TypeError)
        ? e.message
        : ui('Could not save the review decision.', '未能保存复听决定。')
  }
}
</script>
<template>
  <div class="finding-actions" :class="{ inline }">
    <p v-if="!available && !row.ignored && (inline || row.locked)" class="reason">{{ guidance(row) }}</p>
    <template v-if="!row.ignored">
      <button
        v-if="available"
        type="button"
        class="repair"
        :data-finding-index="row.index"
        data-prepare
        :disabled="busy || !!ignoring"
        @click="act('preview')"
      >
        <Wand2 :size="13" />{{ previewTitle(row) }}
      </button>
      <button
        v-if="!row.locked || !inline"
        type="button"
        data-manual
        :disabled="busy"
        @click="act('manual')"
      >
        {{ manualLabel }}<ArrowRight :size="13" />
      </button>
      <button type="button" data-ask-finding :disabled="busy" @click="act('assistant')">
        <Sparkles :size="13" />{{ ui('Ask AI Kakapo', '询问 AI Kakapo') }}
      </button>
    </template>
    <button
      v-if="row.revision && !row.locked"
      type="button"
      :data-finding-index="row.index"
      :data-reopen="row.ignored ? '' : undefined"
      data-ignore
      :disabled="busy || !!ignoring"
      @click="act('ignore')"
    >
      <span v-if="ignoring === row" class="spin"></span>
      <RefreshCw v-else-if="row.ignored" :size="13" /><EyeOff v-else :size="13" />
      {{ row.ignored ? ui('Reopen', '重新打开') : ui('Ignore', '忽略') }}
    </button>
    <p v-if="error" role="alert">{{ error }}</p>
  </div>
</template>
<style scoped>
.finding-actions {
  display: flex;
  gap: 4px;
  align-items: center;
  flex-wrap: wrap;
  font-size: 12px;
}
.finding-actions button {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  background: transparent;
  border: none;
  color: var(--label2);
  padding: 6px 7px;
  font-size: inherit;
  min-height: 28px;
  border-radius: 7px;
}
.finding-actions button:hover {
  background: var(--hover);
  color: var(--label);
}
.finding-actions .repair {
  color: var(--accent-text);
  background: var(--sel);
  font-weight: 550;
}
.finding-actions button:disabled {
  opacity: 0.52;
}
.inline {
  padding-bottom: 8px;
  border-bottom: 1px solid var(--sep);
}
.inline button {
  background: var(--fill);
}
p {
  margin: 0 0 4px;
  line-height: 1.5;
  width: 100%;
  color: var(--label2);
}
[role='alert'] {
  color: var(--red);
}
</style>
