<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef } from 'vue'
import { AudioLines, Music2 } from '@lucide/vue'
import { useStudio } from '../../stores/studio'
import { production } from './workspace'
import { initialPassage, passage, sceneRequest, type Selection } from './sceneCopy'

const props = defineProps<{ address: string }>()
const emit = defineEmits<{ created: [id: string] }>()
const studio = useStudio()
const ui = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
const dialog = ref<HTMLDialogElement>()
const data = shallowRef<Selection>()
const first = ref(0),
  last = ref(0),
  spatial = ref(false)
const writing = ref(false)
const error = ref('')
let load: AbortController | undefined
const current = computed(() => passage(data.value?.lines || [], first.value, last.value))
const rows = computed(() => data.value?.lines.slice(first.value, last.value + 1) || [])
const help = computed(() => {
  switch (current.value.error) {
    case 'count':
      return ui('Choose 1 to 32 consecutive lines.', '请选择连续的 1 至 32 句台词。')
    case 'duration':
      return ui('Choose a passage between 2 and 90 seconds.', '请选择 2 至 90 秒的片段。')
    case 'audio':
      return ui('Every selected line needs a recording.', '请先为选中的每一句生成录音。')
  }
  return ''
})
function close() {
  if (writing.value) return
  load?.abort()
  dialog.value?.close()
  data.value = undefined
}
onBeforeUnmount(() => {
  if (!writing.value) load?.abort()
})

async function open() {
  load?.abort()
  const run = (load = new AbortController())
  error.value = ''
  data.value = undefined
  spatial.value = false
  production.stop()
  if (!dialog.value?.open) dialog.value?.showModal()
  try {
    const saved = await production.sceneSource()
    if (run.signal.aborted) return
    if (saved?.url !== props.address) {
      close()
      return
    }
    const choice = await sceneRequest<Selection>(saved.url, run.signal)
    if (run.signal.aborted) return
    data.value = choice
    const [start, end] = initialPassage(choice.lines, studio.selected)
    first.value = start
    last.value = end
  } catch (e) {
    if (!run.signal.aborted) error.value = (e as Error).message
  }
}

