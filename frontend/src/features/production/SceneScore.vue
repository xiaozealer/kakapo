<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Music2, Undo2 } from '@lucide/vue'
import { useStudio } from '../../stores/studio'
import { session } from '../recording/recordingReview'
import { clock, StaleReview } from '../reviewer/outputReview'
import { scoreRequest, vocabulary, type Choices, type Preview, type Saved } from './sceneScore'

const props = defineProps<{ projectId: string; revision: string }>()
const studio = useStudio()
const ui = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
const word = (s: string) => (vocabulary[s] ? ui(...vocabulary[s]) : s)
const dialog = ref<HTMLDialogElement>()
const current = ref<HTMLAudioElement>()
const scored = ref<HTMLAudioElement>()
const choices = ref<Choices>()
const saved = ref<Saved>()
const preview = ref<Preview>()
const urls = ref<string[]>([])
const mood = ref('')
const suggestion = ref<string | null>()
// The setting the Director read, from the panel's own choices; null when it gave none.
const place = ref<string | null>()
const setting = ref('')
const clear = ref('')
const effect = ref('')
const anchor = ref('')
const align = ref(false)
const balance = ref(false)
const useScore = ref(true)
const listened = ref(false)
const error = ref('')
const busy = ref('')
const writing = computed(() => busy.value === 'apply' || busy.value === 'undo')
const cues = computed(() => {
  const p = preview.value
  if (!p) return []
  return [...p.music, ...p.effects, ...p.breaks.map((s): [string, number] => ['silence', s])].sort(
    (a, b) => a[1] - b[1],
  )
})
let active: AbortController | undefined

function discard() {
  current.value?.pause()
  scored.value?.pause()
  urls.value.forEach((url) => URL.revokeObjectURL(url))
  urls.value = []
  preview.value = undefined
  listened.value = false
  useScore.value = true
}

function stop() {
  active?.abort()
  active = undefined
  busy.value = ''
  error.value = ''
  choices.value = undefined
  suggestion.value = undefined
  place.value = undefined
  saved.value = undefined
  discard()
}

function close() {
  if (!writing.value) {
    stop()
    dialog.value?.close()
  }
}

async function perform(action: string, task: (signal: AbortSignal) => Promise<void>) {
  if (busy.value) return
  const run = (active = new AbortController())
  busy.value = action
  error.value = ''
  try {
    await task(run.signal)
  } catch (e) {
    if (run.signal.aborted) return
    if (e instanceof StaleReview) {
      stop()
      error.value = ui('The project changed. Refresh before previewing.', '工程已更改。请刷新后再预听。')
    } else {
      if (action === 'apply') discard()
      error.value = (e as Error).message
    }
  } finally {
    if (active === run) {
      active = undefined
      busy.value = ''
    }
  }
}

async function load(signal: AbortSignal) {
  const r = await scoreRequest(props.projectId, '', undefined, signal)
  const data: Choices | Saved = await r.json()
  if (signal.aborted) return
  if ('undo' in data) {
    saved.value = data
    return
  }
  choices.value = data
  align.value = false
  balance.value = data.balance
  mood.value = data.mood
  setting.value = data.setting
  clear.value = ''
  effect.value = ''
  anchor.value = data.lines[0].id
}

function open() {
  if (dialog.value?.open) return
  session.pause()
  dialog.value?.showModal()
  perform('loading', load)
}
defineExpose({ open })

function askDirector() {
  const scene = choices.value
  if (!scene?.can_direct) return
  perform('direction', async (signal) => {
    current.value?.pause()
    scored.value?.pause()
    const result = await scoreRequest(props.projectId, 'direction', { revision: scene.revision }, signal)
    const data = await result.json()
    if (signal.aborted) return
    suggestion.value = scene.moods.includes(data.suggestion) ? data.suggestion : null
    place.value = scene.settings.includes(data.setting) ? data.setting : null
  })
}

function makePreview() {
  const brief = {
    revision: choices.value?.revision,
    mood: mood.value,
    setting: setting.value,
    align: align.value,
    balance: balance.value,
    clear: clear.value || null,
    effect: effect.value || null,
    anchor: effect.value ? anchor.value : null,
  }
  perform('listening', async (signal) => {
    discard()
    const result = await scoreRequest(props.projectId, 'preview', brief, signal)
    const data: Preview = JSON.parse(result.headers.get('X-Scene-Score')!)
    const b = await result.blob()
    const a = await (
      await scoreRequest(props.projectId, 'current', { approval: data.approval }, signal)
    ).blob()
    if (signal.aborted) return
    urls.value = [URL.createObjectURL(a), URL.createObjectURL(b)]
    preview.value = data
  })
}

