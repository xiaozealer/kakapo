<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { Check, ChevronDown, Headphones, Play, Undo2 } from '@lucide/vue'
import { tr } from '../../api/shared'
import TakeAudio from '../../components/TakeAudio.vue'
import { guidance } from '../production/findings'
import { rateLabel } from '../production/pace'
import ContextAudition from './ContextAudition.vue'
import DeliveryEvidence from './DeliveryEvidence.vue'
import { issueName, ui, unavailable, type ReviewedTake, type TakeReview } from './review'

const props = defineProps<{ source: TakeReview }>()
const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement>()
const context = ref<InstanceType<typeof ContextAudition>>()
const original = shallowRef(props.source.original)
const candidate = shallowRef<ReviewedTake>()
const takes = computed(() => (candidate.value ? [original.value, candidate.value] : [original.value]))
const active = ref(0)
const listening = computed(() => takes.value[active.value])
const title = (i: number) => ui('Take', '版本') + ' ' + (i ? 'B' : 'A')
const mainIssue = computed(() => original.value.issues[0])
const offer = computed(() => original.value.repair)
const pace = computed(() => (offer.value?.action === 'pace' ? offer.value : undefined))
const whisper = computed(() => (offer.value?.action === 'whisper' ? offer.value : undefined))
const scriptWhisper = computed(() => (offer.value?.action === 'script_whisper' ? offer.value : undefined))
const slower = computed(() => pace.value !== undefined && pace.value.factor < 1)
const previewLabel = computed(() => {
  if (slower.value) return ui('Preview slower take', '试听放慢版')
  if (pace.value) return ui('Preview faster take', '试听加速版')
  if (scriptWhisper.value) return ui('Preview whispered take', '试听耳语版')
  if (whisper.value) return ui('Preview another reading', '试听另一个版本')
  return ui('Preview one correction', '预览单句修正')
})
const measuredB = computed(() => {
  const measured = candidate.value?.pace
  if (measured && measured.unit === pace.value?.unit && Number.isFinite(measured.rate)) return measured.rate
})
const reached = computed(() => {
  const target = pace.value?.goal
  const measured = measuredB.value
  return (
    target !== undefined &&
    measured !== undefined &&
    (slower.value ? measured <= target : measured >= target)
  )
})
function caption(take: ReviewedTake, index: number) {
  if (!pace.value) return take.status
  const rate = index ? measuredB.value : pace.value.rate
  if (rate === undefined) return ui('Pace unavailable', '未能测量语速')
  // Rounding 183.99 up to 184 would make a missed 184 minimum look satisfied.
  const rounded = Number(rate.toFixed(1))
  const goal = pace.value.goal
  const value = rounded !== goal || rate === goal ? rounded : (rate < goal ? '< ' : '> ') + goal
  return ui('Measured', '实测') + ' ' + value + ' ' + rateLabel(pace.value.unit, ui)
}
const supportId = ref('')
const references = computed(() => whisper.value?.references || [])
const support = computed(() => references.value.find((r) => r.id === supportId.value))
const ticket = ref<string | null>(null)
const nextPreview = ref<string>()
const stage = ref<'original' | 'selected' | 'restored'>('original')
const busy = ref('')
const error = ref('')
const stale = ref(false)
let selectionAttempted = false
const decision = computed(() => {
  if (slower.value) {
    return ticket.value
      ? ui(
          'B cleared the pace check. Listen for natural phrasing before choosing.',
          'B 已通过语速复查，请试听停顿和语气是否自然。',
        )
      : ui('B did not clear the checks. A is unchanged.', 'B 未通过复查，已保留原录音 A。')
  }
  if (pace.value) {
    if (ticket.value)
      return ui(
        'B meets your minimum and passed the checks. Listen for natural pauses before choosing.',
        'B 已达到语速下限并通过复查。请先试听，确认停顿自然。',
      )
    if (measuredB.value !== undefined && measuredB.value < pace.value.goal)
      return ui('B is still below your minimum. A is unchanged.', 'B 仍低于语速下限，已保留原录音 A。')
    return ui('B could not be verified. A is unchanged.', 'B 未通过复查，已保留原录音 A。')
  }
  if (nextPreview.value)
    return ui(
      'B still sounds voiced. You can audition another take with the same direction. A stays in the chapter.',
      'B 仍有正常发声。可保留表演指导，再试听一个版本。章节仍使用 A。',
    )
  if (!ticket.value)
    return ui(
      'Some checks failed or were unavailable. The chapter keeps the original.',
      '部分检查未通过或不可用。章节保留原录音。',
    )
  if (candidate.value?.castEvidence?.state === 'uncertain')
    return ui(
      'The voice match is inconclusive. Compare B with the surrounding dialogue before choosing.',
      '音色匹配结果不明确。选择前，请将 B 与前后对话一起复听。',
    )
  return whisper.value || scriptWhisper.value
    ? ui(
        'The available checks passed. Listen for a sustained whisper before choosing B.',
        '可用检查均通过。选择 B 前，请确认全句保持耳语。',
      )
    : ui(
        'The proposed take passed the repeated checks. Listen before replacing this line.',
        '建议版本通过了复查。替换前请试听。',
      )
})
const explanation = computed(() => {
  if (whisper.value) {
    if (support.value)
      return ui(
        'Keep the primary voice clip and use just this second clip with it. The script, direction and seed stay the same.',
        '保留主参考片段，搭配下方的第二个片段。原文、表演指导和随机种子均不变。',
      )
    return ui(
      'Try one more reading with the current clips. A different reading may still sound voiced.',
      '使用当前参考片段再试一次。新版本也可能有正常发声。',
    )
  }
  return original.value.repair?.action === 'remove_copy'
    ? ui(
        'The acting direction repeats the script. Try removing that direction while keeping the same words, voice and seed.',
        '表演指导重复了台词。试着去掉这条指导，保留原文、声音和随机种子。',
      )
    : ui(
        'Try a different take with the same words, voice and direction.',
        '保留原文、声音和表演指导，再生成一个版本。',
      )
})
function badge(i: number) {
  if ((stage.value === 'selected') === !!i) return ui('In use', '使用中')
  if (i === 0) return ui('Original', '原录音')
  return ticket.value ? ui('Suggested', '建议') : ui('Preview', '预览')
}
function stop(except: HTMLAudioElement | null = null) {
  context.value?.stop()
  dialog.value?.querySelectorAll('audio').forEach((player) => {
    if (player !== except) player.pause()
  })
}
function start(index: number, audio: HTMLAudioElement) {
  active.value = index
  stop(audio)
}
function seek(i: number, at: number | null) {
  const player = dialog.value?.querySelectorAll<HTMLAudioElement>('.auditions audio')[i]
  if (!player || at === null) return
  player.currentTime = Math.max(0, at - 0.35)
  player.play().catch(() => player.focus())
}
async function submit(action: 'estimate' | 'preview' | 'select') {
  if (busy.value) return
  stop()
  error.value = ''
  busy.value =
    action === 'estimate'
      ? tr('Listening on this Mac…')
      : action === 'preview'
        ? pace.value
          ? ui('Adjusting pace and checking this take…', '正在调整语速并复查录音…')
          : ui('Generating and checking one line…', '正在生成并检查这一句…')
        : ui('Saving this line…', '正在保存这一句…')
  try {
    if (action === 'estimate') {
      supportId.value = ''
      original.value = await props.source.estimate()
    } else if (action === 'preview' && original.value.repair) {
      const next = await props.source.preview(
        nextPreview.value || original.value.repair.ticket,
        nextPreview.value ? undefined : support.value?.id,
      )
      candidate.value = next.candidate
      nextPreview.value =
        !next.ticket && (whisper.value || scriptWhisper.value) ? next.nextPreview : undefined
      // A speed factor is only a proposal. Compare the measured audio, and
      // never grant selection without the server's post-review ticket.
      ticket.value = pace.value && !reached.value ? null : next.ticket
      active.value = 1
    } else if (action === 'select' && ticket.value) {
      selectionAttempted = true
      ticket.value = await props.source.select(ticket.value)
      stage.value = stage.value === 'original' ? 'selected' : 'restored'
      active.value = stage.value === 'selected' ? 1 : 0
    }
  } catch (e) {
    error.value = (e as Error).message
    if (action === 'preview' && pace.value)
      error.value += ui(' The original recording is unchanged.', ' 原录音未更改。')
  } finally {
    busy.value = ''
  }
}
async function close(keep = false) {
  if (busy.value) return
  stop()
  // A lost response may still have committed. Keep the editor inert until
  // it has the saved chapter, so a later autosave cannot undo the decision.
  if (selectionAttempted || stale.value) {
    busy.value = ui('Reloading the chapter…', '正在重新加载本章…')
    try {
      stale.value = !(await props.source.refresh())
    } catch {
      stale.value = true
    } finally {
      busy.value = ''
    }
    if (stale.value) {
      error.value = ui(
        'Could not verify the saved take. Reload before editing.',
        '无法核实已保存的录音。请重新加载后再编辑。',
      )
      return
    }
  }
  if (keep || stage.value === 'selected') props.source.resolve(keep)
  dialog.value?.close()
}
function leave() {
  if (!busy.value && props.source.leave?.()) dialog.value?.close()
}
onMounted(() => dialog.value?.showModal())
onBeforeUnmount(() => stop())
</script>

