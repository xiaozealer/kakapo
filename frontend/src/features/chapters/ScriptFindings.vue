<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { AudioLines, ChevronDown, Flag, Play, Square, X } from '@lucide/vue'
import { editor } from '../../api/editor'
import { production } from '../production/workspace'
import { activeReview, reports, rowFlags, same, type Entry } from '../production/inbox'
import { offset } from '../production/findings'
import { useChapterCheck } from '../production/checks'
import { ignoring } from '../production/repairs'
import PaceTargets from '../production/PaceTargets.vue'
import RepairUndo from '../production/RepairUndo.vue'
import { findingTime } from './findingTime'
import { useStudio } from '../../stores/studio'
import { issueName, ui } from './review'

const props = defineProps<{ alerts: number[] }>()
const studio = useStudio()
const report = computed(() => reports.value.get(activeReview.value))
const canCheck = computed(() => !!activeReview.value && studio.chapter.rows.some((r) => r.ready))
const items = computed(() => {
  const checked = new Set(report.value?.entries.map((e) => e.row.index))
  const indices = [...rowFlags.value.keys(), ...props.alerts.filter((i) => !checked.has(i))]
  return indices.sort((a, b) => a - b).map((i) => ({ i, entry: rowFlags.value.get(i) }))
})
const button = ref<HTMLButtonElement>()
const panel = ref<HTMLElement>()
const open = ref(false)
const limit = ref(40)
const player = ref<HTMLAudioElement>()
const playing = ref<number>()
const problem = ref('')
const { running, error, progress, start, stop: cancel } = useChapterCheck(activeReview, stop)
function check() {
  if (running.value) return cancel()
  problem.value = ''
  start(!!report.value)
}
function position() {
  const b = button.value?.getBoundingClientRect()
  const box = panel.value
  if (!b || !box) return
  box.style.left = Math.max(10, Math.min(b.left, window.innerWidth - box.offsetWidth - 10)) + 'px'
  box.style.top = Math.max(8, Math.min(window.innerHeight - box.offsetHeight - 8, b.bottom + 6)) + 'px'
}
function stop() {
  player.value?.pause()
  playing.value = undefined
}
function toggle() {
  open.value = !!panel.value?.matches(':popover-open')
  if (open.value) {
    position()
    limit.value = 40
    problem.value = ''
  } else stop()
}
function close() {
  panel.value?.hidePopover()
  stop()
}
watch(activeReview, close)
watch(items, stop)
watch([open, panel, button], ([shown, box, anchor], _, cleanup) => {
  if (!box) open.value = false
  if (!shown || !box || !anchor) return
  const resize = new ResizeObserver(position)
  resize.observe(box)
  resize.observe(anchor)
  window.addEventListener('resize', position)
  cleanup(() => {
    resize.disconnect()
    window.removeEventListener('resize', position)
  })
})
function current(i: number, entry: Entry) {
  const source = production.source()
  if (source?.url === activeReview.value && same(source.lines[i], entry.source)) return source
  problem.value = ui('That line changed. Recheck the chapter.', '此句已变更，请复查本章。')
}
function jump(i: number, entry?: Entry) {
  if (entry && !current(i, entry)) return
  close()
  editor.jump(i, false)
  if (entry) production.source()?.select(i, false)
  document.getElementById('ln' + i)?.focus({ preventScroll: true })
}
function listen(i: number, entry: Entry) {
  if (playing.value === i) return stop()
  const audio = player.value
  const url = current(i, entry)?.lines[i]?.url
  if (!audio || !url) return
  production.stop()
  document.querySelectorAll('audio').forEach((other) => other.pause())
  playing.value = i
  problem.value = ''
  audio.src = url
  audio.currentTime = Math.max(0, (offset(entry.row) ?? 0) - 0.35)
  audio.play().catch((e) => {
    if (playing.value === i && e.name !== 'AbortError') {
      stop()
      problem.value = ui('Could not play this recording.', '无法播放这条录音。')
    }
  })
}
</script>
<template>
  <template v-if="items.length || canCheck || running">
    <button
      class="issues-toggle"
      data-studio-command="toggle_script_issues"
      :class="{ flagged: items.length }"
      :title="
        canCheck
          ? ui('Check chapter and set minimum narration pace', '检查本章并设置旁白最低语速')
          : ui('Review issues', '查看问题')
      "
      ref="button"
      popovertarget="script-issues"
      :aria-expanded="open"
      aria-controls="script-issues"
    >
      <template v-if="running"
        ><span class="spin"></span>{{ ui('Checking', '检查中') }} {{ progress }}/{{
          studio.chapter.rows.length
        }}</template
      >
      <template v-else-if="items.length"
        ><Flag :size="13" />{{ ui('Issues', '问题') }} {{ items.length }}</template
      >
      <template v-else><AudioLines :size="13" />{{ ui('Check', '检查') }}</template>
      <ChevronDown :size="12" />
    </button>
    <RepairUndo v-if="!running" @open="close" />
    <div
      id="script-issues"
      ref="panel"
      popover="auto"
      @toggle="toggle"
      @keydown.stop
      role="group"
      :aria-label="ui('Chapter review', '本章复听')"
    >
      <header>
        <strong>{{ ui('Chapter review', '本章复听') }}</strong>
        <button v-if="canCheck || running" class="btn" :disabled="!running && !!ignoring" @click="check">
          <template v-if="running">
            <Square :size="12" />{{ ui('Stop', '停止') }} {{ progress }} / {{ studio.chapter.rows.length }}
          </template>
          <template v-else>
            <AudioLines :size="14" />{{
              report ? ui('Check changed audio', '复查有变动的录音') : ui('Check chapter', '检查本章')
            }}
          </template>
        </button>
        <button class="ib" @click="close" :aria-label="ui('Close issues', '收起问题')">
          <X :size="15" />
        </button>
      </header>
      <p v-if="error || problem" role="alert">{{ error || problem }}</p>
      <template v-if="open && !running">
        <PaceTargets v-if="report" :url="activeReview" compact @changed="stop" />
        <p v-if="!report && canCheck">
          {{
            ui(
              'Check saved audio to find issues and set a minimum pace for verified narration.',
              '检查已保存的录音，查找问题并为已核实的旁白设置最低语速。',
            )
          }}
        </p>
        <p v-else-if="report && !items.length" role="status">
          {{
            !report.complete || report.entries.some((e) => !e.row.complete)
              ? ui(
                  'Some checks are incomplete. See Review for details.',
                  '有些检查尚未完成。请到复听页查看详情。',
                )
              : ui('No open issues in completed checks.', '已完成的检查中没有待处理的问题。')
          }}
        </p>
        <audio ref="player" @pause="player?.paused && (playing = undefined)" @ended="stop" />
        <div
          v-for="{ i, entry } in items.slice(0, limit)"
          :key="i"
          class="quick-row"
          :class="{ active: studio.selected === i }"
        >
          <button
            v-if="entry && entry.source.url"
            class="ib"
            :aria-label="ui('Listen to line ' + (i + 1), '试听第 ' + (i + 1) + ' 句')"
            :aria-pressed="playing === i"
            @click="listen(i, entry)"
          >
            <Square v-if="playing === i" :size="12" fill="currentColor" /><Play
              v-else
              :size="12"
              fill="currentColor"
            />
          </button>
          <button class="quick-issue" @click="jump(i, entry)">
            <span
              >{{ i + 1 }} ·
              {{ entry ? issueName(entry.row.issues![0].code) : ui('Check generation', '检查生成结果') }}
              <template v-if="entry"> · {{ findingTime(entry).label }}</template>
              <template v-if="entry && entry.row.issues!.length > 1">
                +{{ entry.row.issues!.length - 1 }}</template
              >
            </span>
            <small>{{ studio.chapter.rows[i]?.text }}</small>
          </button>
        </div>
        <button v-if="items.length > limit" class="btn" @click="limit += 40">
          {{ ui('More', '更多') }}
        </button>
      </template>
    </div>
  </template>