function audition(next: boolean, at?: number) {
  const from = useScore.value ? scored.value : current.value
  const to = next ? scored.value : current.value
  if (!from || !to) return
  const position = at === undefined ? from.currentTime : Math.max(0, at - 0.4)
  const play = !from.paused || at !== undefined
  from.pause()
  useScore.value = next
  to.currentTime = position
  if (play) to.play().catch(() => {})
}

function save(action: 'apply' | 'undo') {
  const approval = action === 'apply' ? preview.value?.approval : saved.value?.undo
  if (!approval) return
  perform(action, async (signal) => {
    current.value?.pause()
    scored.value?.pause()
    const result = await scoreRequest(props.projectId, action, { approval })
    await session.reload(props.projectId)
    if (signal.aborted) return
    discard()
    choices.value = undefined
    if (action === 'apply') saved.value = await result.json()
    else {
      saved.value = undefined
      await load(signal)
    }
  })
}

watch([mood, setting, effect, anchor, clear, align, balance], discard)
watch(
  () => props.revision,
  () => {
    if (!dialog.value?.open || writing.value) return
    stop()
    perform('loading', load)
  },
)
onBeforeUnmount(stop)
</script>

<template>
  <button
    class="btn scene-trigger"
    data-studio-command="open_scene_score"
    aria-haspopup="dialog"
    @click="open"
  >
    <Music2 :size="14" aria-hidden="true" />{{ ui('Score scene', '场景配乐') }}
  </button>
  <dialog ref="dialog" aria-labelledby="sceneHeading" @cancel.prevent="close">
    <div class="sh-head">
      <h2 id="sceneHeading">{{ ui('Score scene', '场景配乐') }}</h2>
      <p>{{ ui('Local instruments · Original dialogue', '本地乐器 · 原始人声') }}</p>
    </div>
    <div class="sh-body" :inert="!!busy" :aria-busy="!!busy">
      <template v-if="saved">
        <strong>{{ ui('Added editable tracks', '已添加可编辑音轨') }} · {{ saved.layers }}</strong>
        <p v-if="saved.balanced">
          {{ ui('Dialogue levels adjusted', '已调整人声音量') }} · {{ saved.balanced }}
        </p>
        <p>
          {{
            ui(
              'You can undo here until the next project edit or app restart.',
              '修改工程或重启应用前，可随时回到这里撤销。',
            )
          }}
        </p>
      </template>
      <template v-else-if="choices">
        <div class="scene-fields">
          <div v-if="choices.can_direct" class="wide director" role="status">
            <template v-if="suggestion === undefined">
              <button class="btn" @click="askDirector">{{ ui('Ask Director', '请导演建议') }}</button>
              <span>{{
                ui(
                  'Suggest a musical arc from the scene text on this device.',
                  '在本机根据场景文本推荐配乐走向。',
                )
              }}</span>
            </template>
            <template v-else-if="suggestion">
              <span
                >{{ ui('Director’s pick', '导演建议') }} · <strong>{{ word(suggestion) }}</strong></span
              >
              <button v-if="mood !== suggestion" class="btn" @click="mood = suggestion">
                {{ ui('Use', '采用') }} {{ word(suggestion) }}
              </button>
              <span v-else>{{ ui('Selected', '已选用') }}</span>
            </template>
            <span v-else>{{
              ui('No clear mood. Choose the arc by ear.', '情绪不明确，请试听后自行选择。')
            }}</span>
            <template v-if="place">
              <span
                >{{ ui('Setting', '场景') }} · <strong>{{ word(place) }}</strong></span
              >
              <button v-if="setting !== place" class="btn" @click="setting = place">
                {{ ui('Use', '采用') }} {{ word(place) }}
              </button>
            </template>
          </div>
          <label
            ><span
              >{{ ui('Emotional arc', '情绪走向') }}
              <small v-if="suggestion && mood === suggestion">{{ ui('Suggested', '建议') }}</small></span
            >
            <select v-model="mood">
              <option v-for="item of choices.moods" :key="item" :value="item">{{ word(item) }}</option>
            </select>
          </label>
          <label
            ><span
              >{{ ui('Setting', '场景') }}
              <small v-if="place && setting === place">{{
                ui('Suggested', '建议')
              }}</small></span
            >
            <select v-model="setting">
              <option v-for="item of choices.settings" :key="item" :value="item">{{ word(item) }}</option>
            </select>
          </label>
          <label
            >{{ ui('Drop music under', '停止配乐的台词') }}
            <select v-model="clear">
              <option value="">{{ ui('Follow the script', '跟随剧本') }}</option>
              <option v-for="line of choices.lines" :key="line.id" :value="line.id">
                {{ clock(line.start) }} · {{ line.name }}
              </option>
            </select>
          </label>
          <label
            >{{ ui('Sound effect', '音效') }}
            <select v-model="effect">
              <option value="">{{ ui('Follow narration', '跟随旁白') }}</option>
              <option v-for="item of choices.effects" :key="item" :value="item">{{ word(item) }}</option>
            </select>
          </label>
          <label v-if="effect" class="wide"
            >{{ ui('Cue on line', '音效对应台词') }}
            <select v-model="anchor">
              <option v-for="line of choices.lines" :key="line.id" :value="line.id">
                {{ clock(line.start) }} · {{ line.name }}
              </option>
            </select>
          </label>
        </div>
        <label class="align">
          <input type="checkbox" v-model="balance" />
          {{ ui('Balance dialogue levels for music', '根据配乐平衡人声音量') }}
        </label>
        <label class="align">
          <input type="checkbox" v-model="align" :aria-describedby="align ? 'sceneAlignHint' : undefined" />
          {{ ui('Time effects with local speech recognition', '使用本地语音识别对齐音效') }}
        </label>
        <p v-if="align" id="sceneAlignHint">
          {{
            ui(
              'Only short lines with an unresolved cue use installed models. Unverified timings stay estimated.',
              '仅在短句中的音效缺少时间戳时调用已安装的模型。无法确认的时间仍为估算值。',
            )
          }}
        </p>
        <p v-if="choices.muted">
          {{
            ui(
              'Saving mutes existing music and effects tracks. They stay in the project.',
              '保存后将静音现有配乐与音效轨，原轨保留。',
            )
          }}
        </p>
        <p v-if="effect && clear && clear === anchor">
          {{ ui('The effect will play during the music break.', '配乐停顿时仍会播放音效。') }}
        </p>
        <p v-else-if="balance && !preview">
          {{
            ui(
              'B adjusts dialogue levels and leaves room for peaks. Timing, pan and original recordings stay intact.',
              'B 会调整人声音量并预留峰值余量。时序、声像与原始录音保持不变。',
            )
          }}
        </p>
        <p v-else-if="!preview">
          {{
            ui(
              'Speech timing, pan and levels stay the same. Preview leaves your project untouched.',
              '人声时序、声像和音量不变。预听不会修改工程。',
            )
          }}
        </p>
      </template>
      <template v-if="preview">
        <div class="scene-player">
          <div class="workspace-switch">
            <button :aria-pressed="!useScore" @click="audition(false)">
              {{ ui('A · Current', 'A · 当前') }}
            </button>
            <button :aria-pressed="useScore" @click="audition(true)">
              {{ ui('B · Scored', 'B · 配乐') }}
            </button>
          </div>
          <audio
            v-show="!useScore"
            ref="current"
            :src="urls[0]"
            preload="auto"
            controls
            :aria-label="ui('Current mix', '当前混音')"
          />
          <audio
            v-show="useScore"
            ref="scored"
            :src="urls[1]"
            preload="auto"
            controls
            :aria-label="ui('Scored mix', '配乐混音')"
            @playing="listened = true"
          />
        </div>
        <div class="cues">
          <button v-for="([name, at], i) in cues" :key="i" class="btn" @click="audition(true, at)">
            <span>{{ clock(at) }}</span> {{ word(name) }}
          </button>
        </div>
        <div class="levels">
          <span v-if="preview.balanced"
            >{{ ui('Dialogue levels adjusted', '已调整人声音量') }} · {{ preview.balanced }}</span
          >
          <span v-if="preview.margin !== null"
            >{{ ui('Median speech margin', '人声余量中位数') }} {{ preview.margin.toFixed(1) }} dB</span
          >
          <span v-if="preview.loudness"
            >{{ preview.loudness.integrated_lufs.toFixed(1) }} LUFS ·
            {{ preview.loudness.true_peak_dbtp.toFixed(1) }} dBTP</span
          >
        </div>
        <p v-if="preview.blocked" role="alert">{{ word(preview.blocked) }}</p>
        <p v-else-if="preview.aligned">
          {{ ui('Word-timed cues', '按字词对齐的音效') }} {{ preview.aligned }}
          <span v-if="preview.recognized"> ({{ ui('new', '新增') }} {{ preview.recognized }})</span>
          · {{ ui('Estimated', '估算') }} {{ preview.effects.length - preview.aligned }}
        </p>
        <p v-else-if="preview.effects.length">
          {{
            ui(
              'Effect timing is estimated. Listen in context before saving.',
              '音效位置为估算值，请结合上下文复听后保存。',
            )
          }}
        </p>
        <p v-if="!preview.blocked && !listened">
          {{
            preview.balanced
              ? ui('Listen to B before applying this mix.', '请先复听 B 再应用混音。')
              : ui('Listen to B before adding tracks.', '请先复听 B 再添加音轨。')
          }}
        </p>
      </template>
      <p v-if="busy" role="status">
        {{
          writing
            ? ui('Updating the timeline…', '正在更新时间线…')
            : busy === 'loading'
              ? ui('Reading tracks…', '正在读取音轨…')
              : busy === 'direction'
                ? ui('Reading the scene locally…', '正在本机阅读场景…')
                : align
                  ? ui('Checking word timings and scoring the scene…', '正在检查字词时间戳并配乐…')
                  : ui('Scoring and checking the mix…', '正在配乐并检查混音…')
        }}
      </p>
      <p v-if="error" role="alert">{{ error }}</p>
    </div>
    <div class="sh-foot">
      <button class="btn" :disabled="writing" @click="close">{{ ui('Close', '关闭') }}</button>
      <button v-if="saved" class="btn" :disabled="!!busy" @click="save('undo')">
        <Undo2 :size="14" />{{ ui('Undo score', '撤销配乐') }}
      </button>
      <button
        v-else-if="preview"
        class="btn primary"
        :disabled="!!busy || !!preview.blocked || !listened"
        @click="save('apply')"
      >
        {{ preview.balanced ? ui('Apply mix', '应用混音') : ui('Add tracks', '添加音轨') }} ·
        {{ preview.layers }}{{ preview.balanced ? ui(' tracks', ' 条音轨') : '' }}
      </button>
      <button v-else-if="choices" class="btn primary" :disabled="!!busy" @click="makePreview">
        {{ ui('Preview score', '预听配乐') }}
      </button>
      <button v-else-if="error" class="btn" @click="perform('loading', load)">
        {{ ui('Refresh', '刷新') }}
      </button>
    </div>
  </dialog>