<template>
  <dialog ref="dialog" aria-labelledby="reviewTitle" @cancel.prevent="close()" @close="emit('close')">
    <div class="sh-head">
      <h2 id="reviewTitle">
        <Headphones :size="16" aria-hidden="true" />{{ tr('Review take') }} ·
        {{ tr('Line {n}', { n: source.number }) }}
      </h2>
      <span class="role" :title="source.role">{{ source.role }}</span>
    </div>
    <div class="sh-body" :inert="!!busy">
      <div>
        <h3>{{ mainIssue ? issueName(mainIssue.code) : original.status }}</h3>
        <p class="script">{{ source.text }}</p>
      </div>
      <div v-if="original.manuscriptCue" class="cue" data-manuscript-cue>
        <strong>{{ tr('Narration') }} · {{ tr('Line {n}', { n: original.manuscriptCue.line }) }}</strong>
        <span>{{ original.manuscriptCue.text }}</span>
        <span v-if="original.targetMood">{{ ui('Listen for', '请留意') }} · {{ original.targetMood }}</span>
      </div>
      <div v-if="pace" class="pace-offer" data-narration-pace>
        <strong
          >{{ slower ? ui('Slower reading', '放慢语速') : ui('Minimum', '语速下限') }} · {{ pace.goal }}
          {{ rateLabel(pace.unit, ui) }}</strong
        >
        <span>{{
          ui(
            `B uses this recording at ${pace.factor}× with pitch preserved.`,
            `B 将本句原录音调整至 ${pace.factor} 倍，音高不变。`,
          )
        }}</span>
        <span>{{
          slower
            ? ui(
                'Choosing B moves later dialogue back. Fixed music and sound effects stay in place.',
                '选用 B 后，后续台词会推迟。固定时间的配乐和音效保持原位。',
              )
            : ui(
                'Choosing B moves later dialogue earlier. Fixed music and sound effects stay in place.',
                '选用 B 后，后续台词会提前。固定时间的配乐和音效保持原位。',
              )
        }}</span>
      </div>
      <p v-else-if="scriptWhisper">
        <strong>{{ ui('Direction for B', 'B 的表演指导') }} · {{ scriptWhisper.words }}</strong>
        <br />
        {{ ui('The script, voice and seed stay the same.', '原文、声音和随机种子均不变。') }}
      </p>
      <p v-else-if="original.repair && !candidate">{{ explanation }}</p>
      <div v-if="whisper && references.length && !candidate" class="whisper-choice">
        <label for="whisper-reference">{{
          ui('Second clip from this voice', '同一声音的第二个片段')
        }}</label>
        <select class="field" id="whisper-reference" v-model="supportId" @change="stop()">
          <option value="">{{ ui('Keep current clips', '保留当前片段') }}</option>
          <option v-for="(ref, i) in references" :key="ref.id" :value="ref.id">
            {{ i + 1 }} · {{ ref.text }}
          </option>
        </select>
        <small>{{
          ui(
            'Choose a whispered clip you have permission to use. Listen for changes in identity.',
            '请选用已获授权的耳语片段，留意声音是否仍像原角色。',
          )
        }}</small>
        <template v-if="support">
          <p>{{ support.text }}</p>
          <audio
            :key="support.url"
            :src="support.url"
            controls
            preload="none"
            :aria-label="ui('Second reference', '第二参考片段')"
            @play="stop($event.target as HTMLAudioElement)"
          />
        </template>
      </div>
      <div class="auditions">
        <TakeAudio
          v-for="(take, i) in takes"
          :key="take.url"
          :url="take.url"
          :label="title(i)"
          :badge="badge(i)"
          :accent="!!i"
          :caption="caption(take, i)"
          @play="start(i, $event)"
        />
      </div>
      <ContextAudition
        ref="context"
        :neighbors="source.neighbors"
        :url="takes[active].url"
        :label="candidate ? title(active) : ''"
        @play="stop()"
      />
      <DeliveryEvidence :take="listening" :paired="!!candidate" />
      <div
        v-if="
          candidate &&
          (whisper || scriptWhisper) &&
          original.similarity != null &&
          candidate.similarity != null
        "
        class="voice-match"
      >
        <strong
          >{{ tr('Voice similarity') }} · A {{ original.similarity.toFixed(2) }} · B
          {{ candidate.similarity.toFixed(2) }}</strong
        >
        <span>{{
          ui(
            'Whispering can change this score. Listen for the same character in both takes.',
            '耳语会影响相似度。请试听两个版本，确认听起来仍是同一角色。',
          )
        }}</span>
      </div>
      <p v-if="mainIssue && !offer && !candidate" class="decision">
        {{ ui('No automatic repair offered.', '暂无自动修复建议。') }}
        {{ guidance({ issues: original.issues.map(({ code, at }) => ({ code, at_s: at })) }) }}
      </p>
      <p class="decision" v-if="candidate && stage === 'original'" role="status">
        {{ decision }}
      </p>
      <section v-for="(take, i) in takes" :key="take.url" :aria-label="title(i)">
        <strong v-if="candidate">{{ title(i) }}</strong>
        <p v-for="(issue, n) in take.issues" :key="n" class="finding">
          {{ issue.advice }}
          <button v-if="issue.at !== null" class="tb" @click="seek(i, issue.at)">
            <Play :size="13" aria-hidden="true" />{{ issue.label }}
          </button>
        </p>
        <p class="heard">
          <b>{{ ui('Heard', '识别结果') }}</b> · {{ take.heard }}
        </p>
        <p v-if="take.missing.length" class="missing">{{ unavailable(take.missing) }}</p>
        <details :open="!candidate">
          <summary>
            <ChevronDown :size="14" aria-hidden="true" />{{ ui('Review details', '审听详情') }}
          </summary>
          <p v-for="detail in take.details" :key="detail" class="detail">{{ detail }}</p>
          <DeliveryEvidence :take="take" full />
        </details>
        <button v-if="take.deferred && !i && !candidate" class="btn" @click="submit('estimate')">
          {{ ui('Estimate mood', '估算情绪') }}
        </button>
      </section>
    </div>
    <div class="sh-foot">
      <span role="status" class="status" :class="{ error: !!error }">{{
        busy ||
        error ||
        (stage === 'selected'
          ? ui(
              'Changed only this line. Undo is available until you close.',
              '只替换了本句。关闭前可以撤销。',
            )
          : stage === 'restored'
            ? ui('Original restored.', '已恢复原录音。')
            : '')
      }}</span>
      <button
        v-if="original.repair && !candidate && !error"
        class="btn primary"
        :disabled="!!busy"
        @click="submit('preview')"
      >
        {{ previewLabel }}
      </button>
      <button
        v-if="nextPreview && !error"
        class="btn primary"
        :disabled="!!busy"
        @click="submit('preview')"
      >
        {{ ui('Try another whisper', '再试一次耳语') }}
      </button>
      <button v-if="ticket && !error" class="btn primary" :disabled="!!busy" @click="submit('select')">
        <Undo2 v-if="stage === 'selected'" :size="15" aria-hidden="true" /><Check
          v-else
          :size="16"
          aria-hidden="true"
        />
        {{ stage === 'selected' ? tr('Undo') : ui('Use this take', '使用此版本') }}
        <span v-if="stage !== 'selected'" aria-hidden="true">· B</span>
      </button>
      <div class="finish">
        <button v-if="stale && source.leave" class="btn" :disabled="!!busy" @click="leave">
          {{ ui('Leave chapter', '离开本章') }}
        </button>
        <button
          v-if="mainIssue && stage !== 'selected' && !error"
          class="tb"
          :disabled="!!busy"
          @click="close(true)"
        >
          {{ ui('Keep take A', '保留版本 A') }}
        </button>
        <button class="btn" :disabled="!!busy" @click="close()">
          {{ stale ? ui('Reload chapter', '重新加载本章') : tr('Close') }}
        </button>
      </div>
    </div>
  </dialog>
