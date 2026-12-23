<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { ChevronLeft, ChevronRight, RotateCcw, Play, Check } from '@lucide/vue'
import TakeAudio from '../../components/TakeAudio.vue'
import { tr } from '../../api/shared'
import { dirty, reloadChapter } from '../assistant/scope'
import { localAudio } from '../assistant/protocol'
import ContextAudition from '../chapters/ContextAudition.vue'
import { issueName, ui, unavailable } from '../chapters/review'
import { offset, repairReason, time } from './findings'
import { activeReview, reconcile, reports } from './inbox'
import { recheckChanged } from './checks'
import { category, type ChapterReview } from '../chapters/chapterReview'
import { production } from './workspace'
import {
  apply,
  canApply,
  prepare,
  rememberRepair,
  undo,
  type Selection,
  type Candidate,
  type Receipt,
} from './repairs'

const props = defineProps<{ request: Selection }>()
const emit = defineEmits<{ close: [] }>()
const panel = ref<HTMLDialogElement>()
const original = ref<InstanceType<typeof TakeAudio>>()
const alternative = ref<InstanceType<typeof TakeAudio>>()
const contextA = ref<InstanceType<typeof ContextAudition>>()
const contextB = ref<InstanceType<typeof ContextAudition>>()
const at = ref(0)
const { source, rows, resume } = props.request
const candidates = shallowRef<Candidate[]>([])
const picked = ref<number[]>([])
const selected = computed(() =>
  candidates.value.filter((item) => picked.value.includes(item.index) && canApply(item)),
)
const active = computed(() => candidates.value[at.value])
const row = computed(() => rows[at.value])
const line = computed(() => source.lines[row.value.index])
// A and B stay pinned to the audition. Surrounding speech must follow the
// saved chapter after a partial approval, including when an adjacent take changed.
const context = shallowRef<ChapterReview | undefined>(resume?.context ?? source)
const neighbors = computed(() => ({
  before: context.value?.lines[row.value.index - 1]?.url,
  after: context.value?.lines[row.value.index + 1]?.url,
}))
const start = computed(() => offset(row.value))
const startB = computed(() => offset(active.value?.review ?? {}))
const missing = computed(() => {
  const absent = active.value?.review?.missing
  return Array.isArray(absent) ? absent : Object.keys(absent ?? {})
})
const controller = new AbortController()
const busy = ref<'preview' | 'apply' | 'undo' | undefined>('preview')
const error = ref('')
const receipt = shallowRef<Receipt | undefined>(resume?.receipt)
const restored = ref(false)
const recheck = ref('')
let checking: AbortController | undefined

