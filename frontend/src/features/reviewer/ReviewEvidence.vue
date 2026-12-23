<script setup lang="ts">
import { computed } from 'vue'
import { AudioLines, Check, CircleDashed, Ear, Play, Square, Timer, TriangleAlert } from '@lucide/vue'
import { serverText } from '../../api/shared'
import { useStudio } from '../../stores/studio'
import ReviewReadings from './ReviewReadings.vue'
import ReviewApproach from './ReviewApproach.vue'
import {
  clock,
  coverage,
  label,
  maskingDips,
  reason,
  scoreSamples,
  undoMusic,
  type Report,
  type ReviewRole,
  type Finding,
  type MusicCue,
  type ScoreAction,
} from './outputReview'

const props = defineProps<{
  report: Report
  cue?: MusicCue
  playing: string
  busy: string
  canSave: boolean
  saving: boolean
}>()
const emit = defineEmits<{
  play: [id: string, at?: number, role?: ReviewRole]
  timeline: [id: string, at: number]
  score: [action: ScoreAction]
}>()
const studio = useStudio()
const L = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
const title = (name: string) => label(name, L)
const listening = (id: string) => props.playing === id || props.busy === id
const time = (at: number) => props.report.target.start_s + at
function seek(at: number) {
  emit('timeline', props.report.target.clip || '', time(at))
}
const missing = computed(() => Object.entries(props.report.missing))
const uncertain = computed(() => Object.entries(props.report.uncertain))
const scope = computed(() => coverage(props.report))
const samples = computed(() => scoreSamples(props.report))
const music = computed(() => (props.cue?.kind === 'music-break' ? props.cue.passage : undefined))
const duck = computed(() => (props.cue?.kind === 'music-duck' ? props.cue.passage : undefined))
const dips = computed(() => duck.value && maskingDips(props.report.evidence.masking, L))
const repair = computed(() => props.cue?.repair)
const passage = computed(() => props.cue?.passage)
const musicTitle = computed(() =>
  music.value
    ? title('music_break') + ' · ' + music.value.name
    : repair.value?.state === 'undo'
      ? L('Music lowered behind dialogue', '已降低对白处的配乐音量')
      : L('Lower music behind dialogue', '降低对白处的配乐音量'),
)
const checkedLabel = (key: string) =>
  key === 'quality' && samples.value.length
    ? L('Speech quality (excerpts only)', '语音质量（仅抽样片段）')
    : title(key)
