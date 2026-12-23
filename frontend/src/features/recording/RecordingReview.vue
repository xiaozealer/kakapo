<script setup lang="ts">
import { computed, watch } from 'vue'
import {
  AudioLines,
  Check,
  ChevronLeft,
  ChevronRight,
  CircleCheck,
  CircleDashed,
  Headphones,
  LockKeyhole,
  RotateCcw,
  Square,
  TriangleAlert,
  UsersRound,
} from '@lucide/vue'
import { useStudio } from '../../stores/studio'
import TakeAudio from '../../components/TakeAudio.vue'
import ReviewPassages from './ReviewPassages.vue'
import { seconds } from '../timeline/transcript'
import { useRecordingReview, type ReviewProps, type Entry } from './useRecordingReview'

const props = defineProps<ReviewProps>()
const emit = defineEmits<{
  count: [n: number]
  selection: [id?: string]
  report: [issues: { id: string; title: string; detail: string }[]]
  timeline: [id: string, at: number]
}>()
const studio = useStudio()
const ui = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
const {
  rows,
  list,
  selected,
  current,
  position,
  scope,
  open,
  kept,
  busy,
  heard,
  urls,
  error,
  result,
  check,
  select,
  commit,
  stop,
  pause,
  listening,
} = useRecordingReview(props)
const pending = computed(() => rows.value.filter((r) => r.state === 'waiting').length)
const item = computed(() => current.value?.row)
watch(item, (row) => emit('selection', row?.id), { immediate: true })
const report = computed(() => item.value?.review)
const issue = computed(() => current.value?.issue)
const affected = computed(() => {
  const finding = issue.value
  if (!finding) return ''
  const duration =
    scope.value === 'passage'
      ? finding.ends[position.value] - finding.examples[position.value]
      : finding.seconds
  return duration.toFixed(1)
})
const timelineTime = (entry: Entry, at = entry.issue?.at_s ?? entry.row.from) =>
  entry.row.start + at - entry.row.from
const sourceTime = (entry: Entry, at?: number) => seconds(timelineTime(entry, at))
const db = (value: number) => value.toFixed(1) + ' dB'
const speaker = (name: string) =>
  /^\d+$/.test(name) ? ui('Speaker ', '说话人 ') + (Number(name) + 1) : name
