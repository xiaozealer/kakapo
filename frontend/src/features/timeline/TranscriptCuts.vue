<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import { ChevronLeft, ChevronRight, Play, Scissors, Square } from '@lucide/vue'
import { lang, tr } from '../../api/shared'
import {
  options,
  previousCuts,
  request,
  seconds,
  selection,
  visibleRows,
  wording,
  type Edit,
  type Hint,
  type Inspection,
  type Preview,
  type Source,
} from './transcript'

const props = defineProps<{ source: Source }>()
const emit = defineEmits<{ close: [] }>()
const ui = (en: string, zh: string) => (lang() === 'zh' ? zh : en)
const labels: Record<Hint, string> = {
  filler: ui('Filler', '语气词'),
  duplicate: ui('Repetition', '重复'),
  restart: ui('False start', '重复开头'),
  pause: ui('Long pause', '长停顿'),
}
const sheet = ref<HTMLDialogElement>()
const data = shallowRef<Inspection>()
const preview = shallowRef<Preview>()
const selected = ref(new Map<string, Edit>())
const hintsOnly = ref(false)
const chosenOnly = ref(false)
const query = ref('')
const anchor = ref<number>()
const list = ref<HTMLElement>()
const page = ref(0)
const pageSize = 50
const checked = ref(false)
const busy = ref('')
const error = ref('')
const playing = ref('')
const attention = computed(() => preview.value?.cuts.some((cut) => cut.attention))
const passages = computed(() => preview.value?.cuts.map((cut) => ({ ...cut, ...wording(cut) })))
const rows = computed(() => (data.value ? options(data.value) : []))
const filtered = computed(() => hintsOnly.value || chosenOnly.value || !!query.value.trim())
const matches = computed(() =>
  visibleRows(rows.value, selected.value, query.value, hintsOnly.value, chosenOnly.value),
)
const pages = computed(() => Math.max(1, Math.ceil(matches.value.length / pageSize)))
const visible = computed(() => matches.value.slice(page.value * pageSize, (page.value + 1) * pageSize))
watch([query, hintsOnly, chosenOnly], () => {
  page.value = 0
  anchor.value = undefined
  list.value?.scrollTo(0, 0)
})
watch(pages, (count) => {
  page.value = Math.min(page.value, count - 1)
})
watch(page, () => list.value?.scrollTo(0, 0))
const payload = () => ({
  revision: data.value?.revision,
  ...selection(selected.value),
  approval: preview.value?.approval,
})

let player: HTMLAudioElement | undefined
let blob: string | undefined
let session = 0
function stop() {
  session++
  player?.pause()
  player = undefined
  if (blob) URL.revokeObjectURL(blob)
  blob = undefined
  playing.value = ''
}
async function listen(id: string, start = 0, end = 0, index?: number) {
  const toggle = playing.value === id
  stop()
  if (toggle) return
  const current = session
  playing.value = id
  error.value = ''
  try {
    let url = props.source.audio
    if (index != null) {
      const result = await (await request(props.source, 'listen', { ...payload(), index })).blob()
      if (current !== session) return
      blob = URL.createObjectURL(result)
      url = blob
    }
    const audio = (player = new Audio(url))
    audio.onended = () => {
      if (current === session) stop()
    }
    audio.ontimeupdate = () => {
      if (current === session && end && audio.currentTime >= end) stop()
    }
    if (start > 0) audio.currentTime = start
    await audio.play()
  } catch (e) {
    if (current !== session) return
    stop()
    error.value = (e as Error).message
  }
}
function change() {
  stop()
  error.value = ''
  preview.value = undefined
  checked.value = false
}
function reuse() {
  if (!data.value?.previous || selected.value.size) return
  change()
  selected.value = previousCuts(data.value.previous)
  chosenOnly.value = true
  query.value = ''
  hintsOnly.value = false
}
function clearSelection() {
  change()
  selected.value.clear()
  anchor.value = undefined
  chosenOnly.value = false
}
function keep(ids: string[]) {
  const remaining = new Map(selected.value)
  for (const id of ids) remaining.delete(id)
  if (!remaining.size) clearSelection()
  else run('preview', remaining)
}
function select(row: (typeof rows.value)[number], kind: Edit, range = false) {
  const { id, index } = row
  if (range && !filtered.value && anchor.value != null && anchor.value !== index) {
    for (const r of rows.value.slice(Math.min(anchor.value, index), Math.max(anchor.value, index) + 1)) {
      selected.value.set(r.id, 'remove')
    }
  } else if (selected.value.get(id) === kind) selected.value.delete(id)
  else selected.value.set(id, kind)
  anchor.value = selected.value.get(id) === 'remove' ? index : undefined
  change()
}
async function run(action: 'inspect' | 'preview' | 'apply', candidate = selected.value) {
  if (busy.value) return
  stop()
  busy.value = action
  error.value = ''
  try {
    const params =
      action === 'preview'
        ? { revision: data.value?.revision, ...selection(candidate) }
        : { ...payload(), confirm: checked.value }
    const res = await request(props.source, action, params)
    if (action === 'inspect') data.value = await res.json()
    if (action === 'preview') {
      preview.value = await res.json()
      selected.value = candidate
      checked.value = false
      anchor.value = undefined
    }
    if (action === 'apply') {
      props.source.reload()
      sheet.value?.close()
    }
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = ''
  }
}
onMounted(() => {
  sheet.value?.showModal()
  run('inspect')
})
onUnmounted(stop)
</script>

