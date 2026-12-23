<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import {
  AudioLines,
  CircleCheck,
  CircleHelp,
  Ear,
  Flag,
  Headphones,
  LoaderCircle,
  Play,
  Square,
  X,
} from '@lucide/vue'
import { useStudio } from '../../stores/studio'
import ContextAudition, { stopContext } from '../chapters/ContextAudition.vue'
import FindingActions from './FindingActions.vue'
import RepairUndo from './RepairUndo.vue'
import { maxPreviews, preview, ignoring } from './repairs'
import { offset as at, previewable } from './findings'
import { unavailable } from '../chapters/review'
import { findingTime } from '../chapters/findingTime'
import {
  type ChapterReview,
  type Category,
  category,
  firstDifference,
  rank,
  type Row,
} from '../chapters/chapterReview'
import { forget, pending, recordings, reopen, reports, resolved, retainedPicks } from './inbox'
import { rateLabel } from './pace'
import { useChapterCheck } from './checks'
import PaceTargets from './PaceTargets.vue'
import { production } from './workspace'

const props = defineProps<{ source?: ChapterReview }>()
const emit = defineEmits<{ recording: [id: string, clip: string]; script: [index: number] }>()
const studio = useStudio()
const ui = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
const url = computed(() => props.source?.url)
const report = computed(() => (url.value ? reports.value.get(url.value) : undefined))
const { running, error, progress, checked, start: check, stop } = useChapterCheck(url, silence)
const limit = ref(40)
const player = ref<HTMLAudioElement>(),
  playing = ref<number>()