function title(e: Entry) {
  if (kept.value.has(e.key)) return ui('Kept original', '已保留原录音')
  if (e.issue) {
    if (e.issue.code === 'quiet')
      return ui('Quiet speaker', '说话声偏轻') + ' · ' + speaker(e.issue.speaker)
    if (e.issue.code === 'saturation') return ui('Possible clipping', '可能存在削波')
    if (e.issue.code === 'hum') return e.issue.hz + ui(' Hz hum', ' Hz 嗡鸣')
    return ui('No audible signal', '未检测到声音')
  }
  if (e.row.state === 'locked') return ui('Locked track', '音轨已锁定')
  if (e.row.state === 'muted') return ui('Outside the current mix', '未加入当前混音')
  if (e.row.state === 'missing') return ui('No finished take', '没有可用录音')
  if (e.row.state === 'failed') return ui('Check unavailable', '无法检查')
  if (e.row.state === 'waiting') return ui('Not checked', '尚未检查')
  if (e.row.review?.undo) return ui('Levels adjusted', '音量已调整')
  if (e.row.review?.speakers !== 'checked') return ui('Signal checked', '已检查音频信号')
  return ui('No issue detected', '未发现问题')
}
function detail(e: Entry) {
  return e.row.name + ' · ' + sourceTime(e)
}
watch(
  [open, busy, () => studio.lang],
  () => {
    if (busy.value) return
    const byClip = new Map<string, Entry>()
    for (const e of open.value) {
      if (!byClip.has(e.row.id) || e.issue?.gain_db) byClip.set(e.row.id, e)
    }
    emit('count', open.value.length)
    emit(
      'report',
      [...byClip.values()].map((e) => ({ id: e.row.id, title: title(e), detail: detail(e) })),
    )
  },
  { immediate: true },
)
const explaining = computed(() => {
  const f = issue.value
  if (!f) return ''
  if (f.code === 'quiet') {
    const difference = db(f.difference_db)
    const reference = speaker(f.reference)
    return ui(
      'This voice averages ' + difference + ' below ' + reference + ' in the recording.',
      '该说话人的平均音量比 ' + reference + ' 低 ' + difference + '。',
    )
  }
  if (f.code === 'hum')
    return ui(
      'A low tone persists through the recording. Listen for hum before using noise reduction.',
      '录音中持续存在低频音。请先复听，再决定是否降噪。',
    )
  if (f.code === 'saturation')
    return ui(
      'The source reaches full scale. Lowering the playback level cannot restore distorted speech.',
      '源录音已达到满幅。降低播放音量无法恢复已失真的语音。',
    )
  return ui('Check the source recording and trim points.', '请检查源录音和裁剪位置。')
})
const missing = computed(() => {
  switch (report.value?.speakers) {
    case 'invalid':
      return ui('Speaker timestamps need checking.', '请核对说话时间。')
    case 'unavailable':
      return ui(
        'No available local speaker model finished this check. Check the model and project policy.',
        '本地模型未能完成说话人区分。请检查模型及项目使用限制。',
      )
    case 'insufficient':
      return ui(
        'Two voices need at least one second of separate speech each.',
        '至少需要两人分别独立说话一秒。',
      )
    case 'absent':
      return ui('Speaker levels have not been compared.', '尚未比较说话人音量。')
    default:
      return ''
  }
})
</script>
<template>
  <section
    data-recording-review
    class="recording-review"
    :aria-label="ui('Review recordings', '复听录音')"
    @keydown.esc="pause"
  >
    <div class="recording-list">
      <div class="heading">
        <div>
          <h2>{{ ui('Review recordings', '复听录音') }}</h2>
          <p role="status">
            <template v-if="busy === 'scan'"
              >{{ ui('Checking audio', '正在检查音频') }} · {{ rows.length - pending }} /
              {{ rows.length }}</template
            >
            <template v-else
              >{{ ui('Clips', '片段') }} {{ rows.length }} · {{ ui('Open', '待处理') }}
              {{ open.length }}</template
            >
          </p>
        </div>
        <button v-if="busy === 'scan'" data-studio-command="stop_recording_scan" class="btn" @click="stop">
          <Square :size="12" />{{ ui('Stop', '停止') }}
        </button>
        <button v-else-if="rows.length" class="btn" :disabled="!!busy" @click="check()">
          <RotateCcw :size="13" />{{ ui('Check again', '重新检查') }}
        </button>
      </div>
      <div v-if="!list.length" class="intro">
        <Headphones :size="24" />{{
          ui(
            'Import a recording on a speech or video reference track to check it here.',
            '导入语音或视频参考音轨的录音，即可在此检查。',
          )
        }}
      </div>
      <button
        v-for="entry in list"
        :key="entry.key"
        :data-clip-review="entry.row.id"
        class="finding"
        :aria-pressed="selected === entry.key"
        :disabled="!!busy"
        @click="select(entry)"
      >
        <span class="stamp" :class="{ attention: entry.issue && !kept.has(entry.key) }">
          <LockKeyhole v-if="entry.row.state === 'locked'" :size="16" />
          <CircleCheck
            v-else-if="kept.has(entry.key) || (entry.row.review?.undo && !entry.issue)"
            :size="16"
          />
          <TriangleAlert v-else-if="entry.issue || entry.row.error" :size="16" />
          <AudioLines v-else-if="entry.row.review" :size="16" />
          <CircleDashed v-else :size="16" />
        </span>
        <span class="entry-copy">
          <span>{{ detail(entry) }}</span>
          <strong>{{ title(entry) }}</strong>
          <span v-if="entry.issue?.gain_db && !kept.has(entry.key)"
            >{{ ui('Preview', '试听') }} +{{ db(entry.issue.gain_db) }}</span
          >
        </span>
        <ChevronRight :size="15" />
      </button>
      <ReviewPassages
        v-if="current && item && issue?.ends.length && !kept.has(current.key)"
        :key="current.key"
        :row="item"
        :issue="issue"
        :disabled="!!busy"
        v-model="position"
      />
    </div>
    <aside class="listen" v-if="rows.length">
      <div v-if="busy === 'scan' || busy === 'identify'" class="intro" role="status">
        <span class="spin" />{{
          busy === 'identify'
            ? ui('Identifying speakers locally…', '正在本机区分说话人…')
            : ui('Checking recordings…', '正在检查录音…')
        }}
      </div>
      <template v-else-if="current && item">
        <div>
          <p>{{ item.name }}</p>
          <h3>{{ title(current) }}</h3>
        </div>
        <p v-if="error || item.error" role="alert">{{ error || item.error }}</p>
        <p v-if="busy" role="status">{{ ui('Updating the selected take…', '正在更新所选录音…') }}</p>
        <p v-if="result?.take === item.take" class="success" role="status">
          {{
            result.rms == null
              ? ui('Original restored.', '已恢复原录音。')
              : ui('New take saved. Verified speaker level ', '已保存新录音。实测说话人音量 ') +
                db(result.rms) +
                'FS'
          }}
        </p>
        <template v-if="report?.undo">
          <button class="btn" :disabled="!!busy" @click="commit('undo')">
            <RotateCcw :size="14" />{{ ui('Undo level change', '撤销音量调整') }}
          </button>
        </template>
        <button v-if="kept.has(current.key)" class="btn" @click="kept.delete(current.key)">
          {{ ui('Reopen finding', '重新复听') }}
        </button>
        <template v-else-if="issue">
          <p>{{ explaining }}</p>
          <div class="passages">
            <span>{{ sourceTime(current, issue.examples[position]) }}</span>
            <template v-if="issue.examples.length > 1">
              <button
                class="ib"
                :disabled="!position || !!busy"
                :aria-label="ui('Previous passage', '上一处')"
                @click="position--"
              >
                <ChevronLeft :size="15" />
              </button>
              {{ position + 1 }} / {{ issue.examples.length }}
              <button
                class="ib"
                :disabled="position + 1 === issue.examples.length || !!busy"
                :aria-label="ui('Next passage', '下一处')"
                @click="position++"
              >
                <ChevronRight :size="15" />
              </button>
            </template>
          </div>
          <div v-if="urls.length" class="auditions">
            <TakeAudio
              :key="urls[0]"
              :url="urls[0]"
              :normalize="false"
              :label="ui('Take A', '录音 A')"
              :caption="ui('Original', '原录音')"
              :badge="ui('In use', '使用中')"
              @play="listening($event, false)"
            />
            <TakeAudio
              v-if="urls[1]"
              :key="urls[1]"
              :url="urls[1]"
              :normalize="false"
              accent
              :label="ui('Take B', '录音 B')"
              :caption="'+' + db(issue.gain_db)"
              :badge="ui('Suggested', '建议')"
              @play="listening($event, true)"
            />
          </div>
          <template v-if="issue.gain_db">
            <div
              v-if="issue.examples.length > 1"
              class="scope"
              role="group"
              :aria-label="ui('Apply level change to', '调整范围')"
            >
              <button
                data-studio-command="select_speaker_repair_scope"
                :disabled="!!busy"
                :aria-pressed="scope === 'speaker'"
                @click="scope = 'speaker'"
              >
                {{ ui('All passages', '全部片段') }} · {{ issue.examples.length }}
              </button>
              <button
                data-studio-command="select_passage_repair_scope"
                :disabled="!!busy"
                :aria-pressed="scope === 'passage'"
                @click="scope = 'passage'"
              >
                {{ ui('This passage', '当前片段') }}
              </button>
            </div>
            <p>
              {{
                ui(
                  'Adjust ' + affected + ' s of solo speech. Detected overlaps stay unchanged.',
                  '调整 ' + affected + ' 秒的单人语音，保留已检测到的重叠语音。',
                )
              }}
            </p>
            <button class="btn primary" :disabled="!heard || !!busy" @click="commit('apply')">
              <Check :size="15" />{{ ui('Use take B', '使用录音 B') }}
            </button>
            <p v-if="!heard && !error && !busy" class="hint">
              {{ ui('Play B before saving a new take.', '保存新录音前请先试听 B。') }}
            </p>
          </template>
          <p v-else-if="issue.code === 'quiet'">
            {{ ui('Too little headroom to raise this voice safely.', '峰值余量不足，无法安全提高音量。') }}
          </p>
          <button class="tb keep" :disabled="!!busy" @click="kept.add(current.key)">
            {{ ui('Keep take A', '保留录音 A') }}
          </button>
        </template>
        <template v-if="report">
          <div class="measurements">
            <strong>{{ ui('Source levels', '源录音音量') }}</strong>
            <div class="level">
              <span>{{ ui('Peak', '峰值') }}</span>{{ db(report.signal.peak_db) }}FS
            </div>
            <div class="level" v-for="(level, key) in report.levels" :key="key">
              <span>{{ speaker(String(key)) }} · RMS</span>{{ db(level.rms_db) }}FS
            </div>
            <p v-if="missing">{{ missing }}</p>
            <p v-if="report.model">{{ report.model }}</p>
            <p v-if="report.overlap_s">
              {{ ui('Excluded overlapping speech', '已排除重叠语音') }} ·
              {{ report.overlap_s.toFixed(2) }} s
            </p>
          </div>
          <button
            v-if="missing && issue?.code !== 'silent'"
            class="btn"
            :disabled="!!busy"
            data-studio-command="identify_recording_speakers"
            @click="check(item)"
          >
            <UsersRound :size="15" />{{ ui('Identify speakers', '区分说话人') }}
          </button>
        </template>
        <button
          class="link"
          :disabled="!!busy"
          @click="emit('timeline', item.id, timelineTime(current, issue?.examples[position]))"
        >
          {{ ui('Show on timeline', '在时间线上查看') }}
        </button>
      </template>
      <p v-else>{{ ui('Choose a recording or check again.', '请选择录音或重新检查。') }}</p>
    </aside>
  </section>