// The result belongs to the chapter and can finish after this dialog closes.
// Undo invalidates the older check before changing the selected takes.
async function verifyTakes(fresh: ChapterReview, indices: number[]) {
  const task = (checking = new AbortController())
  recheck.value = ui('Rechecking changed audio…', '正在复查有变动的录音…')
  try {
    await recheckChanged(fresh, task.signal)
    if (task.signal.aborted) return
    const rows = reports.value.get(fresh.url)?.entries.filter((e) => indices.includes(e.row.index))
    const review = !rows || rows.length !== indices.length || rows.some((e) => category(e.row) !== 'clear')
    recheck.value = review
      ? ui('Rechecked. Some findings still need a listen.', '复查完成，仍有问题需要试听。')
      : ui('Rechecked. No further flags on these takes.', '复查完成，这些录音没有其他标记。')
  } catch {
    if (!task.signal.aborted)
      recheck.value = ui(
        'Recheck interrupted. Check changed audio in Review.',
        '复查中断，请在审听中检查有变动的录音。',
      )
  }
}
const warning = ref('')
const applied = computed(() => receipt.value?.indices.includes(row.value.index))
function quiet(except?: HTMLAudioElement | 'A' | 'B') {
  production.stop()
  for (const player of document.querySelectorAll('audio')) if (player !== except) player.pause()
  if (except !== 'A') contextA.value?.stop()
  if (except !== 'B') contextB.value?.stop()
}
function close() {
  if (busy.value && busy.value !== 'preview') return
  controller.abort()
  quiet()
  panel.value?.close()
}
function problem(e: unknown) {
  return e instanceof Error && !(e instanceof TypeError)
    ? e.message
    : ui('Could not reach the local service.', '无法连接本机服务。')
}
onMounted(async () => {
  panel.value?.showModal()
  quiet()
  try {
    candidates.value = resume
      ? rows.map(({ index, key, path, revision }) => ({
          index,
          key,
          path,
          revision,
          state: 'ready',
          url: resume.context.lines[index].url,
        }))
      : await prepare(props.request, controller.signal)
  } catch (e) {
    error.value = problem(e)
  } finally {
    busy.value = undefined
  }
})
watch(at, () => quiet(), { flush: 'sync' })
watch([activeReview, busy], ([url]) => {
  if (url !== source.url) close()
})
onBeforeUnmount(() => {
  controller.abort()
  quiet()
})
async function commit() {
  if (busy.value || error.value || restored.value) return
  quiet()
  const previous = receipt.value
  context.value = undefined
  checking?.abort()
  recheck.value = ''
  busy.value = previous ? 'undo' : 'apply'
  warning.value = ''
  try {
    if (previous) {
      await undo(source, previous)
      receipt.value = undefined
      restored.value = true
    } else {
      receipt.value = await apply(props.request, selected.value)
    }
  } catch (e) {
    error.value = problem(e)
  }
  // A timed out write could still have reached the server. Reload authoritative
  // audio even on failure and invalidate old evidence, without retrying a write.
  const current = () => !dirty() && production.source()?.url === source.url
  try {
    if (!(await reloadChapter(current))) throw new Error()
    const fresh = production.source()
    if (
      !fresh ||
      fresh.url !== source.url ||
      fresh.lines.length !== source.lines.length ||
      source.lines.some((line, i) => line.id !== fresh.lines[i].id || line.text !== fresh.lines[i].text)
    )
      throw new Error()
    context.value = fresh
    reconcile(fresh)
    if (!error.value && receipt.value) rememberRepair(props.request, receipt.value, fresh)
    const affected = previous ?? receipt.value
    if (!error.value && affected) void verifyTakes(fresh, affected.indices)
  } catch {
    warning.value = ui(
      'Could not reload the chapter. Reopen it before editing.',
      '无法重新载入章节，继续编辑前请先重新打开。',
    )
  } finally {
    busy.value = undefined
  }
}
</script>
<template>
  <dialog
    class="repair-queue"
    ref="panel"
    aria-labelledby="repair-title"
    @cancel.prevent="close"
    @close="emit('close')"
  >
    <header>
      <div>
        <h2 id="repair-title">{{ ui('Compare repairs', '对比修复版本') }}</h2>
        <p>{{ source.title }} · {{ ui('Line', '第') }} {{ row.index + 1 }} · {{ line.role }}</p>
      </div>
      <nav v-if="rows.length > 1" :aria-label="ui('Previewed lines', '试听台词')">
        <button
          class="ib"
          :disabled="!!busy || !at"
          :aria-label="ui('Previous preview', '上一个试听')"
          @click="at--"
        >
          <ChevronLeft :size="17" />
        </button>
        <span>{{ at + 1 }} / {{ rows.length }}</span>
        <button
          class="ib"
          :disabled="!!busy || at === rows.length - 1"
          :aria-label="ui('Next preview', '下一个试听')"
          @click="at++"
        >
          <ChevronRight :size="17" />
        </button>
      </nav>
    </header>
    <div class="repair-body" :key="row.index">
      <p class="script">{{ line.text }}</p>
      <p class="evidence">{{ row.issues?.map((i) => issueName(i.code)).join(' · ') }}</p>
      <p v-if="busy" role="status" class="repair-status">
        <span class="spin"></span>
        {{
          busy === 'preview'
            ? ui('Preparing and rechecking alternatives locally…', '正在本机生成并复查备选录音…')
            : busy === 'apply'
              ? ui('Applying selected takes…', '正在使用所选录音…')
              : ui('Restoring originals…', '正在恢复原录音…')
        }}
      </p>
      <template v-if="active">
        <div class="pair">
          <div v-if="line.url">
            <TakeAudio
              ref="original"
              :url="line.url"
              :label="ui('A · Original', 'A · 原版')"
              :badge="context && !error && !applied ? ui('In use', '使用中') : ''"
              @play="quiet"
            />
            <div class="listen-links">
              <button
                v-if="start != null"
                class="tb"
                :aria-label="'A · ' + tr('Listen at') + ' ' + time(start)"
                @click="original?.seek(Math.max(0, start - 0.35))"
              >
                <Play :size="13" />{{ tr('Listen at') }} {{ time(start) }}
              </button>
              <ContextAudition
                ref="contextA"
                :neighbors="neighbors"
                :url="line.url"
                label="A"
                @play="quiet('A')"
              />
            </div>
          </div>
          <div v-if="active.url && localAudio(active.url)">
            <TakeAudio
              ref="alternative"
              :url="active.url"
              :label="ui('B · Alternative', 'B · 备选')"
              :accent="true"
              :badge="context && !error && applied ? ui('In use', '使用中') : ''"
              @play="quiet"
            />
            <div class="listen-links">
              <button
                v-if="startB != null"
                class="tb"
                :aria-label="'B · ' + tr('Listen at') + ' ' + time(startB)"
                @click="alternative?.seek(Math.max(0, startB - 0.35))"
              >
                <Play :size="13" />{{ tr('Listen at') }} {{ time(startB) }}
              </button>
              <ContextAudition
                ref="contextB"
                :neighbors="neighbors"
                :url="active.url"
                label="B"
                @play="quiet('B')"
              />
            </div>
          </div>
        </div>
        <p v-if="active.review?.similarity != null && Number.isFinite(active.review.similarity)">
          {{ ui('B · Voice similarity', 'B · 声音相似度') }} {{ active.review.similarity.toFixed(2) }} ·
          {{ ui('Listen for the same speaker in context.', '请结合相邻台词确认说话人是否一致。') }}
        </p>
        <p v-if="active.review?.heard">{{ ui('Heard in B', 'B 识别结果') }} · {{ active.review.heard }}</p>
        <p v-if="active.review?.issues?.length">
          {{ active.review.issues.map((i) => issueName(i.code)).join(' · ') }}
        </p>
        <p v-if="missing.length">{{ unavailable(missing) }}</p>
        <p v-if="!resume && !canApply(active)" class="repair-status">{{ repairReason(active.reason) }}</p>
        <label v-else-if="!receipt && !restored && !error" class="choose">
          <input type="checkbox" v-model="picked" :value="row.index" :disabled="!!busy" />
          {{ ui('Use B for line ' + (row.index + 1), '第 ' + (row.index + 1) + ' 句使用 B') }}
        </label>
        <p v-if="!receipt && !restored && !error && selected.length">
          {{ ui('Selected lines', '已选台词') }} · {{ selected.map((i) => i.index + 1).join(', ') }}
        </p>
      </template>
      <p v-if="error" role="alert">{{ error }}</p>
      <p v-if="warning" role="alert">{{ warning }}</p>
      <p v-if="!busy && !error && (receipt || restored)" role="status" class="repair-status">
        {{
          restored
            ? ui('Originals restored.', '已恢复原录音。')
            : ui('Selected takes applied.', '已采用所选录音。')
        }}
        {{ recheck }}
      </p>
      <p v-if="receipt && !busy && !error && !warning">
        {{
          ui(
            'Undo from Script or Review while this chapter is open.',
            '本章打开期间，可在台词或复听中撤销。',
          )
        }}
        {{ ui('Affected lines', '涉及台词') }} ·
        {{ receipt.indices.map((i) => i + 1).join(', ') }}
      </p>
    </div>
    <footer>
      <button class="btn" :disabled="!!busy && busy !== 'preview'" @click="close">{{ tr('Close') }}</button>
      <button v-if="receipt && !error" class="btn" :disabled="!!busy" @click="commit">
        <RotateCcw :size="14" />{{ tr('Undo') }}
      </button>
      <button
        v-else-if="!restored && !error && candidates.some(canApply)"
        class="btn primary"
        :disabled="!!busy || !selected.length"
        @click="commit"
      >
        <Check :size="15" />{{ ui('Apply selected', '应用所选') }} · {{ selected.length }}
      </button>
    </footer>
  </dialog>