type Group = Category | 'kept' | 'ignored'
const filter = ref<Group>('attention')
const selected = shallowRef<Row[]>([])
const reused = computed(() => report.value?.entries.filter((e) => e.row.reused).length ?? 0)
function toggle(row: Row) {
  const list = selected.value
  if (list.includes(row)) selected.value = list.filter((r) => r !== row)
  else if (list.length < maxPreviews) selected.value = [...list, row]
}
function compare() {
  silence()
  error.value = ''
  try {
    preview(selected.value)
  } catch (e) {
    error.value = (e as Error).message
  }
}
function context() {
  silence()
  production.stop()
  document.querySelectorAll('audio').forEach((player) => player.pause())
}
watch(report, (current, previous) => {
  selected.value = retainedPicks(selected.value, previous, current)
})
const other = computed(() =>
  [...reports.value].reverse().filter(([k, r]) => k !== url.value && pending(r).length),
)
const saved = computed(() => [...recordings.value].reverse().filter(([, r]) => r.issues.length))
const groups = computed(() => {
  const result: Record<Group, Row[]> = {
    attention: [],
    wording: [],
    incomplete: [],
    clear: [],
    kept: [],
    ignored: [],
  }
  const list = running.value
    ? checked.value.map((row) => ({ row, kept: false }))
    : (report.value?.entries ?? [])
  for (const e of list) result[e.row.ignored ? 'ignored' : e.kept ? 'kept' : category(e.row)].push(e.row)
  if (running.value) result.attention.sort(rank)
  return result
})
const filters = computed(() =>
  (
    [
      { key: 'attention', name: ui('Listen again', '需要复听') },
      { key: 'wording', name: ui('Word variants', '文字差异') },
      { key: 'incomplete', name: ui('Incomplete', '检查未完成') },
      { key: 'clear', name: ui('Checked', '已检查') },
      { key: 'kept', name: ui('Kept', '已保留') },
      { key: 'ignored', name: ui('Ignored', '已忽略') },
    ] as const
  ).filter(
    (f) =>
      !['wording', 'ignored', 'kept'].includes(f.key) ||
      groups.value[f.key].length ||
      filter.value === f.key,
  ),
)
const list = computed(() => groups.value[filter.value])
function silence() {
  stopContext()
  player.value?.pause()
  playing.value = undefined
}
watch(url, () => {
  selected.value = []
  filter.value = 'attention'
})
watch(filter, () => {
  selected.value = []
  silence()
  limit.value = 40
})
async function start(changedOnly = false) {
  selected.value = []
  filter.value = 'attention'
  if (await check(changedOnly))
    filter.value = filters.value.find((f) => groups.value[f.key].length)?.key ?? 'clear'
}
function position(row: Row) {
  const source = props.source?.lines[row.index]
  if (source?.path && row.issues?.length) return findingTime({ source, row }).label
}
function summary(row: Row) {
  if (row.state === 'missing') return ui('No take yet', '尚无录音')
  if (row.state === 'unavailable') return ui('Audio unavailable', '录音不可用')
  if (row.issues?.length)
    return row.issues.map((i) => production.advice(i.code, row.closer_voice)).join(' · ')
  if (!row.complete)
    return unavailable(row.missing) || ui('Voice or transcript unavailable', '声纹或转写不可用')
  return ui('No issue found in completed checks', '已完成的检查未发现问题')
}
function updatePace() {
  silence()
  if (groups.value.attention.length) filter.value = 'attention'
  else if (!list.value.length)
    filter.value = filters.value.find((f) => groups.value[f.key].length)?.key ?? 'clear'
}
function keep(row: Row) {
  if (!url.value || !row.path) return
  if (playing.value === row.index) silence()
  if (filter.value === 'kept') reopen(url.value, row)
  else resolved(url.value, row.index, row.key, row.path, true)
}
function audition(row: Row) {
  const audio = player.value,
    src = props.source?.lines[row.index]?.url
  if (!audio || !src) return
  if (playing.value === row.index) return silence()
  context()
  playing.value = row.index
  audio.src = src
  audio.currentTime = Math.max(0, (at(row) ?? 0) - 0.35)
  audio.play().catch((e) => {
    if (playing.value === row.index && e.name !== 'AbortError') {
      silence()
      error.value = ui('Unable to play this take.', '无法播放这条录音。')
    }
  })
}
function script(row: Row) {
  silence()
  emit('script', row.index)
}
function open(row: Row) {
  silence()
  if (row.state === 'checked') props.source?.select(row.index)
  else emit('script', row.index)
}
async function visit(address: string, row: Row) {
  silence()
  const s = await production.visit(address)
  const l = s?.lines[row.index]
  if (!s || !l || l.id !== row.id || l.key !== row.key || l.path !== row.path) {
    error.value = ui('That take changed. Review the chapter again.', '录音已更改，请重新检查章节。')
    return
  }
  s.select(row.index)
}
</script>
<template>
  <section class="inbox" aria-labelledby="inbox-title">
    <div class="inbox-head">
      <div>
        <h2 id="inbox-title">{{ ui('Review inbox', '复听清单') }}</h2>
        <p>
          {{ source?.title || ui('Recent sessions', '本次工作区')
          }}<span v-if="report && !running">
            · {{ report.entries.length }} / {{ source?.lines.length }}</span
          >
          <span v-if="reused && !running"> · {{ ui('Reused', '沿用检查结果') }} {{ reused }}</span>
        </p>
      </div>
      <button v-if="running" data-studio-command="stop_chapter_check" class="btn" @click="stop">
        <Square :size="13" />{{ ui('Stop', '停止') }} {{ progress }} / {{ source?.lines.length }}
      </button>
      <template v-else-if="source">
        <RepairUndo @open="silence" />
        <button
          v-if="report"
          class="btn primary"
          data-studio-command="check_changed_lines"
          data-changed
          :disabled="!!ignoring || !source.lines.some((l) => l.path)"
          @click="start(true)"
        >
          <AudioLines :size="15" />{{ ui('Check changed audio', '复查有变动的录音') }}
        </button>
        <button
          class="btn"
          :class="{ primary: !report }"
          :disabled="!!ignoring || !source.lines.some((l) => l.path)"
          data-studio-command="check_all_lines"
          data-scan
          @click="start()"
        >
          <AudioLines v-if="!report" :size="15" />{{
            report ? ui('Check all', '全部复查') : ui('Check chapter', '检查本章')
          }}
        </button>
      </template>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <PaceTargets v-if="url && !running" :url="url" @changed="updatePace" />
    <progress
      v-if="running"
      :max="source?.lines.length || 1"
      :value="progress"
      :aria-label="ui('Checking takes', '正在检查录音')"
    />
    <div
      v-if="running || report"
      class="groups"
      role="group"
      :aria-label="ui('Filter by result', '按结果筛选')"
    >
      <button v-for="f in filters" :key="f.key" :aria-pressed="filter === f.key" @click="filter = f.key">
        {{ f.name }} <span>{{ groups[f.key].length }}</span>
      </button>
    </div>
    <div v-if="!running && !report" class="intro">
      <Headphones :size="25" />
      <b>{{
        source?.lines.some((l) => l.path)
          ? ui('Ready to listen', '可以开始复听')
          : ui('No saved takes to check', '暂无可检查的录音')
      }}</b>
      <p>
        {{
          !source
            ? ui(
                'Open a book, a saved chapter or a recording project.',
                '请打开书籍、已保存的章节或录音项目。',
              )
            : !source.lines.some((l) => l.path)
              ? ui('Generate a line in Script to check it here.', '请先在台词页生成录音。')
              : ui(
                  'Check audio, words, pacing and voices locally. Each correction starts as a separate take.',
                  '本机检查音频、文字、节奏和声音。每项修复先生成独立试听版本。',
                )
        }}
      </p>
    </div>
    <div v-else-if="!list.length" class="intro">
      <LoaderCircle v-if="running" class="spin" :size="17" /><CircleHelp
        v-else-if="!report?.complete"
        :size="20"
      /><CircleCheck v-else :size="20" />
      <p>
        {{
          running
            ? ui('Listening on this device…', '正在本机检查…')
            : !report?.complete
              ? ui('Some lines haven’t been checked yet.', '部分台词尚未检查。')
              : ui('No lines in this group.', '此组没有台词。')
        }}
      </p>
    </div>
    <div v-if="selected.length" class="repair-picker">
      <span>{{ ui('Selected', '已选') }} {{ selected.length }} / {{ maxPreviews }}</span>
      <button class="keep" @click="selected = []">{{ ui('Clear', '清空') }}</button>
      <button
        class="btn primary"
        data-studio-command="preview_selected_repairs"
        :data-studio-state="selected.map((row) => row.index).join(',')"
        data-batch
        :disabled="!!ignoring"
        @click="compare"
      >
        {{ ui('Preview selected repairs', '试听所选修复') }}
      </button>
    </div>
    <audio ref="player" @pause="player?.paused && (playing = undefined)" @ended="silence" />
    <article
      v-for="r in list.slice(0, limit)"
      :key="r.index"
      :class="{ current: studio.selected === r.index }"
      :data-row="r.index"
    >
      <input
        v-if="!running && filter === 'attention' && previewable(r)"
        class="pick"
        type="checkbox"
        :checked="selected.includes(r)"
        :aria-label="
          ui('Select line ' + (r.index + 1) + ' for preview', '选择第 ' + (r.index + 1) + ' 句试听')
        "
        :disabled="!!ignoring || (selected.length >= maxPreviews && !selected.includes(r))"
        @change="toggle(r)"
      />
      <button
        class="audition"
        :disabled="r.state !== 'checked' || !source?.lines[r.index]?.url || running"
        @click="audition(r)"
        :aria-label="ui('Audition line ', '试听第 ') + (r.index + 1)"
        :aria-pressed="playing === r.index"
      >
        <Square v-if="playing === r.index" :size="13" fill="currentColor" /><Play
          v-else
          :size="13"
          fill="currentColor"
        />
      </button>
      <div class="issue-body">
        <button class="issue" @click="open(r)" :disabled="running">
          <span
            >{{ source?.lines[r.index]?.role }} · {{ ui('Line', '行') }} {{ r.index + 1
            }}<template v-if="r.issues?.length && r.path"> · {{ position(r) }}</template>
            <template v-if="r.pace">
              · {{ Math.round(r.pace.rate) }} {{ rateLabel(r.pace.unit, ui) }}</template
            ></span
          >
          <strong
            ><Flag v-if="r.issues?.length && category(r) !== 'wording'" :size="13" />{{ summary(r) }}
            <span v-if="firstDifference(r)"> · {{ firstDifference(r) }}</span></strong
          >
          <span class="quote">{{ source?.lines[r.index]?.text }}</span>
          <span v-if="r.issues?.length && r.heard != null"
            >{{ ui('Heard', '识别结果') }} · {{ r.heard }}</span
          >
          <span v-if="r.confirmation"
            >{{ ui('Second reading', '第二次识别') }} · {{ r.confirmation.heard }}</span
          >
        </button>
        <div
          class="issue-links"
          v-if="
            !running &&
            !['clear', 'kept'].includes(filter) &&
            r.state === 'checked' &&
            r.path &&
            source?.lines[r.index]?.url
          "
        >
          <ContextAudition
            :url="source.lines[r.index].url!"
            :neighbors="{ before: source.lines[r.index - 1]?.url, after: source.lines[r.index + 1]?.url }"
            @play="context"
          />
          <FindingActions v-if="r.issues?.length || r.ignored" :row="r" @pause="silence" />
          <button v-if="!r.ignored" type="button" class="keep" @click="script(r)">
            {{ ui('Show in Script', '台词中查看') }}
          </button>
        </div>
      </div>
      <button
        v-if="
          (((filter === 'attention' || filter === 'wording') && !r.revision) || filter === 'kept') &&
          !running &&
          r.path &&
          url
        "
        class="keep"
        @click="keep(r)"
      >
        {{ filter === 'kept' ? ui('Reopen', '重新查看') : ui('Keep', '保留') }}
      </button>
    </article>
    <button v-if="list.length > limit" class="btn" @click="limit += 40">{{ ui('More', '更多') }}</button>
    <template v-if="other.length || saved.length">
      <h3>{{ ui('Other projects this session', '本次会话的其他项目') }}</h3>
      <div v-for="[address, r] in other" :key="address">
        <div class="history">
          <b>{{ r.title }}</b><button
            class="ib"
            :aria-label="ui('Clear results', '清除结果')"
            @click="forget(address)"
          >
            <X :size="15" />
          </button>
        </div>
        <button
          v-for="e in pending(r)"
          :key="e.row.index"
          class="history-link"
          :disabled="running"
          @click="visit(address, e.row)"
        >
          <Ear :size="15" /><span>{{ e.source.role }} · {{ e.row.index + 1 }} · {{ summary(e.row) }}</span>
        </button>
      </div>
      <div v-for="[id, r] in saved" :key="id">
        <div class="history">
          <b>{{ r.title }}</b>
        </div>
        <button
          v-for="issue in r.issues"
          :key="issue.id"
          class="history-link"
          :disabled="running"
          @click="emit('recording', id, issue.id)"
        >
          <Ear :size="15" /><span>{{ issue.title }} · {{ issue.detail }}</span>
        </button>
      </div>
    </template>
  </section>
