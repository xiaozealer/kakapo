<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import { lang, tr } from '../../api/shared'
import { publish } from '../production/inbox'
import { unavailable } from './review'
import {
  categories,
  category,
  firstDifference,
  priority,
  rank,
  scan,
  ScanError,
  type ChapterReview,
  type Category,
  type Row,
} from './chapterReview'

const props = defineProps<{ source: ChapterReview }>()
const emit = defineEmits<{ close: [] }>()
const ui = (en: string, zh: string) => (lang() === 'zh' ? zh : en)
const title: Record<Category, string> = {
  attention: ui('Listen again', '需要复听'),
  wording: ui('Word variants', '文字差异'),
  incomplete: ui('Incomplete checks', '检查未完成'),
  clear: ui('No issues found', '未发现问题'),
}
const dialog = ref<HTMLDialogElement>()
const player = ref<HTMLAudioElement>()
const rows = shallowRef<Row[]>([])
const active = ref<Category>('attention')
const selected = ref<number>()
const current = computed(() => (selected.value == null ? null : props.source.lines[selected.value]))
const status = ref<'running' | 'stopped' | 'complete' | 'failed'>('running')
const note = ref('')
const size = 16
const limit = ref(size)
const summary = computed(() => {
  const groups: Record<Category, Row[]> = { attention: [], wording: [], incomplete: [], clear: [] }
  for (const row of rows.value) groups[category(row)].push(row)
  groups.attention.sort(rank)
  return groups
})
const shown = computed(() => summary.value[active.value])
const view = computed(() => shown.value.slice(0, limit.value))
const count = computed(() => rows.value.length)
const running = computed(() => status.value === 'running')
const control = new AbortController()
let openLine: number | undefined

function stop() {
  control.abort()
  if (running.value) status.value = 'stopped'
}
async function check() {
  try {
    await scan(props.source, control.signal, (row) => {
      if (!control.signal.aborted) rows.value = [...rows.value, row]
    })
    if (control.signal.aborted) return
    status.value = 'complete'
    publish(props.source, rows.value)
    if (!shown.value.length) active.value = categories.find((key) => summary.value[key].length) ?? 'clear'
  } catch (e) {
    if (control.signal.aborted) return
    status.value = 'failed'
    note.value =
      e instanceof ScanError
        ? e.kind === 'changed'
          ? ui(
              'This chapter changed. Reopen it to review the current takes.',
              '本章已更改。请重新打开后检查当前录音。',
            )
          : ui('The scan stopped before every line could be verified.', '检查已中断，未能核实所有录音。')
        : (e as Error).message
    player.value?.pause()
    selected.value = undefined
  }
}
function summaryOf(row: Row) {
  if (row.state === 'missing') return ui('No take yet', '尚无录音')
  if (row.state === 'unavailable') return ui('Recording unavailable', '录音不可用')
  if (row.issues?.length)
    return row.issues.map((x) => props.source.advice(x.code, row.closer_voice)).join(' · ')
  if (!row.coverage?.includes('transcript')) return ui('Transcription unavailable', '转写不可用')
  if (!row.coverage.includes('speaker')) return ui('Voice match unavailable', '声纹比对不可用')
  return row.complete ? title.clear : ui('Some checks were unavailable', '部分检查不可用')
}
function position(row: Row) {
  const at = row.issues?.find((x) => x.at_s != null && Number.isFinite(x.at_s))?.at_s
  return at == null ? 0 : Math.max(0, at - 0.35)
}
async function listen(row: Row) {
  selected.value = row.index
  await nextTick()
  if (!player.value) return
  player.value.currentTime = position(row)
  player.value.play().catch(() => player.value?.focus())
}
function open(row: Row) {
  openLine = row.index
  dialog.value?.close()
}
function close() {
  stop()
  emit('close')
  if (openLine != null) props.source.select(openLine)
}
watch(active, () => {
  limit.value = size
  player.value?.pause()
  selected.value = undefined
})
onMounted(() => {
  dialog.value?.showModal()
  check()
})
onUnmounted(() => {
  stop()
  player.value?.pause()
})
</script>

