<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { AudioLines, ChevronDown, Headphones, RefreshCw, ShieldCheck } from '@lucide/vue'
import { useStudio } from '../../stores/studio'
import { session } from '../recording/recordingReview'
import ReviewEvidence from './ReviewEvidence.vue'
import { canLevel, clock, label, undoMusic, type ScoreAction } from './outputReview'
import { useOutputReview } from './useOutputReview'
import './output.css'

const props = defineProps<{ projectId: string; revision: string; kind: string; clipId: string }>()
const emit = defineEmits<{
  timeline: [id: string, at: number]
  recording: [id: string]
  selection: [id?: string]
}>()
const player = ref<HTMLAudioElement>()
const confirmation = ref<HTMLElement>()
const studio = useStudio()
const L = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
const title = (key: string) => label(key, L)
const {
  options,
  workflow,
  target,
  source,
  reference,
  brief,
  report,
  cue,
  canSave,
  receipt,
  saving,
  score,
  busy,
  error,
  playing,
  profile,
  has,
  clips,
  selected,
  sources,
  musicLines,
  canSource,
  canReview,
  reload,
  choose,
  check,
  play,
  stop,
  cancel,
} = useOutputReview(props, player)
watch(selected, (clip) => emit('selection', clip?.clip), { immediate: true })
async function commitScore(action: ScoreAction) {
  const initiator = document.activeElement
  await score(action)
  await nextTick()
  if (
    (!initiator?.isConnected || document.activeElement === initiator) &&
    (document.activeElement === document.body || document.activeElement === initiator)
  )
    confirmation.value?.focus({ preventScroll: true })
}
const extra = computed(
  () =>
    ['terms', 'speakers', 'sync', 'loudness', 'stereo', 'performance', 'transcript'].some(has) ||
    profile.value?.judgment.length,
)
const roles = computed(() =>
  (['source', 'reference'] as const).filter((k) => (k === 'source' ? canSource.value : has('speaker'))),
)
const sourceTag = (n: number, current: boolean) =>
  L('Take ', '录制 ') + n + (current ? L(' · Current', ' · 当前') : '')