</template>
<style scoped>
.inbox {
  max-width: 890px;
  margin: 0 auto;
  padding: 22px clamp(14px, 4cqw, 36px) 40px;
}
h2,
h3,
p {
  margin: 0;
}
h2 {
  font-size: 21px;
  letter-spacing: -0.6px;
}
h3 {
  margin: 24px 0 10px;
  font-size: 13px;
}
p,
.issue span {
  font-size: 12px;
  color: var(--label2);
  line-height: 1.5;
}
.inbox-head,
.groups,
.history,
.history-link,
article {
  display: flex;
  align-items: center;
  gap: 9px;
}
.inbox-head,
.history {
  justify-content: space-between;
  overflow-wrap: anywhere;
  flex-wrap: wrap;
}
.inbox-head > div {
  min-width: 0;
  flex: 1 1 145px;
}
.inbox-head .btn {
  height: 32px;
  border-radius: 8px;
}
.groups {
  flex-wrap: wrap;
  margin: 18px 0 8px;
  gap: 4px;
}
button {
  appearance: none;
  border: 0;
  background: transparent;
}
.groups button,
.keep {
  border-radius: 7px;
  font-size: 12px;
  color: var(--label2);
  padding: 6px 8px;
}
button:disabled {
  opacity: 0.55;
}
.groups button[aria-pressed='true'],
.keep:hover,
.audition:hover {
  color: var(--accent-text);
  background: var(--sel);
}
.groups span {
  margin-left: 3px;
  font-weight: 600;
}
.intro {
  margin: 18px 0;
  padding: 26px 10%;
  display: grid;
  gap: 8px;
  justify-items: center;
  text-align: center;
  border-radius: 12px;
  background: var(--fill);
}
.intro svg,
.history-link svg {
  color: var(--accent-text);
}
article {
  margin-top: 3px;
  padding: 12px 9px;
  border-radius: 10px;
}
article.current {
  background: var(--sel);
}
article:not(.current):hover,
.history-link:hover {
  background: var(--hover);
}
.repair-picker,
.issue-links {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}
.repair-picker {
  position: sticky;
  top: 4px;
  z-index: 1;
  background: var(--win);
  font-size: 12px;
  padding: 6px 10px;
  border-radius: 9px;
  border: 1px solid var(--sep);
  box-shadow: 0 3px 12px #1319200a;
}
.repair-picker span {
  margin-right: auto;
}
.issue-links {
  margin-top: 7px;
}
.pick {
  accent-color: var(--accent);
  cursor: pointer;
}
.issue-body {
  flex: 1;
  min-width: 0;
}
.issue {
  width: 100%;
  display: grid;
  gap: 3px;
  flex: 1;
  text-align: left;
  min-width: 0;
  overflow-wrap: anywhere;
  padding: 2px;
}
.issue strong {
  font-weight: 550;
}
.issue svg {
  color: var(--orange);
  vertical-align: -2px;
  margin-right: 5px;
}
.issue .quote {
  color: var(--label);
  font-size: 14px;
}
.audition {
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  flex: none;
  border-radius: 50%;
  background: var(--fill2);
}
.audition[aria-pressed='true'] {
  color: white;
  background: var(--accent);
}
[role='alert'] {
  margin-top: 10px;
  color: var(--red);
}
progress {
  accent-color: var(--accent);
  width: 100%;
  margin-top: 10px;
  height: 7px;
}
.history {
  margin: 12px 0 5px;
}
.history-link {
  width: 100%;
  text-align: left;
  color: var(--label2);
  font-size: 12px;
  padding: 8px;
  overflow-wrap: anywhere;
  border-radius: 7px;
}
@container (max-width:420px) {
  article {
    flex-wrap: wrap;
    gap: 4px;
  }
  .issue-body {
    flex-basis: 72%;
  }
  .keep {
    margin-left: auto;
  }
}
</style>
