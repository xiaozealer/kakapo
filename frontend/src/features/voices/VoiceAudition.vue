<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { CirclePlay, Headphones, Mic2, Play } from '@lucide/vue'
import { tr } from '../../api/shared'
import TakeAudio from '../../components/TakeAudio.vue'
import { issueName, ui } from '../chapters/review'
import { status, unavailableChecks, type VoiceSource } from './audition'

const props = defineProps<{ source: VoiceSource }>()
const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement>()
const sample = ref<InstanceType<typeof TakeAudio>>()
const anchor = ref<InstanceType<typeof TakeAudio>>()
const audition = shallowRef<Awaited<ReturnType<VoiceSource['preview']>>>()
const busy = ref(false)
const error = ref('')
const expanded = ref(false)
const examples = {
  en: 'You left the porch light on. Were you waiting for me?',
  zh: '你还给我留着灯，是在等我吗？',
}
const text = ref(/[\u4e00-\u9fff]/.test(props.source.reference.text) ? examples.zh : examples.en)
const report = computed(() => audition.value?.review)
const mismatch = computed(() => audition.value?.reference.issues ?? [])
const similarity = computed(() => report.value?.evidence.speaker?.similarity)
const heard = computed(() => report.value?.evidence.transcript?.heard)
const reference = computed(() => audition.value?.reference ?? props.source.reference)
const rights = computed(() => audition.value?.source.basis ?? props.source.basis)
const brief = computed(() => audition.value?.source.design?.description ?? props.source.brief)
const design = computed(() => rights.value === 'designed')
const breeze = computed(() => audition.value?.source.breeze ?? props.source.breeze)
const supporting = computed(() => audition.value?.supporting ?? [])
function stop(except?: HTMLAudioElement) {
  dialog.value?.querySelectorAll('audio').forEach((audio) => {
    if (audio !== except) audio.pause()
  })
}
function jump(which: 'sample' | 'reference', at: number) {
  const player = which === 'reference' ? anchor.value : sample.value
  player?.seek(Math.max(0, at - 0.35))
}
watch(text, () => {
  stop()
  audition.value = undefined
  error.value = ''
  expanded.value = false
})
async function generate() {
  if (busy.value || !text.value.trim()) return
  stop()
  error.value = ''
  busy.value = true
  try {
    audition.value = await props.source.preview(text.value.trim())
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
onMounted(() => dialog.value?.showModal())
onBeforeUnmount(() => stop())
</script>

<template>
  <dialog ref="dialog" aria-labelledby="audition-title" @close="emit('close')">
    <div class="sh-head">
      <h2 id="audition-title">
        <Headphones :size="17" aria-hidden="true" />
        {{ ui('Voice audition', '试听声音') }} · {{ source.title }}
      </h2>
      <p>
        {{
          ui(
            'A local test. Your voice settings and chapter recordings stay unchanged.',
            '本机试听。不会更改声音设置或章节录音。',
          )
        }}
      </p>
    </div>
    <div class="sh-body">
      <div class="provenance">
        <span class="basis"><Mic2 :size="14" aria-hidden="true" />{{ source.basisLabel(rights) }}</span>
        <span>{{ audition?.model ?? source.model }}</span>
      </div>
      <p v-if="design" class="brief">
        <strong>{{ ui('Listen against the voice brief', '请对照声音描述试听') }}</strong>
        {{ brief || ui('Only you can judge the character fit.', '请确认声音是否符合角色。') }}
      </p>
      <p v-if="rights === 'unknown'" class="notice">
        {{
          ui(
            'Permission to use this recording is unstated. Check the voice record before publishing.',
            '尚未注明录音授权依据，发布前请核对声音记录。',
          )
        }}
      </p>
      <p v-if="breeze" class="notice">
        {{
          ui(
            'This audition uses Breeze TTS 2 material for research and noncommercial use only.',
            '本次试听包含 Breeze TTS 2 素材，仅限研究及非商业用途。',
          )
        }}
      </p>
      <p v-if="audition?.source.check_models.length" class="notice">
        {{ ui('Check model terms before commercial use', '商用前请核对模型许可') }} ·
        {{ audition.source.check_models.join(', ') }}
      </p>
      <div class="prompt">
        <div class="options">
          <label for="test-sentence">{{ ui('Test sentence', '试听台词') }}</label>
          <button
            v-if="source.line && source.line.length <= 240"
            class="tb"
            :disabled="busy"
            @click="text = source.line"
          >
            {{ ui('Current line', '当前句') }}
          </button>
          <button class="tb" lang="en" :disabled="busy" @click="text = examples.en">English</button>
          <button class="tb" lang="zh-CN" :disabled="busy" @click="text = examples.zh">中文</button>
        </div>
        <textarea
          v-model="text"
          id="test-sentence"
          class="field"
          maxlength="240"
          rows="2"
          :disabled="busy"
        />
      </div>
      <div class="pair">
        <TakeAudio
          ref="anchor"
          :url="reference.url"
          :label="ui('Reference', '参考录音')"
          :caption="reference.text"
          @play="stop"
        />
        <TakeAudio
          v-if="audition"
          ref="sample"
          :url="audition.url"
          :label="ui('Test voice', '试听结果')"
          :caption="audition.text"
          accent
          @play="stop"
        />
        <div v-else class="pending" role="status">
          <span v-if="busy" class="spin"></span>
          <CirclePlay v-else :size="23" aria-hidden="true" />
          {{
            busy
              ? ui('Generating and checking the test voice…', '正在生成并检查试听声音…')
              : ui('Generate to hear the new line.', '生成后可试听这句台词。')
          }}
        </div>
      </div>
      <div class="observations" v-if="report" aria-live="polite">
        <h3>{{ mismatch.length ? tr('Listen again') : status(report) }}</h3>
        <div class="issue" v-for="(issue, i) in mismatch" :key="'ref' + i">
          {{ ui('Reference', '参考录音') }} · {{ issueName(issue.code) }}
          <button v-if="issue.at_s != null" class="tb" @click="jump('reference', issue.at_s)">
            <Play :size="12" aria-hidden="true" /> {{ tr('Listen at') }}
            {{ tr('{n} s', { n: issue.at_s.toFixed(1) }) }}
          </button>
        </div>
        <div class="issue" v-for="(issue, i) in report.findings" :key="i">
          {{ source.advice(issue.code) }}
          <button v-if="issue.at_s != null" class="tb" @click="jump('sample', issue.at_s)">
            <Play :size="12" aria-hidden="true" /> {{ tr('Listen at') }}
            {{ tr('{n} s', { n: issue.at_s.toFixed(1) }) }}
          </button>
        </div>
        <p v-if="heard != null">
          <strong>{{ ui('Heard', '识别结果') }}</strong> ·
          {{ heard || ui('No words detected', '未识别到台词') }}
        </p>
        <p v-if="similarity != null">
          <strong>{{ tr('Voice similarity') }}</strong> · {{ similarity.toFixed(2) }}
          {{ ui('against the main reference', '与主要参考片段对比') }}
        </p>
        <p v-if="report.uncertain.identity">
          {{
            ui(
              'Play both clips. Does it sound like the same person?',
              '请对比两段录音，听听是否像同一个人。',
            )
          }}
        </p>
        <p v-if="Object.keys(report.missing).length">{{ unavailableChecks(report.missing) }}</p>
        <p
          v-if="Object.keys(report.missing).length && audition?.source.review_policy === 'commercial-safe'"
        >
          {{
            ui(
              'The voice bank uses only local checkers verified for commercial use. A saved line uses its chapter’s review settings.',
              '声音库仅使用已核实商用许可的本地检查模型。已保存台词按所属章节的设置检查。',
            )
          }}
        </p>
        <details>
          <summary>{{ tr('Local checks') }}</summary>
          <p v-if="report.evidence.quality">
            {{ ui('Speech quality estimate', '语音质量估计') }} ·
            {{ report.evidence.quality.score.toFixed(2) }}
            {{ ui('on this model’s scale', '（当前模型的评分尺度）') }}
          </p>
          <p v-if="audition?.source.review_policy === 'personal'">
            {{ ui('Using the chapter’s personal-use policy.', '遵循本章的个人使用设置。') }}
          </p>
          <p>{{ [tr('Audio'), ...new Set(Object.values(report.models))].join(' · ') }}</p>
        </details>
        <details v-if="supporting.length" @toggle="expanded = ($event.target as HTMLDetailsElement).open">
          <summary>
            {{ ui('Additional reference clips used', '实际使用的其他参考片段') }} · {{ supporting.length }}
          </summary>
          <div v-if="expanded" class="extra">
            <TakeAudio
              v-for="(clip, i) in supporting"
              :key="clip.url"
              :url="clip.url"
              :caption="clip.text"
              :label="ui('Reference', '参考录音') + ' ' + (i + 2)"
              @play="stop"
            />
          </div>
        </details>
      </div>
      <p role="alert" v-if="error" class="failure">{{ error }}</p>
    </div>
    <div class="sh-foot">
      <button v-if="audition" class="btn primary" @click="dialog?.close()">{{ tr('Done') }}</button>
      <template v-else>
        <button class="btn" @click="dialog?.close()">{{ tr('Close') }}</button>
        <button class="btn primary" :disabled="busy || !text.trim()" @click="generate">
          <span class="spin" v-if="busy"></span>
          <Headphones v-else :size="15" aria-hidden="true" />{{ ui('Generate and review', '生成并审听') }}
        </button>
      </template>
    </div>
  </dialog>
</template>

<style scoped>
dialog {
  width: min(636px, calc(100vw - 24px));
  margin: auto;
  max-height: calc(100dvh - 38px);
}
.sh-head h2,
.options,
.provenance,
.basis,
.issue {
  display: flex;
  align-items: center;
  gap: 6px;
}
h2,
p,
h3 {
  margin: 0;
  overflow-wrap: anywhere;
}
.sh-head h2 svg,
.basis svg {
  flex: none;
  color: var(--accent-text);
}
.sh-body {
  font-size: 13px;
  line-height: 1.45;
  gap: 12px;
  min-height: 0;
}
p,
.provenance,
summary {
  color: var(--label2);
  overflow-wrap: anywhere;
}
.provenance,
.options,
.issue {
  flex-wrap: wrap;
}
.provenance {
  justify-content: space-between;
}
.basis {
  font-weight: 550;
  color: var(--label);
}
.prompt,
.observations,
.extra {
  display: grid;
  gap: 7px;
}
.options label {
  margin-right: auto;
  font-weight: 600;
}
.tb {
  color: var(--accent-text);
  font-size: 12px;
}
.pair {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(218px, 100%), 1fr));
  gap: 10px;
}
.pair .take-audio {
  align-content: start;
}
.pending {
  border: 1px dashed var(--sep);
  border-radius: 10px;
  background: var(--fill);
  color: var(--label2);
  display: flex;
  gap: 8px;
  padding: 12px;
  align-items: center;
  justify-content: center;
  flex-direction: column;
  font-size: 12px;
  text-align: center;
}
.brief {
  background: var(--fill);
  border-radius: 8px;
  padding: 10px;
}
.brief strong {
  display: block;
  color: var(--label);
  margin-bottom: 3px;
}
.notice {
  font-size: 12px;
  border-left: 2px solid var(--orange);
  padding-left: 10px;
}
.observations {
  border-top: 1px solid var(--sep);
  padding-top: 12px;
}
h3 {
  font-size: 15px;
}
summary {
  font-weight: 550;
  cursor: pointer;
}
details > *:not(summary) {
  margin-top: 7px;
}
.failure {
  color: var(--red);
}
.sh-foot {
  flex-wrap: wrap;
}
@media (max-width: 510px) {
  .sh-body {
    padding: 14px;
  }
}
</style>