const original = computed(() => {
  const clip = selected.value
  if (!clip?.originals) return
  const take = has('joins')
    ? clip.originals.joins
    : has('preservation')
      ? clip.originals.preservation
      : undefined
  return sources.value.find((item) => item.clip === clip.clip && item.take === take)
})
// The editor may still be showing an older snapshot after a remote edit.
// Only hand a fix to the recording panel if it can open this very take.
const levelClip = computed(() => {
  const clip = selected.value
  if (!clip || !report.value || !has('balance') || !canLevel(report.value, clip)) return
  return session
    .rows(props.projectId)
    .find((row) => row.id === clip.clip && row.take === clip.take && row.state === 'waiting')?.id
})
</script>
<template>
  <div class="output-review">
    <audio ref="player" @ended="stop" />
    <form class="output-form" @submit.prevent="busy === 'check' ? cancel() : check()">
      <div class="output-title">
        <h2>{{ L('Check an output', '检查输出') }}</h2>
        <button
          type="button"
          class="ib"
          :aria-label="L('Refresh outputs', '刷新输出')"
          :disabled="!!busy || saving"
          @click="reload()"
        >
          <RefreshCw :size="14" />
        </button>
      </div>
      <p v-if="busy === 'load'" role="status">{{ L('Loading this project…', '正在加载项目…') }}</p>
      <p v-else-if="options && !clips.length">
        {{
          L('Add or generate audio on the timeline to start a review.', '请先在时间线上添加或生成音频。')
        }}
      </p>
      <fieldset v-else-if="options" :disabled="busy === 'check' || saving">
        <label
          >{{ L('Workflow', '工作流程') }}
          <select v-model="workflow" name="workflow" @change="choose">
            <option v-for="(_, key) of options.profiles" :key="key" :value="key">{{ title(key) }}</option>
          </select>
        </label>
        <label
          >{{ L('Output', '输出') }}
          <select v-model="target" name="output">
            <option v-if="!target" value="" disabled>{{ L('Choose an output', '请选择输出') }}</option>
            <option v-if="profile?.mix" value="mix">
              {{ L('Full mix · audible tracks', '完整混音 · 可听音轨') }}
            </option>
            <option v-for="c of clips" :value="c.clip" :key="c.clip">
              {{ c.name }} · {{ clock(c.start_s) }}
            </option>
          </select>
        </label>
        <p v-if="target === 'mix' && !canReview" class="form-help">
          {{
            L('Unmute a track with audio to review the mix.', '请取消至少一条有声轨道的静音，再检查混音。')
          }}
        </p>
        <p v-else-if="target" class="form-help">
          {{
            target === 'mix'
              ? L(
                  'Uses the current mix, including mute, solo and volume.',
                  '使用当前混音，包括静音、独奏和音量。',
                )
              : L('Checks the trimmed take before timeline gain.', '检查剪短后的录音，不含时间线增益。')
          }}
        </p>
        <label v-if="has('approach')">
          {{ L('Footsteps before speech', '对白前的脚步声') }}
          <select v-model="brief.approach_from" name="approach_from">
            <option :value="undefined">{{ L('Skip this check', '跳过此项') }}</option>
            <option value="left">{{ L('Approach from the left', '从左侧靠近') }}</option>
            <option value="right">{{ L('Approach from the right', '从右侧靠近') }}</option>
          </select>
        </label>
        <p v-if="brief.approach_from" class="form-help">
          {{
            L(
              'Choose isolated stereo footsteps as the output. Use two untrimmed WAV stems with the same start and length, including silence before the reply.',
              '输出请选择独立的立体声脚步声。两个 WAV 分轨须对齐起点、长度相同且未经裁剪，保留对白前的静音。',
            )
          }}
        </p>
        <template v-for="role in roles" :key="role">
          <label
            >{{
              role === 'reference'
                ? L('Voice reference', '音色参考')
                : brief.approach_from
                  ? L('Dialogue stem', '对白分轨')
                  : has('continuity')
                    ? L('Previous performance in this scene', '同一场景的上一段表演')
                    : L('Original source', '原始素材')
            }}
            <select
              :value="role === 'source' ? source : reference"
              :name="role"
              @change="
                role === 'source'
                  ? (source = ($event.target as HTMLSelectElement).value)
                  : (reference = ($event.target as HTMLSelectElement).value)
              "
            >
              <option value="">{{ L('None', '无') }}</option>
              <option v-for="item of sources" :key="item.key" :value="item.key">
                {{ item.name }} · {{ sourceTag(item.n, item.current) }}
              </option>
            </select>
          </label>
          <button
            v-if="role === 'source' && original"
            class="btn"
            type="button"
            :aria-pressed="source === original.key"
            @click="source = source === original.key ? '' : original.key"
          >
            {{ L('Use original · Take ', '选择原音 · 录音 ') + original.n }}
          </button>
          <p
            v-else-if="role === 'source' && !source && (has('preservation') || has('joins'))"
            class="form-help"
          >
            {{
              has('joins')
                ? L(
                    'Choose the recording before the cuts to verify what was kept.',
                    '请选择剪辑前的录音，以核对保留的内容。',
                  )
                : L(
                    'Choose the same passage before processing to compare the words.',
                    '请选择处理前的同一段原音，以核对台词。',
                  )
            }}
          </p>
        </template>
        <label v-if="has('translation')"
          >{{ L('Source text', '原文') }}
          <textarea
            v-model="brief.source_text"
            name="source_text"
            maxlength="8000"
            rows="2"
            :placeholder="
              workflow === 'dubbing'
                ? L('Or choose a transcribed source', '或选择已转录的原音')
                : L('Or use a saved transcript', '或使用已保存的转录文本')
            "
          />
        </label>
        <label v-if="has('translation')"
          >{{ L('Translation', '译文') }}
          <textarea
            v-model="brief.translation"
            name="translation"
            maxlength="8000"
            rows="2"
            :placeholder="L('Paste the translated lines', '输入译文')"
          />
        </label>
        <label v-else-if="has('transcript')"
          >{{ L('Expected words', '预期台词') }}
          <textarea
            v-model="brief.script"
            name="script"
            maxlength="8000"
            rows="2"
            :placeholder="
              selected?.transcript
                ? L('Use the saved transcript', '使用已保存的转录文本')
                : L('Paste the script to compare', '输入台词以核对')
            "
          />
        </label>
        <div class="target-pair">
          <label v-if="has('duration')"
            >{{ L('Duration (s)', '时长（秒）') }}
            <input
              v-model.number="brief.duration_s"
              type="number"
              name="duration"
              min=".001"
              max="86400"
              step="any"
              :placeholder="L('Optional', '选填')"
            />
          </label>
          <label v-if="has('sync')"
            >{{ L('First sound at (s)', '首声时间（秒）') }}
            <input
              v-model.number="brief.cue_s"
              type="number"
              name="cue"
              min="0"
              max="86400"
              step="any"
              :placeholder="L('Timeline', '时间线')"
            />
          </label>
          <label v-if="has('loudness')"
            >{{ L('Target (LUFS)', '目标（LUFS）') }}
            <input
              v-model.number="brief.target_lufs"
              type="number"
              name="loudness"
              min="-60"
              max="0"
              step="any"
              :placeholder="L('Measure only', '仅测量')"
            />
          </label>
          <label v-if="has('speakers')"
            >{{ L('Speaker count', '说话人数') }}
            <input
              v-model.number="brief.speakers"
              type="number"
              name="speakers"
              min="1"
              max="100"
              step="1"
              :placeholder="L('Optional', '选填')"
            />
          </label>
        </div>
        <label v-if="musicLines.length"
          >{{ title('music_break') }}
          <select v-model="brief.music_break_clip" name="music_break_clip">
            <option :value="undefined">{{ L('Optional · Choose a line', '选填 · 选择一句对白') }}</option>
            <option v-for="line of musicLines" :key="line.clip" :value="line.clip">
              {{ line.name }} · {{ clock(line.start_s) }}
            </option>
          </select>
        </label>
        <p v-if="brief.music_break_clip" class="form-help">
          {{
            L(
              'Checks separate music tracks only. Listen for embedded music and emotional fit.',
              '仅检查独立音乐轨。请复听片段自带的音乐及其情绪是否合适。',
            )
          }}
        </p>
        <details v-if="extra" :key="workflow" class="review-options">
          <summary><ChevronDown :size="14" />{{ L('More checks and context', '更多检查和背景') }}</summary>
          <label v-if="profile?.judgment.length"
            >{{ L('Listening notes', '复听要求') }}
            <textarea
              v-model="brief.brief"
              name="brief"
              maxlength="8000"
              rows="2"
              :placeholder="L('For your own listening judgment', '仅供你复听时参考')"
            />
          </label>
          <label v-if="has('terms')"
            >{{ L('Required terms', '指定词语') }}
            <input
              v-model="brief.terms"
              maxlength="1500"
              name="terms"
              :placeholder="L('Separate with commas', '以逗号分隔')"
            />
          </label>
          <label v-if="has('performance') && target !== 'mix'" class="whisper-check">
            <input v-model="brief.whisper" name="whisper" type="checkbox" />{{
              L('Whisper throughout', '全句耳语')
            }}
          </label>
          <label v-if="has('performance')"
            >{{ L('Intended emotion', '预期情感') }}
            <input
              v-model="brief.mood"
              maxlength="120"
              name="mood"
              :placeholder="L('e.g. sad', '例如 sad')"
            />
          </label>
          <label v-if="has('transcript')"
            >{{ L('Minimum pace per minute', '最低语速（每分钟）') }}
            <input
              v-model.number="brief.min_rate"
              name="pace"
              type="number"
              min="1"
              max="1200"
              step="any"
              :placeholder="L('Words or Chinese characters', '英文词或汉字数')"
            />
          </label>
          <label v-if="has('stereo') && !brief.approach_from"
            >{{ L('Expected position', '预期声像') }}
            <select v-model="brief.side" name="side">
              <option :value="undefined">{{ L('Measure only', '仅测量') }}</option>
              <option value="left">{{ L('Left', '左') }}</option>
              <option value="center">{{ L('Center', '中') }}</option>
              <option value="right">{{ L('Right', '右') }}</option>
            </select>
          </label>
        </details>
      </fieldset>
      <div v-if="canReview" class="check-actions">
        <button
          type="submit"
          class="btn"
          :class="{ primary: busy !== 'check' }"
          :disabled="saving || (!!busy && busy !== 'check')"
        >
          <template v-if="busy === 'check'">{{ L('Stop waiting', '停止等待') }}</template>
          <template v-else>
            <Headphones :size="15" />{{
              report ? L('Check again', '重新检查') : L('Run review', '开始检查')
            }}
          </template>
        </button>
      </div>
      <p v-if="error" role="alert" class="review-error">{{ error }}</p>
      <p class="scope-privacy">
        <ShieldCheck :size="14" />{{ L('Local review · Originals stay intact', '本地复听 · 保留原始录音') }}
      </p>
    </form>
    <div v-if="report" class="evidence-column">
      <p v-if="brief.brief" class="brief-note">{{ brief.brief }}</p>
      <ReviewEvidence
        :report="report"
        :cue="cue"
        :busy="busy"
        :playing="playing"
        :can-save="canSave"
        :saving="saving"
        @score="commitScore"
        @play="play"
        @timeline="(id, at) => emit('timeline', id, at)"
      />
      <button
        v-if="levelClip"
        type="button"
        class="btn primary"
        :disabled="!!busy"
        @click="emit('recording', levelClip)"
      >
        {{ L('Preview speaker leveling', '预听说话人音量平衡') }}
      </button>
    </div>
    <div
      v-else-if="receipt"
      ref="confirmation"
      tabindex="-1"
      class="review-guide"
      role="status"
      data-score-result
    >
      <ShieldCheck :size="26" />
      <h2>
        {{
          receipt.action === 'undo'
            ? L('Previous music take restored', '已恢复原配乐版本')
            : receipt.kind === 'music-duck'
              ? L('Music lowered behind dialogue', '已降低对白处的配乐音量')
              : L('Music break saved', '已保存配乐留白')
        }}
      </h2>
      <p v-if="receipt.kind === 'music-duck'">
        {{
          receipt.action === 'apply'
            ? L(
                'Saved as a separate music take. The dialogue and original music are unchanged.',
                '已另存为新的配乐版本。对白和原配乐保持不变。',
              )
            : L('The quieter version is still in the take list.', '降低音量的配乐版本仍保留在录音列表中。')
        }}
      </p>
      <p v-else>
        {{
          receipt.action === 'apply'
            ? L(
                'The new music take is silent under this line. Dialogue and effects are unchanged.',
                '新配乐版本在这句对白期间静音。对白和音效保持不变。',
              )
            : L('The music break remains available in the take list.', '配乐留白版本仍保留在录音列表中。')
        }}
      </p>
      <div class="check-list">
        <button
          v-if="receipt.action === 'apply'"
          type="button"
          class="btn"
          :disabled="saving || !!busy || !canReview"
          @click="commitScore('undo')"
        >
          {{ undoMusic(receipt.kind, L) }}
        </button>
        <button type="button" class="btn" :disabled="saving || !!busy || !canReview" @click="check">
          {{ L('Check mix again', '重新检查混音') }}
        </button>
      </div>
    </div>
    <div v-else-if="profile" class="review-guide" aria-live="polite">
      <AudioLines v-if="busy !== 'check'" :size="28" /><span v-else class="spin" />
      <h2>{{ busy === 'check' ? L('Reviewing locally…', '正在本地检查…') : title(workflow) }}</h2>
      <p>
        {{
          L(
            'Available checks depend on the selected audio and installed models.',
            '可用检查取决于所选音频和已安装的模型。',
          )
        }}
      </p>
      <div class="check-list">
        <template v-for="k of profile.checks" :key="k">
          <span
            v-if="
              (k !== 'music_break' || brief.music_break_clip) && (k !== 'approach' || brief.approach_from)
            "
            >{{ title(k) }}</span
          >
        </template>
      </div>
      <p v-if="profile.judgment.length">
        {{ L('Listen for', '请复听') }} {{ profile.judgment.map(title).join(' · ') }}
      </p>
    </div>
  </div>
</template>
