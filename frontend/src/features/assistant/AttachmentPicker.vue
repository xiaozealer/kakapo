<script setup lang="ts">
import { ref, computed, nextTick, onBeforeUnmount, onMounted } from 'vue'
import { AudioLines, ArrowLeft, Plus, Mic, FolderOpen, ChevronRight, Scissors } from '@lucide/vue'
import { accept, listVoices, type Translate } from './attachments'
import type { Context } from './protocol'

const props = defineProps<{ ui: Translate; context: Context; item: string }>()
const emit = defineEmits<{
  files: [files: FileList | null]
  pin: [context: Context, label: string]
  voice: []
}>()
const panel = ref<HTMLElement>()
const button = ref<HTMLButtonElement>()
const picker = ref<HTMLInputElement>()
const search = ref<HTMLInputElement>()
const mode = ref<'add' | 'voices'>()
const query = ref('')
const choices = ref<string[]>()
const failed = ref(false)
const matches = computed(() =>
  choices.value?.filter((v) => v.toLocaleLowerCase().includes(query.value.trim().toLocaleLowerCase())),
)
const label = computed(() => props.ui('Add references', '添加参考资料'))
let request: AbortController | undefined

function hide() {
  request?.abort()
  mode.value = undefined
}
function escape() {
  hide()
  button.value?.focus()
}
function outside(e: Event) {
  if (mode.value && e.target instanceof Node && !panel.value?.contains(e.target)) hide()
}
onMounted(() => {
  document.addEventListener('pointerdown', outside)
  document.addEventListener('focusin', outside)
})
onBeforeUnmount(() => {
  hide()
  document.removeEventListener('pointerdown', outside)
  document.removeEventListener('focusin', outside)
})
function chooseFiles() {
  hide()
  picker.value?.click()
}
function selected() {
  if (picker.value) {
    emit('files', picker.value.files)
    picker.value.value = ''
  }
}
function voiceReference() {
  hide()
  emit('voice')
}
function pin(voice?: string) {
  emit(
    'pin',
    voice ? { workspace: 'voices', lang: props.context.lang, voice } : props.context,
    voice || props.item,
  )
  hide()
}
async function voices() {
  mode.value = 'voices'
  query.value = ''
  choices.value = undefined
  failed.value = false
  nextTick(() => search.value?.focus())
  request?.abort()
  const current = new AbortController()
  request = current
  try {
    const found = await listVoices(current.signal)
    if (!current.signal.aborted) choices.value = found
  } catch {
    if (!current.signal.aborted) failed.value = true
  }
}
</script>

<template>
  <div ref="panel" class="attach-picker" :data-expanded="!!mode" @keydown.esc.stop.prevent="escape">
    <input ref="picker" type="file" :accept="accept" multiple hidden @change="selected" />
    <button
      ref="button"
      class="ib add-reference"
      type="button"
      :title="label"
      :aria-label="label"
      :aria-expanded="!!mode"
      @click="mode = mode ? undefined : 'add'"
    >
      <Plus :size="17" />
    </button>
    <section v-if="mode" class="reference-popup" :aria-label="label">
      <template v-if="mode === 'add'">
        <button type="button" @click="chooseFiles">
          <FolderOpen :size="16" /><span
            >{{ ui('Choose files…', '选择文件…')
            }}<small>{{ ui('Audio, video, text or subtitles', '音频、视频、文本或字幕') }}</small></span
          >
        </button>
        <button v-if="context.clip || context.line" type="button" @click="pin()">
          <AudioLines :size="16" /><span>
            {{
              context.line
                ? ui('Attach selected line', '附加当前句')
                : context.rangeStart != null
                  ? ui('Attach selected range', '附加选中范围')
                  : ui('Attach selected clip', '附加选中片段')
            }}
            <small :title="item">{{ item }}</small>
          </span>
        </button>
        <button type="button" @click="voices">
          <Mic :size="16" /><span>{{ ui('Voice bank', '声音库') }}</span
          ><ChevronRight :size="14" />
        </button>
        <button type="button" @click="voiceReference">
          <Scissors :size="16" /><span
            >{{ ui('Voice reference…', '声音参考…')
            }}<small>{{
              ui('Choose and trim a recording of a voice', '选择并截取一段声音录音')
            }}</small></span
          >
        </button>
        <small class="hint">{{
          ui(
            'References stay in this chat. Your selection is still the edit target.',
            '参考资料仅用于当前对话，编辑目标仍为当前选区。',
          )
        }}</small>
      </template>
      <template v-else>
        <button type="button" @click="mode = 'add'">
          <ArrowLeft :size="15" />{{ ui('Voice bank', '声音库') }}
        </button>
        <input
          ref="search"
          type="search"
          class="field"
          :aria-label="ui('Search voices', '搜索声音')"
          :placeholder="ui('Search voices', '搜索声音')"
          v-model="query"
          @keydown.enter.prevent
        />
        <button v-if="failed" type="button" @click="voices">
          {{ ui('Could not load voices. Retry', '无法加载声音，请重试') }}
        </button>
        <small v-else-if="!matches" class="hint" role="status">{{
          ui('Loading voices…', '正在加载声音…')
        }}</small>
        <div v-else class="voice-list">
          <small class="hint" v-if="!matches.length">{{ ui('No voices found', '未找到声音') }}</small>
          <button v-for="voice in matches" type="button" :key="voice" @click="pin(voice)">
            <Mic :size="14" />{{ voice }}
          </button>
        </div>
      </template>
    </section>
  </div>
</template>

<style scoped>
.attach-picker {
  position: relative;
  flex: none;
}
.add-reference {
  width: 29px;
  height: 29px;
  background: var(--fill2);
  border-radius: 50%;
  color: var(--label);
}
.add-reference[aria-expanded='true'] {
  color: var(--accent);
  background: var(--sel);
}
.reference-popup {
  position: absolute;
  bottom: calc(100% + 7px);
  left: -6px;
  z-index: 5;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px;
  width: min(264px, calc(100vw - 56px));
  max-height: min(47vh, 342px);
  overflow: auto;
  color: var(--label);
  font-size: 13px;
  border-radius: 13px;
  border: 1px solid var(--sep);
  background: var(--win);
  box-shadow: 0 8px 28px #0002;
}
.reference-popup button {
  display: flex;
  align-items: center;
  gap: 9px;
  background: transparent;
  color: inherit;
  text-align: start;
  width: 100%;
  padding: 8px;
  border: 0;
  border-radius: 7px;
  box-shadow: none;
  font: inherit;
  line-height: 1.35;
  flex: none;
  height: auto;
  white-space: normal;
}
.reference-popup button:hover {
  background: var(--sel);
}
.reference-popup span {
  min-width: 0;
  flex: 1;
}
.reference-popup svg {
  flex: none;
  color: var(--accent);
}
.reference-popup small {
  display: block;
  font-size: 11px;
  color: var(--label2);
}
.reference-popup span small {
  white-space: nowrap;
  text-overflow: ellipsis;
  overflow: hidden;
  margin-top: 2px;
}
.hint {
  padding: 6px 8px;
}
.voice-list {
  overflow: auto;
  min-height: 0;
}
.reference-popup input {
  width: calc(100% - 8px);
  margin: 2px 4px 5px;
  flex: none;
}
</style>