</template>
<style scoped>
.recording-review {
  display: grid;
  height: 100%;
  min-height: 0;
  grid-template-columns: minmax(0, 1fr) clamp(272px, 35%, 344px);
  container: recordings / inline-size;
  color: var(--label);
}
.recording-list,
.listen {
  min-width: 0;
  overflow: auto;
  overflow-wrap: anywhere;
  padding: 20px;
}
.recording-list:only-child {
  grid-column: 1/-1;
}
.heading,
.finding,
.passages,
.level {
  display: flex;
  align-items: center;
  gap: 8px;
}
.heading {
  justify-content: space-between;
  flex-wrap: wrap;
  margin: 0 2px 16px;
}
.recording-review :is(h2, h3, p) {
  margin: 0;
}
.recording-review h2 {
  font-size: 21px;
  font-weight: 630;
  letter-spacing: -0.5px;
}
.recording-review h3 {
  font-size: 17px;
  font-weight: 610;
  margin-top: 4px;
}
.recording-review p {
  color: var(--label2);
  line-height: 1.5;
}
.heading p,
.entry-copy > span,
.measurements,
.passages,
.hint {
  font-size: 12px;
  color: var(--label2);
}
.intro {
  display: grid;
  justify-items: center;
  gap: 12px;
  padding: 48px 8px;
  color: var(--label2);
  text-align: center;
}
.finding {
  width: 100%;
  padding: 13px 12px;
  gap: 12px;
  text-align: left;
  border: 1px solid transparent;
  border-bottom-color: var(--sep);
  background: none;
}
.finding[aria-pressed='true'] {
  background: var(--sel);
  border-color: var(--sel-edge);
  border-radius: 9px;
}
.finding:hover:not([aria-pressed='true']) {
  background: var(--hover);
}
.stamp {
  display: grid;
  place-items: center;
  background: var(--fill);
  color: var(--label2);
  border-radius: 8px;
  width: 32px;
  height: 32px;
  flex: none;
}
.stamp.attention {
  color: var(--orange);
  background: color-mix(in srgb, var(--orange) 11%, transparent);
}
.entry-copy {
  display: grid;
  gap: 3px;
  flex: 1;
  min-width: 0;
}
.entry-copy strong {
  font-weight: 590;
}
.listen {
  background: var(--insp);
  border-left: 1px solid var(--sep);
  display: flex;
  flex-direction: column;
  gap: 13px;
  padding: 18px 16px;
}
.listen > * {
  flex: none;
}
.listen .btn {
  min-height: 34px;
  height: auto;
  white-space: normal;
}
.listen .keep {
  justify-content: center;
}
.scope {
  display: flex;
  gap: 2px;
  background: var(--fill2);
  border-radius: 8px;
  padding: 3px;
}
.scope button {
  font-size: 12px;
  flex: 1;
  min-width: 0;
  min-height: 28px;
  padding: 4px 3px;
  border: none;
  border-radius: 6px;
  background: none;
  color: var(--label2);
}
.scope button[aria-pressed='true'] {
  background: var(--win);
  color: var(--label);
  font-weight: 550;
  box-shadow: var(--control-edge);
}
.listen .hint {
  text-align: center;
  margin-top: -7px;
}
.passages {
  font-variant-numeric: tabular-nums;
  gap: 4px;
}
.passages span {
  margin-right: auto;
}
.auditions {
  display: grid;
  gap: 7px;
  min-width: 0;
}
.measurements {
  border-top: 1px solid var(--sep);
  padding-top: 12px;
  display: grid;
  gap: 8px;
}
.measurements strong {
  color: var(--label);
}
.level {
  justify-content: space-between;
  font-variant-numeric: tabular-nums;
  flex-wrap: wrap;
}
.listen [role='alert'] {
  color: var(--red);
}
.listen .success {
  color: var(--green);
}
.listen .link {
  font-size: 12px;
}
@container recordings (max-width:600px) {
  .recording-list,
  .listen {
    grid-column: 1/-1;
    padding: 14px 12px;
  }
  .recording-list:not(:only-child) {
    max-height: 32vh;
  }
  .listen {
    border-top: 1px solid var(--sep);
    border-left: none;
  }
  .heading {
    margin-bottom: 8px;
  }
  .finding {
    padding: 9px 8px;
  }
}
@media (pointer: coarse) {
  .recording-review button {
    min-height: 42px;
  }
  .passages button {
    width: 42px;
  }
}
</style>