const scoreModel = computed(() =>
  /utmos/i.test(props.report.models['score_quality/1']) ? 'UTMOS' : title('quality'),
)
const scoreRoles = computed(() => {
  const ev = props.report.evidence.quality
  const paired = props.report.target.source && ev && typeof ev === 'object' && typeof ev.source === 'number'
  return paired ? (['source', 'target'] as const) : (['target'] as const)
})
const heading = computed(() => {
  if (scope.value === 'none') return L('No checks completed', '未完成任何检查')
  if (props.report.findings.length) return title(props.report.recommendation)
  if (missing.value.length) return L('Partial review', '仅完成部分检查')
  return title(scope.value === 'partial' ? 'ask' : props.report.recommendation)
})
// The audition endpoint includes two seconds of lead-in. Request the exact
// eight-second window used by the quality model for either side of a pair.
function playSample(role: 'target' | 'source', index: number, start: number) {
  emit('play', role + index, start + 2, role)
}
const metrics = computed(() => {
  const values: { key: string; value: string }[] = []
  const add = (name: string, k: string, key: string, unit = '', digits = 1) => {
    const ev = props.report.evidence[name]
    const x = ev && typeof ev === 'object' ? ev[k] : undefined
    if (typeof x === 'number' && Number.isFinite(x)) values.push({ key, value: x.toFixed(digits) + unit })
  }
  add('duration', 'seconds', title('duration'), ' s', 2)
  add('loudness', 'integrated_lufs', title('loudness'), ' LUFS')
  add('loudness', 'range_lu', L('Range', '响度范围'), ' LU')
  add('loudness', 'true_peak_dbtp', L('True peak', '真峰值'), ' dBTP')
  add('mix', 'peak_before_limit_db', L('Before limiter', '限幅前峰值'), ' dBFS')
  add('masking', 'median_margin_db', L('Median dialogue margin', '对白余量中位数'), ' dB')
  if (!props.report.evidence.loudness) add('signal', 'peak_db', L('Peak', '峰值'), ' dBFS')
  if (props.report.evidence.voice_change) {
    add('voice_change', 'before', L('Source to reference', '原音与参考音色相似度'), '', 2)
    add('voice_change', 'after', L('Output to reference', '输出与参考音色相似度'), '', 2)
  } else add('speaker', 'similarity', L('Similarity', '相似度'), '', 2)
  add('pace', 'rate', title('pace'), L(' units/min', ' 单位/分钟'), 0)
  add('speakers', 'count', title('speakers'), '', 0)
  add('sync', 'delta_s', L('Cue offset', '提示点偏差'), ' s', 2)
  add(
    'quality',
    'source',
    samples.value.length ? L('Source median', '原音评分中位数') : L('Source score', '原音评分'),
    '',
    2,
  )
  add(
    'quality',
    'score',
    samples.value.length
      ? L('Output median', '输出评分中位数')
      : scoreRoles.value.length === 2
        ? L('Output score', '输出评分')
        : L('Speech score', '语音评分'),
    '',
    2,
  )
  add('retained', 'seconds', L('Audio compared', '已对比音频'), ' s', 2)
  const retained = props.report.evidence.retained
  if (typeof retained === 'object' && retained?.level_changes)
    add('retained', 'level_changes', L('Level edits checked', '已核实音量调整'), '', 0)
  add('joins', 'boundaries', title('joins'), '', 0)
  add('stereo', 'right_minus_left_db', L('Right − left', '右声道 − 左声道'), ' dB')
  add('continuity', 'level_delta_db', L('Level change', '音量变化'), ' dB')
  return values
})
const detailLabels: Record<string, [string, string]> = {
  terms: ['Missing', '缺少'],
  removed: ['Removed', '已移除'],
  added: ['Added', '已添加'],
  expected: ['Expected', '预期'],
  observed: ['Found', '实际'],
  delta_s: ['Difference (s)', '偏差（秒）'],
  difference_db: ['Difference (dB)', '偏差（分贝）'],
  gain_db: ['Available gain (dB)', '可用增益（分贝）'],
  true_peak_dbtp: ['True peak (dBTP)', '真峰值（dBTP）'],
  start_delta_s: ['Start offset (s)', '起点偏差（秒）'],
  length_delta_s: ['Duration difference (s)', '时长偏差（秒）'],
  hz: ['Frequency (Hz)', '频率（赫兹）'],
  speaker: ['Speaker', '说话人'],
  clip: ['Clip', '片段'],
  count: ['Count', '数量'],
  median_margin_db: ['Dialogue margin (dB)', '对白余量（分贝）'],
  margin_db: ['Dialogue margin (dB)', '对白余量（分贝）'],
  affected_s: ['Affected (s)', '受影响时长（秒）'],
  minimum_reduction_db: ['Minimum peak reduction (dB)', '峰值衰减下限（分贝）'],
  target_lufs: ['Target (LUFS)', '目标（LUFS）'],
}
function changedWords(details: Record<string, unknown>) {
  const ev = props.report.evidence.transcript
  const diffs = ev && typeof ev === 'object' && ev.differences
  const first = !details.basis && Array.isArray(diffs) && diffs[0]
  const parts: string[] = []
  if (details.basis === 'source_words') parts.push(title('source_words'))
  if (details.basis === 'source_audio') parts.push(L('Source recognition', '原音识别结果'))
  const show = (words: unknown, caption: string) => {
    if (Array.isArray(words) && words.length)
      parts.push(
        caption +
          '“' +
          words
            .slice(0, 12)
            .join(' ')
            .replace(/([\u3400-\u9fff]) (?=[\u3400-\u9fff])/g, '$1') +
          '”',
      )
  }
  show(details.removed ?? first?.expected, L('Possibly missing ', '可能缺少'))
  show(details.added ?? first?.heard, L('Possibly added ', '可能多出'))
  return parts.join(' · ')
}
function facts(issue: Finding) {
  const details = issue.evidence
  if (issue.code === 'words' || issue.code === 'content_changed') return changedWords(details)
  return Object.entries(details)
    .flatMap(([key, v]) => {
      if (key === 'channel' && v === 'left') return [L('Left channel', '左声道')]
      if (key === 'channel' && v === 'right') return [L('Right channel', '右声道')]
      const value = Array.isArray(v) ? v.join(', ') : typeof v === 'number' ? Number(v.toFixed(2)) : v
      return detailLabels[key] && value !== '' && (typeof value === 'number' || typeof value === 'string')
        ? [L(...detailLabels[key]) + ' ' + value]
        : []
    })
    .join(' · ')
}
</script>
<template>
  <section class="result-list" data-output-result :data-coverage="scope">
    <div class="output-title" aria-live="polite">
      <div>
        <p class="overline">{{ title(report.workflow) }}</p>
        <h2>{{ heading }}</h2>
      </div>
      <span v-if="report.findings.length" class="result-count">{{ report.findings.length }}</span>
    </div>
    <div class="before-after">
      <template v-for="role in ['source', 'reference', 'target'] as const" :key="role">
        <button
          v-if="role === 'target' || report.target[role]"
          type="button"
          class="btn"
          :aria-pressed="listening(role)"
          @click="emit('play', role, 0, role)"
        >
          <component :is="listening(role) ? Square : Play" :size="12" fill="currentColor" />
          {{
            role === 'target'
              ? L('Output', '输出')
              : role === 'source'
                ? report.workflow === 'sfx'
                  ? L('Dialogue stem', '对白分轨')
                  : L('Source', '原音')
                : L('Voice reference', '音色参考')
          }}
        </button>
      </template>
    </div>
    <div v-if="metrics.length" class="review-values">
      <div v-for="item of metrics" :key="item.key">
        <span>{{ item.key }}</span><b>{{ item.value }}</b>
      </div>
    </div>
    <ReviewApproach
      v-if="report.evidence.approach"
      :proof="report.evidence.approach"
      :start="report.target.start_s"
      :active="playing || busy"
      @play="(id, at) => emit('play', id, at, 'context')"
    />
    <div
      v-if="cue"
      class="score-samples"
      role="group"
      :aria-label="musicTitle"
      :data-music-break="music ? (music.clear ? 'clear' : 'overlap') : undefined"
      :data-music-duck="cue.kind === 'music-duck' ? repair?.state : undefined"
      :data-score-repair="repair?.state"
    >
      <h3>{{ musicTitle }}</h3>
      <p v-if="duck">
        {{ duck.name }} · −{{ Number(duck.reduction_db.toFixed(2)) }} dB · {{ clock(duck.start_s) }} –
        {{ clock(duck.end_s) }}
      </p>
      <p v-if="dips" data-mask-dips>{{ dips }}</p>
      <p v-if="music">
        {{
          music.clear
            ? L('Below threshold throughout', '全程低于阈值')
            : L('Music reached the threshold', '音乐达到阈值')
        }}
        · {{ clock(music.start_s) }} – {{ clock(music.end_s) }}
      </p>
      <small v-if="music">
        {{ L('Music tracks before limiting', '限幅前的音乐轨') }} ·
        {{
          music.max_rms_dbfs == null
            ? L('Silent', '静音')
            : L('Loudest window ', '最高窗内电平 ') + music.max_rms_dbfs.toFixed(1) + ' dBFS RMS'
        }}
        ·
        {{
          L('Threshold ', '阈值 ') +
          music.threshold_dbfs +
          ' dBFS RMS / ' +
          Math.round(music.window_s * 1000) +
          ' ms'
        }}
      </small>
      <p v-if="repair?.state === 'blocked'">{{ reason(repair.reason, L, cue.kind) }}</p>
      <p v-else-if="repair?.state === 'preview'">
        <template v-if="music">{{ repair.name }} · </template>{{ Math.round(repair.fade_s * 1000) }}
        {{
          L(
            'ms fades on either side. Listen to B before saving a new music take.',
            '毫秒淡出和淡入。请先试听 B，再保存新配乐版本。',
          )
        }}
      </p>
      <div v-if="passage" class="before-after">
        <button
          type="button"
          class="btn"
          :aria-pressed="listening('score-current')"
          :disabled="saving"
          @click="emit('play', 'score-current', passage.start_s)"
        >
          <component :is="listening('score-current') ? Square : Play" :size="12" fill="currentColor" />
          {{
            repair?.state === 'preview'
              ? L('A · Current mix', 'A · 当前混音')
              : duck
                ? L('Listen to current mix', '试听当前混音')
                : L('Listen near ', '在此复听 ') + clock(passage.start_s)
          }}
        </button>
        <button
          v-if="repair?.state === 'preview'"
          type="button"
          class="btn"
          :aria-pressed="listening('score-preview')"
          :disabled="saving"
          @click="emit('play', 'score-preview', passage.start_s)"
        >
          <component :is="listening('score-preview') ? Square : Play" :size="12" fill="currentColor" />
          {{ duck ? L('B · Quieter music', 'B · 降低配乐音量') : L('B · Music break', 'B · 配乐留白') }}
        </button>
        <button
          type="button"
          class="btn"
          :disabled="saving"
          @click="emit('timeline', passage.clip, passage.start_s)"
        >
          <Timer :size="13" />{{ L('Show on timeline', '在时间线上查看') }}
        </button>
        <button
          v-if="repair?.state === 'preview'"
          type="button"
          class="btn primary"
          :disabled="!canSave || saving || !!busy"
          @click="emit('score', 'apply')"
        >
          {{ saving ? L('Saving…', '保存中…') : L('Save music take', '保存新配乐版本') }}
        </button>
        <button
          v-if="repair?.state === 'undo'"
          type="button"
          class="btn"
          :disabled="saving || !!busy"
          @click="emit('score', 'undo')"
        >
          {{ undoMusic(cue.kind, L) }}
        </button>
      </div>
    </div>
    <div v-if="samples.length" class="score-samples">
      <h3>{{ scoreModel }} · {{ samples.length }} × 8 s</h3>
      <p>
        {{
          L(
            'The median uses only these excerpts. Times are relative to each clip.',
            '中位数仅根据以下片段计算，时间从各自片头算起。',
          )
        }}
      </p>
      <div v-for="role of scoreRoles" :key="role" class="before-after">
        <small>{{ role === 'source' ? L('Source', '原音') : L('Output', '输出') }}</small>
        <button
          v-for="(start, i) in samples"
          :key="i"
          type="button"
          class="btn"
          :aria-pressed="listening(role + i)"
          :aria-label="
            (role === 'source'
              ? L('Source excerpt at ', '原音片段 ')
              : L('Output excerpt at ', '输出片段 ')) + clock(start)
          "
          @click="playSample(role, i, start)"
        >
          <component :is="listening(role + i) ? Square : Play" :size="11" fill="currentColor" />
          {{ clock(start) }}
        </button>
      </div>
    </div>
    <ReviewReadings :report="report" />
    <div v-for="(issue, i) of report.findings" :key="i" class="output-finding" :data-finding="issue.code">
      <button
        class="play-issue"
        type="button"
        :aria-label="L('Listen near ', '在此复听 ') + clock(time(issue.at_s ?? 0))"
        :aria-pressed="listening('issue' + i)"
        @click="
          emit('play', 'issue' + i, issue.at_s ?? 0, issue.check === 'approach' ? 'context' : 'target')
        "
      >
        <component :is="listening('issue' + i) ? Square : Play" :size="12" fill="currentColor" />
      </button>
      <div>
        <strong
          ><TriangleAlert :size="13" />
          {{ title(issue.code === 'dropout' ? issue.code : issue.check) }}</strong
        >
        <p>{{ serverText(issue.message) }}</p>
        <small v-if="issue.code === 'dropout' && issue.at_s != null && issue.end_s != null">
          {{ Math.round((issue.end_s - issue.at_s) * 1000) }} ms
        </small>
        <small v-if="facts(issue)">{{ facts(issue) }}</small>
        <div
          v-if="report.target.source && typeof issue.evidence.source_at_s === 'number'"
          class="before-after"
        >
          <button
            type="button"
            class="btn"
            :aria-pressed="listening('prior' + i)"
            @click="emit('play', 'prior' + i, issue.evidence.source_at_s, 'source')"
          >
            <component :is="listening('prior' + i) ? Square : Play" :size="11" fill="currentColor" />
            {{ L('Source ', '原音 ') + clock(issue.evidence.source_at_s) }}
          </button>
        </div>
      </div>
      <button
        type="button"
        class="review-stamp"
        :title="L('Show on timeline', '在时间线上查看')"
        @click="seek(issue.at_s ?? 0)"
      >
        <Timer :size="13" />{{ issue.at_s != null ? clock(time(issue.at_s)) : L('Timeline', '时间线') }}
      </button>
    </div>
    <p
      v-if="scope === 'complete' && !report.findings.length && report.recommendation === 'accept'"
      class="quiet"
    >
      <Check :size="14" />{{ L('No issues found in the checks that ran.', '已完成的检查没有发现问题。') }}
    </p>
    <div v-if="uncertain.length" class="scope-note">
      <h3><Ear :size="14" />{{ L('Needs your judgment', '需要你判断') }}</h3>
      <p v-for="[key, why] of uncertain" :key="key">{{ title(key) }} · {{ reason(why, L) }}</p>
    </div>
    <div v-if="missing.length" class="scope-note">
      <h3><CircleDashed :size="14" />{{ L('Not checked', '尚未检查') }}</h3>
      <p v-for="[key, why] of missing" :key="key">{{ title(key) }} · {{ reason(why, L) }}</p>
    </div>
    <div v-if="report.checked.length || Object.keys(report.models).length" class="scope-note">
      <template v-if="report.checked.length">
        <h3><AudioLines :size="14" />{{ L('Checked', '已检查') }}</h3>
        <p>{{ report.checked.map(checkedLabel).join(' · ') }}</p>
      </template>
      <details v-if="Object.keys(report.models).length">
        <summary>{{ L('Local models', '本地模型') }}</summary>
        <p v-for="(model, check) in report.models" :key="check">{{ title(check) }} · {{ model }}</p>
      </details>
    </div>
  </section>
</template>
