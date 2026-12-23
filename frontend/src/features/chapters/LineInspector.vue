<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  BookOpen,
  ChevronLeft,
  ChevronRight,
  Headphones,
  Play,
  Sparkles,
  ThumbsDown,
  ThumbsUp,
} from '@lucide/vue'
import { tr } from '../../api/shared'
import TakeAudio from '../../components/TakeAudio.vue'
import FindingActions from '../production/FindingActions.vue'
import { findingEntry } from '../production/inbox'
import ContextAudition from './ContextAudition.vue'
import { pronunciationTerm } from './memory'
import { findingTime } from './findingTime'
import { issueName, ui, unavailable, type LineSource } from './review'

const props = defineProps<{ source: LineSource }>()
const reviewer = ref(false)
const player = ref<InstanceType<typeof TakeAudio>>()
const context = ref<InstanceType<typeof ContextAudition>>()
const reviewing = ref<number>()
const entry = computed(() => {
  const { chapter, index, key, path } = props.source
  return findingEntry(chapter, index, key, path)
})
const report = computed(() => entry.value?.row)
const issue = computed(() => report.value?.issues?.[0])
const timed = computed(
  () => report.value?.issues?.filter((i) => i.at_s != null && Number.isFinite(i.at_s) && i.at_s >= 0) || [],
)
const heading = computed(() => {
  if (report.value?.ignored) return ui('Ignored finding', '已忽略的问题')
  if (entry.value?.kept) return ui('Kept take A', '已保留版本 A')
  if (issue.value) return issueName(issue.value.code)
  if (report.value?.state === 'unavailable') return ui('Recording unavailable', '录音不可用')
  if (report.value?.state === 'checked')
    return report.value.complete ? ui('No issues found', '未发现问题') : tr('Partial review')
  return ui('Check this line', '检查这句台词')
})
function silence() {
  player.value?.pause()
  context.value?.stop()
}
function start(withContext = false) {
  if (withContext) player.value?.pause()
  else context.value?.stop()
  props.source.pause()
  document
    .querySelectorAll<HTMLAudioElement>('.inbox audio, .preview-rate audio')
    .forEach((el) => el.pause())
}
// The inline inspector can share a window with the mix desk and review inbox.
// Their auditions use native players independent of the chapter transport.
function otherPlayback(event: Event) {
  if (event.target instanceof HTMLAudioElement && !event.target.closest('#line-review')) silence()
}
onMounted(() => document.addEventListener('play', otherPlayback, true))
onBeforeUnmount(() => document.removeEventListener('play', otherPlayback, true))
async function inspect() {
  const i = props.source.index
  reviewing.value = i
  try {
    await props.source.decision('review')
  } finally {
    if (reviewing.value === i) reviewing.value = undefined
  }
}
function pronunciation() {
  silence()
  return props.source.decision('notes', pronunciationTerm(props.source.text, report.value?.differences))
}
function action(kind: Parameters<LineSource['decision']>[0]) {
  silence()
  if (kind === 'review') return inspect()
  return props.source.decision(kind)
}
watch(
  () => props.source.index,
  () => {
    silence()
    reviewing.value = undefined
  },
)
watch(
  () => props.source.playing,
  (playing) => {
    if (playing) silence()
  },
)
</script>
<template>
  <nav :aria-label="tr('Inspector')">
    <button id="direct-line-tab" aria-controls="insp" :aria-pressed="!reviewer" @click="reviewer = false">
      <Sparkles :size="16" aria-hidden="true" />{{ ui('Director', '导演') }}
    </button>
    <button
      id="review-line-tab"
      aria-controls="line-review"
      :aria-pressed="reviewer"
      @click="reviewer = true"
    >
      <Headphones :size="16" aria-hidden="true" />{{ ui('Reviewer', '审听') }}
      <span v-if="issue && !entry?.kept && !report?.ignored" class="flag" :title="heading"></span>
    </button>
  </nav>
  <Teleport to="#line-identity">
    <div class="identity">
      <span class="dot" :style="{ background: source.color }"></span>
      <span class="name" :title="source.role">{{ source.role }}</span>
      <span class="index">{{ tr('Line {n}', { n: source.index + 1 }) }}</span>
      <button
        v-if="source.notes"
        data-studio-command="open_character_notes"
        data-requires-line
        class="ib"
        :aria-label="ui('Book memory', '本书记忆')"
        :title="ui('Book memory', '本书记忆')"
        :disabled="source.busy"
        @click="action('notes')"
      >
        <BookOpen :size="15" aria-hidden="true" />
      </button>
      <button
        class="ib"
        :aria-label="ui('Previous line in inspector', '查看上一句')"
        :disabled="!source.index"
        @click="source.adjacent(-1)"
      >
        <ChevronLeft :size="16" aria-hidden="true" />
      </button>
      <button
        class="ib"
        :aria-label="ui('Next line in inspector', '查看下一句')"
        :disabled="source.index >= source.count - 1"
        @click="source.adjacent(1)"
      >
        <ChevronRight :size="16" aria-hidden="true" />
      </button>
    </div>
  </Teleport>
  <Teleport v-if="reviewer" to="#line-review">
    <section :key="source.index">
      <template v-if="source.url">
        <div>
          <h3>{{ heading }}</h3>
          <p v-if="issue" class="advice">{{ source.advice(issue.code, report?.closer_voice) }}</p>
          <p v-else-if="!report" class="advice">
            {{
              ui(
                'Check the recording, wording and voice with the models available on this Mac.',
                '使用本机已安装的模型检查录音、台词和声音。',
              )
            }}
          </p>
        </div>
        <p class="script">{{ source.text }}</p>
        <p v-if="report?.heard && issue && report.heard !== source.text" class="heard">
          <strong>{{ ui('Heard', '识别结果') }}</strong> · {{ report.heard }}
        </p>
        <TakeAudio
          ref="player"
          :key="source.url"
          :url="source.url"
          :label="ui('Take A', '版本 A')"
          :badge="ui('In use', '使用中')"
          :caption="source.voice"
          @play="start()"
        />
        <div v-if="entry && timed.length" class="jump">
          <button
            v-for="(item, n) in timed"
            :key="n"
            class="tb"
            :title="source.advice(item.code, report?.closer_voice)"
            @click="player?.seek(Math.max(0, item.at_s! - 0.35))"
          >
            <Play :size="13" />{{ timed.length > 1 ? issueName(item.code) : tr('Listen at') }}
            {{ findingTime(entry, item.at_s!).label }}
          </button>
        </div>
        <FindingActions
          v-if="report && (issue || report.ignored) && !entry?.kept"
          inline
          :row="report"
          :notes="source.notes"
          :busy="source.busy || reviewing === source.index"
          @notes="pronunciation"
          @pause="silence"
        />
        <p v-if="report?.missing?.length" class="missing">{{ unavailable(report.missing) }}</p>
        <div class="actions">
          <button
            class="btn primary"
            :disabled="source.busy || reviewing === source.index"
            data-studio-command="check_selected_recording"
            data-requires-line
            @click="action('review')"
          >
            <span v-if="reviewing === source.index" class="spin"></span>
            <Headphones v-else :size="16" aria-hidden="true" />
            {{ reviewing === source.index ? tr('Listening on this Mac…') : tr('Review take') }}
          </button>
          <button
            v-if="source.book"
            class="btn"
            :disabled="source.busy"
            data-studio-command="compare_performances"
            data-requires-line
            @click="action('compare')"
          >
            {{ tr('Compare takes') }}
          </button>
          <ContextAudition
            ref="context"
            :neighbors="source.neighbors"
            :url="source.url"
            @play="start(true)"
          />
        </div>
        <div v-if="source.book" class="feedback">
          <p class="missing">
            {{
              source.feedbackOff
                ? ui('Feedback recording is off.', '已关闭反馈记录。')
                : ui(
                    'Likes and dislikes stay in the workspace log after book deletion. They are excluded from training.',
                    '点赞和点踩保存在工作区日志中，删书后仍保留，不用于训练。',
                  )
            }}
          </p>
          <button v-if="!source.feedbackOff" class="tb" :disabled="source.busy" @click="action('accept')">
            <ThumbsUp :size="14" aria-hidden="true" />{{ tr('Like take') }}
          </button>
          <button v-if="!source.feedbackOff" class="tb" :disabled="source.busy" @click="action('reject')">
            <ThumbsDown :size="14" aria-hidden="true" />{{ tr('Dislike take') }}
          </button>
          <button v-if="source.notes" class="tb" :disabled="source.busy" @click="action('notes')">
            {{ tr('Direction notes') }}
          </button>
        </div>
      </template>
      <template v-else>
        <h3>{{ source.busy ? tr('Generating…') : tr('Not generated yet.') }}</h3>
        <p class="script">{{ source.text }}</p>
        <button class="btn primary" :disabled="source.busy || !source.text.trim()" @click="source.generate">
          {{ tr('Generate') }}
        </button>
      </template>
    </section>
  </Teleport>