</template>

<style scoped>
dialog {
  width: min(338px, 100vw);
  margin: 0 0 0 auto;
  height: 100%;
  max-height: 100%;
  max-width: 100%;
  border-radius: 0 !important;
  background: var(--insp);
  border-left: 1px solid var(--sep);
  box-shadow: -6px 0 24px rgb(0 0 0 / 8%);
}
dialog::backdrop {
  background: rgba(12, 20, 35, 0.12);
}
.sh-head,
.sh-head h2,
.finish {
  display: flex;
  align-items: center;
  gap: 8px;
}
.sh-head {
  padding: 0 16px;
  min-height: var(--app-bar, 52px);
  justify-content: space-between;
  border-bottom: 1px solid var(--sep);
}
.sh-head h2 {
  color: var(--accent-text);
  font-size: 13px;
  white-space: nowrap;
}
.role {
  color: var(--label2);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
  overflow: hidden;
}
.sh-body {
  padding: 16px;
  flex: 1;
  gap: 13px;
  font-size: 13px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.sh-body h3 {
  font-size: 17px;
  font-weight: 620;
  letter-spacing: -0.3px;
  margin: 0;
}
p {
  margin: 0;
  color: var(--label2);
}
.script {
  font:
    16px/1.45 Georgia,
    'Songti SC',
    serif;
  margin-top: 8px;
  white-space: pre-wrap;
  max-height: 96px;
  overflow: auto;
  color: var(--label);
}
.auditions {
  display: grid;
  min-width: 0;
}
.whisper-choice {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 7px;
  border-radius: 10px;
  padding: 10px;
  background: var(--fill);
}
.whisper-choice small {
  color: var(--label2);
  font-size: 12px;
}
.whisper-choice label {
  font-weight: 550;
}
.whisper-choice audio,
.whisper-choice select {
  width: 100%;
  min-width: 0;
}
.auditions .take-audio:not(:last-child) {
  border-bottom-left-radius: 0;
  border-bottom-right-radius: 0;
}
.auditions .take-audio + .take-audio {
  border-top: 0;
  border-top-left-radius: 0;
  border-top-right-radius: 0;
}
section {
  display: grid;
  gap: 8px;
  border-top: 1px solid var(--sep);
  padding-top: 12px;
}
section > button {
  justify-self: start;
}
.finding,
.decision {
  color: var(--label);
}
.cue,
.pace-offer,
.voice-match {
  display: grid;
  gap: 3px;
  padding: 9px 11px;
  background: var(--control);
  border-radius: 9px;
  font-size: 12px;
  color: var(--label2);
  font-variant-numeric: tabular-nums;
}
.cue strong,
.pace-offer strong,
.voice-match strong {
  color: var(--label);
}
.finding .tb {
  color: var(--accent-text);
  font-size: 12px;
}
.heard {
  white-space: pre-wrap;
}
.missing,
.detail,
summary {
  font-size: 12px;
}
.missing {
  color: var(--orange);
}
summary {
  color: var(--label2);
  font-weight: 550;
  display: flex;
  align-items: center;
  gap: 5px;
  width: fit-content;
}
summary::-webkit-details-marker {
  display: none;
}
details:not([open]) summary svg {
  transform: rotate(-90deg);
}
.detail {
  margin-top: 4px;
}
.sh-foot {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  padding: 12px 16px;
  gap: 9px;
}
.sh-foot .btn {
  min-height: 32px;
}
.sh-foot .status {
  font-size: 12px;
  color: var(--label2);
  text-align: left;
  overflow-wrap: anywhere;
  max-height: 20vh;
  overflow: auto;
}
.sh-foot .status:empty {
  display: none;
}
.status.error {
  color: var(--red);
}
.finish {
  justify-content: space-between;
  flex-wrap: wrap;
}
.finish .btn:last-child {
  margin-left: auto;
}
@media (max-height: 400px) {
  .sh-head {
    min-height: 34px;
  }
  .sh-foot {
    padding-block: 8px;
    gap: 4px;
  }
}
</style>