</template>
<style scoped>
.issues-toggle,
.quick-row,
header {
  display: flex;
  align-items: center;
  gap: 5px;
}
.issues-toggle {
  font-size: 12px;
  border: 0;
  border-radius: 7px;
  padding: 6px 7px;
  color: var(--label2);
  background: transparent;
  white-space: nowrap;
}
.issues-toggle.flagged {
  color: var(--orange);
  background: color-mix(in srgb, var(--orange) 9%, transparent);
}
.issues-toggle:hover,
.issues-toggle[aria-expanded='true'] {
  background: var(--fill);
}
#script-issues {
  margin: 0;
  inset: auto;
  position: fixed;
  width: min(344px, calc(100vw - 24px));
  max-height: min(53vh, 420px);
  padding: 0 7px 7px;
  border: 1px solid var(--sep);
  border-radius: 13px;
  box-shadow: 0 8px 30px #0002;
  background: var(--win);
  color: var(--label);
  overflow: auto;
  overscroll-behavior: contain;
}
header {
  position: sticky;
  top: 0;
  background: var(--win);
  padding: 9px;
  justify-content: space-between;
  font-size: 12px;
}
header .btn {
  margin-left: auto;
  font-size: 12px;
}
p {
  margin: 4px 9px 8px;
  font-size: 12px;
  color: var(--label2);
  line-height: 1.5;
}
.quick-row {
  padding: 5px 6px;
  border-radius: 8px;
}
.quick-row:hover {
  background: var(--hover);
}
.quick-row.active {
  background: var(--sel);
}
.quick-row .ib {
  flex: none;
  background: var(--fill);
  border-radius: 50%;
}
.quick-row .ib[aria-pressed='true'] {
  background: var(--accent);
  color: white;
}
.quick-issue {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 3px;
  min-width: 0;
  flex: 1;
  text-align: left;
  background: none;
  border: 0;
  font-size: 12px;
  color: var(--label);
  padding: 3px;
}
.quick-issue span {
  font-weight: 550;
  font-variant-numeric: tabular-nums;
}
.quick-issue small {
  font-size: 12px;
  color: var(--label2);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
[role='alert'] {
  color: var(--red);
  font-size: 12px;
}
</style>