</template>
<style scoped>
:global(#line-tabs:empty),
:global(#line-identity:empty),
:global(#line-review:empty),
:global(#line-tabs:not(:empty) ~ #insptitle),
:global(#line-tabs:not(:empty) ~ #inspsub),
:global(#line-tabs:not(:empty) ~ .sp),
:global(#line-review:not(:empty) + #insp) {
  display: none;
}
:global(#line-tabs:not(:empty)) {
  flex: 1;
  min-width: 0;
  align-self: stretch;
}
:global(#line-review:not(:empty)) {
  flex: 1;
  overflow-y: auto;
}
nav,
nav button,
.identity,
.feedback,
.jump {
  display: flex;
  align-items: center;
}
nav {
  height: 100%;
}
nav button {
  min-width: 0;
  background: none;
  border: 0;
  height: 100%;
  flex: 1;
  justify-content: center;
  gap: 5px;
  color: var(--label2);
  font-weight: 550;
  position: relative;
}
nav button:hover {
  background: var(--hover);
}
nav button[aria-pressed='true'] {
  color: var(--accent-text);
}
nav button[aria-pressed='true']:after {
  content: '';
  position: absolute;
  inset: auto 3px -1px;
  height: 2px;
  background: var(--accent);
}
.dot,
.flag {
  width: 7px;
  height: 7px;
  flex: none;
  border-radius: 50%;
  background: var(--orange);
}
.flag {
  width: 6px;
  height: 6px;
  position: absolute;
  top: 7px;
  right: 5px;
}
.identity {
  color: var(--label2);
  font-size: 12px;
  font-weight: 500;
  padding: 11px 12px 5px 16px;
  font-variant-numeric: tabular-nums;
}
.name {
  min-width: 0;
  white-space: nowrap;
  text-overflow: ellipsis;
  overflow: hidden;
  margin: 0 6px;
}
.index {
  white-space: nowrap;
  margin-right: auto;
}
.index:before {
  content: '·';
  margin-right: 6px;
}
section {
  display: grid;
  gap: 14px;
  padding: 10px 16px 22px;
  overflow-wrap: anywhere;
  line-height: 1.5;
}
h3,
p {
  margin: 0;
}
h3 {
  font-size: 17px;
  font-weight: 620;
  line-height: 1.3;
  letter-spacing: -0.3px;
}
:global(#insp .line-quote) {
  margin: 0;
  overflow-wrap: anywhere;
  max-height: 100px;
  overflow: auto;
  white-space: pre-wrap;
}
.script,
:global(#insp .line-quote) {
  font:
    16px/1.4 Georgia,
    'Songti SC',
    serif;
  border-left: 2px solid var(--accent);
  padding-left: 10px;
}
.script,
.heard {
  max-height: 140px;
  overflow: auto;
  white-space: pre-wrap;
}
.heard,
.advice,
.missing {
  color: var(--label2);
}
.advice {
  margin-top: 6px;
}
.missing,
.feedback,
.jump,
.heard {
  font-size: 12px;
}
.feedback {
  flex-wrap: wrap;
  gap: 4px;
  border-top: 1px solid var(--sep);
  padding-top: 10px;
}
.actions {
  display: grid;
  gap: 8px;
}
.actions .btn,
section > .btn {
  height: auto;
  min-height: 34px;
  white-space: normal;
}
.jump {
  flex-wrap: wrap;
  justify-content: flex-start;
}
.jump .tb {
  color: var(--accent-text);
}
</style>