</template>
<style scoped>
.repair-queue {
  width: min(700px, 94vw);
  max-height: 90dvh;
  padding: 0;
  color: var(--label);
  background: var(--win);
  border: 1px solid var(--sep);
  border-radius: 16px;
}
.repair-queue[open] {
  display: flex;
  flex-direction: column;
}
header,
footer,
nav,
.listen-links,
.choose,
.repair-status {
  display: flex;
  align-items: center;
  gap: 9px;
}
header,
footer {
  padding: 14px 19px;
  flex-wrap: wrap;
}
header {
  justify-content: space-between;
  border-bottom: 1px solid var(--sep);
}
footer {
  justify-content: flex-end;
  border-top: 1px solid var(--sep);
}
nav {
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
h2,
p {
  margin: 0;
}
h2 {
  font-size: 17px;
  margin-bottom: 4px;
  letter-spacing: -0.3px;
}
p {
  font-size: 12px;
  line-height: 1.5;
  color: var(--label2);
  overflow-wrap: anywhere;
}
.script {
  font-size: 15px;
  color: var(--label);
}
.evidence {
  color: var(--orange);
}
.repair-body {
  padding: 18px 20px;
  display: grid;
  gap: 10px;
  overflow: auto;
  min-height: 0;
}
.pair {
  display: grid;
  gap: 12px;
  grid-template-columns: repeat(auto-fit, minmax(min(260px, 100%), 1fr));
}
.pair > div {
  min-width: 0;
}
.listen-links {
  gap: 2px;
  margin-top: 5px;
  flex-wrap: wrap;
}
.listen-links .tb {
  font-size: 12px;
}
.repair-status,
.choose {
  padding: 11px;
  border-radius: 9px;
  background: var(--fill);
}
.choose {
  font-size: 13px;
  cursor: pointer;
}
.choose:has(input:checked) {
  background: var(--sel);
  color: var(--accent-text);
}
input {
  accent-color: var(--accent);
}
[role='alert'] {
  color: var(--red);
}
</style>