<template>
  <dialog ref="dialog" aria-labelledby="chapterReviewTitle" @close="close">
    <header class="sh-head">
      <h2 id="chapterReviewTitle">{{ tr('Review chapter') }} · {{ source.title }}</h2>
      <p>
        {{
          ui(
            'Checks audio, words, timing and voices locally. To check acting, open a line.',
            '在本机检查音频、台词、节奏和声音。可逐句检查表演。整章检查不会修改录音。',
          )
        }}
      </p>
      <div class="scanProgress">
        <progress :max="source.lines.length || 1" :value="count" :aria-label="tr('Review chapter')" />
        <span role="status"
          >{{
            running
              ? ui('Checking', '检查中')
              : status === 'complete'
                ? ui('Checked', '已检查')
                : ui('Stopped', '已停止')
          }}
          {{ count }} / {{ source.lines.length }}</span
        >
      </div>
      <div class="tabs" role="group" :aria-label="tr('Review chapter')">
        <button
          v-for="tab in categories.filter(
            (key) => key !== 'wording' || summary.wording.length || active === key,
          )"
          :key="tab"
          class="btn"
          :aria-pressed="active === tab"
          @click="active = tab"
        >
          {{ title[tab] }} · {{ summary[tab].length }}
        </button>
      </div>
    </header>
    <div class="sh-body" :key="active">
      <p v-if="note" role="alert">{{ note }}</p>
      <template v-else>
        <p v-if="!shown.length" class="emptyGroup">
          {{
            running
              ? ui('Listening to the saved takes…', '正在检查已保存的录音…')
              : ui('No lines in this group.', '此组没有台词。')
          }}
        </p>
        <article v-for="row in view" :key="row.index" :class="{ chosen: selected === row.index }">
          <div class="meta">
            <strong>{{ ui('Line', '行') }} {{ row.index + 1 }} · {{ source.lines[row.index].role }}</strong>
            <div class="actions">
              <button
                v-if="row.state === 'checked' && source.lines[row.index].url"
                class="btn"
                @click="listen(row)"
              >
                {{ position(row) ? ui('Play near issue', '从问题处播放') : tr('Play') }}
              </button>
              <button class="btn" :disabled="running" @click="open(row)">
                {{ ui('Open line', '打开本句') }}
              </button>
            </div>
          </div>
          <p v-if="active !== 'clear'" class="finding" :class="{ urgent: priority(row) === 0 }">
            {{ summaryOf(row) }}
            <span v-if="firstDifference(row)"> · {{ firstDifference(row) }}</span>
          </p>
          <p class="script">{{ source.lines[row.index].text }}</p>
          <p v-if="row.issues?.length && row.heard != null" class="muted">
            {{ ui('Heard', '识别结果') }} · {{ row.heard }}
          </p>
          <p class="muted" v-if="row.confirmation">
            {{ tr('Second reading') }} · {{ row.confirmation.heard }}
          </p>
          <small v-if="row.missing?.length">{{ unavailable(row.missing) }}</small>
        </article>
        <button v-if="view.length < shown.length" class="btn" @click="limit += size">
          {{ ui('Show more', '显示更多') }}
        </button>
      </template>
    </div>
    <footer class="sh-foot">
      <div v-if="current" class="transport">
        <span>{{ ui('Line', '行') }} {{ (selected ?? 0) + 1 }}</span>
        <audio ref="player" :key="current.url" :src="current.url" controls />
      </div>
      <span class="sp"></span>
      <button v-if="running" class="btn" @click="stop">{{ tr('Stop') }}</button>
      <button class="btn primary" @click="dialog?.close()">{{ tr('Close') }}</button>
    </footer>
  </dialog>
</template>

<style scoped>
dialog {
  width: min(700px, calc(100vw - 24px));
  height: min(760px, 88vh);
}
.sh-head {
  display: grid;
  gap: 10px;
}
.sh-head h2 {
  margin: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.sh-head p,
.muted,
small,
.emptyGroup,
.scanProgress,
.transport {
  color: var(--label2);
  font-size: 12px;
}
.scanProgress,
.meta,
.tabs,
.transport,
.actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.scanProgress span,
.transport span {
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.scanProgress progress {
  flex: 1;
  min-width: 0;
  accent-color: var(--accent);
  height: 8px;
}
.tabs {
  flex-wrap: wrap;
  gap: 6px;
}
.tabs .btn[aria-pressed='true'] {
  background: var(--sel);
  color: var(--accent);
  box-shadow: 0 0 0 1px var(--accent) inset;
}
.sh-body {
  flex: 1;
  gap: 0;
  line-height: 1.45;
  padding-block: 0;
}
article {
  padding: 14px 0 16px;
  font-size: 13px;
  overflow-wrap: anywhere;
}
article + article {
  border-top: 1px solid var(--sep);
}
article.chosen strong {
  color: var(--accent);
}
.meta {
  justify-content: space-between;
  flex-wrap: wrap;
}
p {
  margin: 0;
}
article p {
  margin-top: 5px;
}
.finding {
  color: var(--label2);
}
.finding.urgent {
  color: var(--orange);
  font-weight: 600;
}
.script {
  font-size: 14px;
}
.emptyGroup,
[role='alert'] {
  padding: 20px 0;
}
.transport {
  flex: 1 1 240px;
  min-width: 0;
}
audio {
  flex: 1;
  min-width: 0;
  height: 34px;
}
.sh-foot {
  flex-wrap: wrap;
}
@media (max-width: 540px) {
  .sh-head,
  .sh-foot,
  .sh-body {
    padding-inline: 12px;
  }
  .tabs .btn {
    font-size: 11px;
    padding-inline: 6px;
  }
  .transport {
    flex-basis: 100%;
  }
}
</style>