</template>

<style scoped>
.scene-trigger {
  flex-shrink: 0;
  font-size: 12px;
}
dialog {
  width: min(570px, calc(100vw - 24px));
}
.sh-head p,
p {
  margin: 0;
  color: var(--label2);
}
.sh-body {
  font-size: 13px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.scene-fields {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
label {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 4px;
  font-weight: 500;
}
select {
  width: 100%;
  min-height: 30px;
  padding: 4px 26px 4px 9px;
  border: 1px solid var(--sep);
  border-radius: 7px;
  appearance: none;
  color: var(--label);
  background: var(--fill) var(--chev) no-repeat right 10px center / 7px 11px;
  text-overflow: ellipsis;
}
select:focus-visible {
  box-shadow: var(--ring);
}
.wide {
  grid-column: 1 / -1;
}
.director {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
  color: var(--label2);
  font-size: 12px;
}
.director .btn {
  font-size: inherit;
}
.director strong {
  color: var(--label);
}
.align {
  display: flex;
  align-items: center;
  gap: 7px;
}
small {
  color: var(--label2);
  font-weight: 400;
}
.align input {
  margin: 0;
  accent-color: var(--accent);
}
.scene-player {
  display: flex;
  align-items: center;
  gap: 10px;
}
.workspace-switch {
  flex: none;
  white-space: nowrap;
}
audio {
  flex: 1;
  height: 34px;
  min-width: 160px;
}
.cues,
.levels {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  font-variant-numeric: tabular-nums;
}
.cues {
  max-height: 110px;
  overflow-y: auto;
  padding: 2px;
}
.cues button,
.levels {
  font-size: 12px;
}
.cues span,
.levels {
  color: var(--label2);
}
.levels {
  justify-content: space-between;
}
[role='alert'] {
  color: var(--red);
}
@media (max-width: 500px) {
  .workspace-switch {
    width: 100%;
  }
  .scene-player {
    flex-direction: column;
    align-items: flex-start;
  }
  audio {
    flex: none;
    width: 100%;
  }
}
</style>