function startAt() {
  if (!data.value) return
  if (last.value < first.value || last.value - first.value >= 32)
    last.value = initialPassage(data.value.lines, first.value)[1]
}
async function create() {
  const choice = data.value
  if (!choice || !load || writing.value || help.value || error.value) return
  const selection = {
    revision: choice.revision,
    first: choice.lines[first.value].id,
    last: choice.lines[last.value].id,
    spatial: spatial.value,
  }
  writing.value = true
  try {
    const result = await sceneRequest<{ project: string }>(props.address, load.signal, selection)
    dialog.value?.close()
    emit('created', result.project)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    writing.value = false
  }
}
</script>
<template>
  <button class="btn scene-copy" data-studio-command="open_scene_copy" aria-haspopup="dialog" @click="open">
    <Music2 :size="14" aria-hidden="true" />{{ ui('Create scene copy', '创建场景副本') }}
  </button>
  <dialog ref="dialog" aria-labelledby="scene-copy-title" @cancel.prevent="close">
    <div class="sh-head">
      <h2 id="scene-copy-title">{{ ui('Create scene copy', '创建场景副本') }}</h2>
      <p v-if="data">{{ data.title }}</p>
    </div>
    <div class="sh-body">
      <p>
        {{
          ui(
            'Open the selected voices in a new project to preview music and effects. This chapter and its existing mix stay unchanged.',
            '将所选人声复制到新工程，预听配乐与音效。原章节及其混音保持不变。',
          )
        }}
      </p>
      <template v-if="data">
        <div class="selection">
          <label
            >{{ ui('From line', '起始句') }}
            <select v-model="first" @change="startAt" :disabled="writing">
              <option v-for="(line, i) in data.lines" :key="line.id" :value="i">
                {{ i + 1 }} · {{ line.text.slice(0, 75) }}
              </option>
            </select>
          </label>
          <label
            >{{ ui('Through line', '结束句') }}
            <select v-model="last" :disabled="writing">
              <option
                v-for="(line, i) in data.lines.slice(first, first + 32)"
                :key="line.id"
                :value="first + i"
              >
                {{ first + i + 1 }} · {{ line.text.slice(0, 75) }}
              </option>
            </select>
          </label>
        </div>
        <div class="summary" v-if="!current.error">
          <AudioLines :size="16" aria-hidden="true" />
          <strong>{{ current.duration.toFixed(1) }} {{ ui('s', '秒') }}</strong> · {{ current.count }}
          {{ ui(current.count === 1 ? 'line' : 'lines', '句') }} · {{ current.speakers }}
          {{ ui(current.speakers === 1 ? 'speaker' : 'speakers', '位说话人') }}
        </div>
        <p v-else class="warning">{{ help }}</p>
        <div
          class="passage"
          v-if="rows.length"
          tabindex="0"
          :aria-label="ui('Selected passage', '所选片段')"
        >
          <div v-for="(row, i) in rows" :key="row.id">
            <span>{{ first + i + 1 }}</span>
            <b>{{ row.speaker === 'NARRATOR' ? ui('Narrator', '旁白') : row.speaker }}</b>
            <span>{{ row.text }}</span>
            <span class="time" :class="{ warning: !row.seconds }">{{
              row.seconds ? row.seconds.toFixed(1) + ui(' s', ' 秒') : ui('Missing', '缺少录音')
            }}</span>
          </div>
        </div>
        <label class="pan"
          ><input type="checkbox" v-model="spatial" :disabled="writing" />
          {{
            ui(
              'Place characters slightly left and right. Keep narration centered.',
              '人物略向左右分开，旁白居中。',
            )
          }}
        </label>
      </template>
      <p v-if="error" role="alert">{{ error }}</p>
      <p v-else-if="!data" role="status">{{ ui('Checking the chapter…', '正在检查章节…') }}</p>
    </div>
    <div class="sh-foot">
      <button class="btn" :disabled="writing" @click="close">{{ ui('Cancel', '取消') }}</button>
      <button class="btn" v-if="error" @click="open">{{ ui('Refresh', '刷新') }}</button>
      <button class="btn primary" v-else @click="create" :disabled="!data || !!help || writing">
        {{ writing ? ui('Creating…', '正在创建…') : ui('Create & open', '创建并打开') }}
      </button>
    </div>
  </dialog>
</template>
<style scoped>
.scene-copy {
  font-size: 12px;
  flex-shrink: 0;
}
dialog {
  width: min(590px, calc(100vw - 24px));
}
p {
  margin: 0;
  color: var(--label2);
  line-height: 1.5;
}
.sh-body {
  font-size: 13px;
}
.selection {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.selection label {
  font-weight: 500;
  display: grid;
  gap: 5px;
}
select {
  color: var(--label);
  width: 100%;
  min-height: 32px;
  text-overflow: ellipsis;
  padding: 4px 26px 4px 8px;
  border: 1px solid var(--sep);
  border-radius: 7px;
  appearance: none;
  background: var(--fill) var(--chev) no-repeat right 9px center/7px 11px;
}
select:focus-visible,
.passage:focus-visible {
  box-shadow: var(--ring);
}
.summary,
.pan {
  display: flex;
  align-items: center;
  gap: 7px;
}
.summary,
.time {
  font-variant-numeric: tabular-nums;
}
.pan input {
  flex-shrink: 0;
}
.passage {
  max-height: min(32vh, 262px);
  line-height: 1.47;
  overflow: auto;
  border: 1px solid var(--sep);
  border-radius: 9px;
}
.passage > div {
  display: grid;
  align-items: baseline;
  grid-template-columns: 2em minmax(3em, 17%) 1fr auto;
  gap: 9px;
  padding: 9px 10px;
  overflow-wrap: anywhere;
}
.passage > div + div {
  border-top: 1px solid var(--sep);
}
.passage b {
  font-weight: 520;
}
.passage span:first-child,
.time {
  color: var(--label2);
  font-size: 12px;
}
.warning,
.time.warning,
[role='alert'] {
  color: var(--danger, #c45b23);
}
@media (max-width: 480px) {
  .selection {
    grid-template-columns: 1fr;
  }
  .passage > div {
    grid-template-columns: 1.6em 1fr auto;
  }
  .passage b {
    display: none;
  }
}
</style>