<template>
  <dialog
    ref="sheet"
    aria-labelledby="cuts-title"
    @close="emit('close')"
    @cancel="busy === 'apply' && $event.preventDefault()"
  >
    <div class="sh-head">
      <h2 id="cuts-title">{{ preview ? ui('Review cuts', '试听剪辑') : tr('Edit transcript') }}</h2>
      <p class="title">{{ source.title }}</p>
      <p v-if="preview">
        {{ seconds(preview.before_s) }} → {{ seconds(preview.after_s) }} ·
        {{
          ui('Saving creates a new take and keeps the original.', '保存为新版本，原音频会保留在工程里。')
        }}
      </p>
      <p v-else>
        {{
          ui(
            'Choose what to remove. Play a timestamp to check the original.',
            '选择要剪掉的内容。点击时间可试听原音。',
          )
        }}
      </p>
      <p v-if="data?.ripple" class="warn">
        {{ ui('Later clips on this track will move earlier.', '此轨道中后面的片段会随之前移。') }}
      </p>
    </div>
    <div v-if="data && !preview" class="filters" :inert="!!busy">
      <input
        v-model="query"
        type="search"
        :aria-label="ui('Find text or speaker', '搜索文本或说话人')"
        :placeholder="ui('Find text or speaker', '搜索文本或说话人')"
      />
      <label><input type="checkbox" v-model="hintsOnly" /> {{ ui('Suggestions only', '只看建议') }}</label>
      <label
        ><input type="checkbox" v-model="chosenOnly" /> {{ ui('Selected', '已选') }} ·
        {{ selected.size }}</label
      >
      <button v-if="data.previous && !selected.size" class="btn" @click="reuse">
        {{ ui('Reuse previous cuts', '重新选择上次的剪辑') }}
      </button>
      <button v-if="selected.size" class="btn" @click="clearSelection">
        {{ ui('Clear selection', '清除选择') }}
      </button>
      <div class="paging" v-if="rows.length > pageSize">
        <span v-if="!filtered">{{
          ui('Shift-click to select a range.', '按住 Shift 点击可连续选择。')
        }}</span>
        <span v-else>{{ matches.length }} {{ ui('matches', '个匹配项') }}</span>
        <button class="btn" :aria-label="ui('Previous page', '上一页')" :disabled="!page" @click="page--">
          <ChevronLeft :size="14" />
        </button>
        {{ page + 1 }} / {{ pages }}
        <button
          class="btn"
          :aria-label="ui('Next page', '下一页')"
          :disabled="page + 1 >= pages"
          @click="page++"
        >
          <ChevronRight :size="14" />
        </button>
      </div>
    </div>
    <div v-if="data && !preview" ref="list" class="sh-body" :inert="!!busy">
      <div v-for="s in visible" :key="s.id" class="row" :class="{ chosen: selected.has(s.id) }">
        <button type="button" class="time" @click="listen(s.id, Math.max(0, s.start - 0.2), s.end + 0.15)">
          <Square v-if="playing === s.id" :size="12" /><Play v-else :size="12" />{{ seconds(s.start) }}
        </button>
        <div>
          <b v-if="s.speaker">{{ s.speaker }}</b> {{ s.text }}
          <div class="choices" v-if="s.interior || s.hints.length">
            <span v-for="kind in s.hints" :key="kind">{{ labels[kind] }}</span>
            <button
              v-if="s.hints.includes('pause')"
              class="btn"
              :aria-pressed="selected.get(s.id) === 'pauses'"
              @click="select(s, 'pauses')"
            >
              {{ ui('Shorten pause', '缩短停顿') }}
            </button>
            <button
              v-if="s.hints.includes('restart')"
              class="btn"
              :aria-pressed="selected.get(s.id) === 'restarts'"
              @click="select(s, 'restarts')"
            >
              {{ ui('Cut false start', '剪掉重复开头') }}
            </button>
            <button
              v-if="s.interior"
              class="btn"
              :aria-pressed="selected.get(s.id) === 'remove'"
              @click="select(s, 'remove', $event.shiftKey)"
            >
              {{ ui('Cut sentence', '剪掉整句') }}
            </button>
          </div>
        </div>
      </div>
      <p v-if="!visible.length">
        {{ ui('No matches. Try changing the filters.', '没有匹配项，请调整筛选条件。') }}
      </p>
    </div>
    <div v-if="preview" class="sh-body" :inert="!!busy">
      <div v-for="(cut, i) in passages" :key="cut.segments[0]" class="cut">
        <div class="num">
          {{ seconds(cut.start) }} – {{ seconds(cut.end) }} <span>→ {{ seconds(cut.join_s) }}</span>
        </div>
        <p v-if="!cut.text">{{ ui('Shorten pause', '缩短停顿') }}</p>
        <component v-else :is="cut.summary ? 'details' : 'div'">
          <summary v-if="cut.summary">
            {{ cut.summary }}
            <span v-if="cut.terms.length" class="terms">
              <mark v-for="term in cut.terms.slice(0, 8)" :key="term">{{ term }}</mark>
              <span v-if="cut.terms.length > 8">+{{ cut.terms.length - 8 }}</span>
            </span>
          </summary>
          <p>
            <template v-for="(part, n) in cut.parts" :key="n"
              ><mark v-if="part.mark">{{ part.value }}</mark
              ><template v-else>{{ part.value }}</template></template
            >
          </p>
        </component>
        <div class="choices">
          <button class="btn" @click="listen('before' + i, Math.max(0, cut.start - 3), cut.end + 3)">
            {{ playing === 'before' + i ? tr('Stop') : ui('Hear original', '试听原音') }}
          </button>
          <button class="btn" @click="listen('after' + i, 0, 0, i)">
            {{ playing === 'after' + i ? tr('Stop') : ui('Hear cut', '试听剪辑') }}
          </button>
          <button class="btn keep" @click="keep(cut.segments)">
            {{
              cut.kind === 'pause'
                ? ui('Keep pause', '保留停顿')
                : cut.kind === 'restart'
                  ? ui('Keep restart', '保留重复开头')
                  : ui('Keep passage', '保留这段')
            }}
          </button>
        </div>
      </div>
    </div>
    <label v-if="attention" class="agree"
      ><input type="checkbox" v-model="checked" :disabled="!!busy" />
      {{
        ui(
          'I checked that removing the highlighted words keeps the meaning.',
          '我已核对标出的内容，确认删去后不会改变原意。',
        )
      }}</label
    >
    <p class="error" v-if="error" role="alert">{{ error }}</p>
    <div class="sh-foot">
      <button v-if="preview" class="btn" :disabled="!!busy" @click="change">
        {{ ui('Back', '返回') }}
      </button>
      <button class="btn" :disabled="busy === 'apply'" @click="sheet?.close()">{{ tr('Cancel') }}</button>
      <button
        v-if="!preview"
        class="btn primary"
        :disabled="!!busy || !selected.size"
        @click="run('preview')"
      >
        <Scissors :size="13" />{{ tr('Preview') }}
      </button>
      <button
        v-else
        class="btn primary"
        :disabled="!!busy || (attention && !checked)"
        @click="run('apply')"
      >
        {{ ui('Save new take', '保存为新版本') }}
      </button>
    </div>
  </dialog>
</template>

<style scoped>
dialog {
  width: min(660px, calc(100vw - 24px));
}
.title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.filters,
.agree,
.error {
  padding: 10px 20px 4px;
  font-size: 12px;
}
.filters {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 14px;
  align-items: center;
  color: var(--label2);
}
.filters input[type='search'] {
  min-width: 140px;
  flex: 1;
}
.paging {
  display: flex;
  width: 100%;
  gap: 8px;
  align-items: center;
  font-variant-numeric: tabular-nums;
}
.paging span {
  margin-right: auto;
}
.filters label,
.agree {
  display: flex;
  align-items: center;
  gap: 6px;
}
.row,
.cut {
  padding: 10px 12px;
  border-radius: 10px;
  font-size: 13px;
  line-height: 1.5;
  background: var(--fill);
  overflow-wrap: anywhere;
}
.row {
  display: grid;
  grid-template-columns: 80px 1fr;
  gap: 8px;
  align-items: start;
}
.row.chosen {
  box-shadow: inset 0 0 0 1.5px var(--accent);
}
.time,
.choices {
  display: flex;
  align-items: center;
  gap: 6px;
}
.time {
  background: none;
  border: 0;
  cursor: pointer;
  appearance: none;
  color: var(--accent);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  padding: 2px 0;
}
.choices {
  flex-wrap: wrap;
  margin-top: 6px;
  font-size: 12px;
  color: var(--label2);
}
.choices button[aria-pressed='true'] {
  color: white;
  background: var(--accent);
}
.cut p {
  margin: 5px 0;
}
summary {
  cursor: pointer;
  margin: 5px 0;
}
summary::marker {
  color: var(--accent);
}
mark {
  background: rgba(245, 171, 27, 0.25);
  color: inherit;
  border-radius: 3px;
}
.terms {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin: 5px 0;
  font-size: 12px;
}
.terms mark {
  padding: 0 5px;
}
details[open] .terms {
  display: none;
}
.keep {
  margin-left: auto;
  color: var(--accent);
}
.num span {
  color: var(--accent);
}
.error {
  color: var(--red);
  margin: 0;
}
@media (max-width: 500px) {
  .row {
    grid-template-columns: 1fr;
  }
  .sh-body {
    padding: 10px;
  }
  .sh-foot {
    padding: 10px;
    flex-wrap: wrap;
  }
}
</style>
