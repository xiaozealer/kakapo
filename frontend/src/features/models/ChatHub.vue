<script setup lang="ts">
import MetadataAdvice from './MetadataAdvice.vue'
import HardwareBadge from './HardwareBadge.vue'
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { CloudDownload, Search, Check, ExternalLink, Download, X } from '@lucide/vue'
import { commands, modelSize, type ChatSnapshot, type Models, type Role, type Transfer } from './catalog'
import { recommendedRuntime, runtimeChoices, runtimeName, settingUp } from './runtimes'
import { progressFraction, progressParts } from './setupProgress'
import { runtimeCommands, runtimeFocus, type Offer } from './runtimeManager'
import { settingsSection } from './preferences'
import { messages } from '../../locales/messages'
import { localImportRequest } from './reveal'
import { tr, serverText } from '../../api/shared'

const props = defineProps<{
  lang: 'en' | 'zh'
  busy: boolean
  names: Record<Role, string>
  models?: Models
  audioTasks: { id: string; label: string }[]
}>()
const emit = defineEmits<{ installed: []; use: [role: Role, folder: string] }>()
const words = computed(() => messages[props.lang])
const target = ref('assistant')
const role = computed(() => (Object.hasOwn(props.names, target.value) ? (target.value as Role) : undefined))
const input = ref<HTMLInputElement>()
const query = ref('')
const remaining = ref<string[]>([])
// `runtime` is the user's override of the snapshot's selected runtime, set only from the select.
type Row = { repo: string; snapshot?: ChatSnapshot; issue?: string; runtime?: string; offers?: Offer[] }
const rows = ref<Row[]>([])
const searched = ref(false)
const compatible = ref(false)
const visibleRows = computed(() => rows.value.filter((row) => !compatible.value || !!row.snapshot))
const checking = computed(() => rows.value.filter((row) => !row.snapshot && !row.issue).length)
const error = ref('')
const waiting = ref(false)
const transfer = ref<Transfer>()
const running = computed(() => transfer.value?.state === 'running')
const phase = computed(() => {
  if (transfer.value?.phase === 'validate') return words.value.hubValidating
  const runtime = transfer.value ? settingUp(transfer.value) : ''
  return runtime ? words.value.hubSetup.replace('{runtime}', runtimeName(runtime)) : words.value.hubLoading
})
// Older servers send only downloaded/size during the download phase.
const fraction = computed(() => {
  const t = transfer.value
  if (t?.progress) return progressFraction(t.progress)
  return t?.phase === 'download' && t.size && t.downloaded != null
    ? Math.min(t.downloaded / t.size, 1)
    : undefined
})
const measured = computed(() => progressParts(transfer.value?.progress, tr))
const searchDisabled = computed(() => waiting.value || running.value || (!!role.value && props.busy))
const disabled = computed(() => props.busy || waiting.value || running.value)
let timer: number | undefined
let generation = 0
let disposed = false

function focus(next: Role) {
  if (!running.value) target.value = next
  input.value?.scrollIntoView({ block: 'center' })
  input.value?.focus()
}
defineExpose({ focus, setupRuntime, disabled, clear, search, running })
function message(reason: unknown) {
  return reason instanceof Error ? serverText(reason.message) : words.value.assistantUnavailable
}

function clear() {
  compatible.value = false
  query.value = ''
  resetResults()
}
function resetResults() {
  generation++
  error.value = ''
  remaining.value = []
  rows.value = []
  searched.value = false
  waiting.value = false
  if (!running.value) transfer.value = undefined
}
function changeTask() {
  if (role.value) return
  resetResults()
}

async function more() {
  const batch = remaining.value.splice(0, 3).map((repo) => ({ repo }))
  const start = rows.value.length
  rows.value.push(...batch)
  const request = generation
  await Promise.all(
    batch.map(async ({ repo }, i) => {
      const row = rows.value[start + i]
      try {
        const snapshot = await commands.chatInspect(repo)
        if (request === generation) row.snapshot = snapshot
      } catch (reason) {
        if (request !== generation) return
        row.issue = message(reason)
        // A model the active runtime versions cannot load may run on another one: say which, install nothing.
        try {
          const offers = await runtimeCommands.offers(repo)
          if (request === generation) row.offers = offers
        } catch {
          // offers are a hint; the issue above already says why the model cannot be added
        }
      }
    }),
  )
}
async function search(term: string) {
  if (searchDisabled.value) return
  query.value = term.trim()
  if (!role.value) return commands.searchAudio(target.value, query.value)
  if (!query.value) return
  const request = ++generation
  error.value = ''
  transfer.value = undefined
  rows.value = []
  remaining.value = []
  waiting.value = true
  searched.value = false
  try {
    const found = await commands.chatSearch(query.value)
    if (request !== generation) return
    remaining.value = found
    searched.value = true
    void more()
  } catch (reason) {
    if (request === generation) error.value = message(reason)
  } finally {
    if (request === generation) waiting.value = false
  }
}

function track(job: Transfer) {
  if (disposed) return
  transfer.value = job
  error.value = ''
  if (job.state === 'running') {
    timer = window.setTimeout(check, 1000)
  } else if (job.state === 'done') {
    const row = rows.value.find((item) => item.repo === job.repo)
    if (row?.snapshot) Object.assign(row.snapshot, { installed: true, folder: job.folder })
    emit('installed')
  } else if (job.state === 'error') error.value = serverText(job.error ?? '')
}
async function check(first = false) {
  try {
    const job = await commands.chatStatus()
    if (!first || (job.state === 'running' && !transfer.value)) track(job)
  } catch (reason) {
    if (!disposed && running.value) {
      error.value = message(reason)
      timer = window.setTimeout(check, 3000)
    }
  }
}
onMounted(() => check(true))
onUnmounted(() => {
  disposed = true
  generation++
  window.clearTimeout(timer)
})
async function setupRuntime(runtime: string) {
  if (disabled.value) return
  input.value?.scrollIntoView({ block: 'center' })
  waiting.value = true
  try {
    track(await commands.chatSetup(runtime))
  } catch (reason) {
    error.value = message(reason)
  } finally {
    waiting.value = false
  }
}
async function download(row: Row) {
  if (disabled.value || !row.snapshot) return
  waiting.value = true
  try {
    track(await commands.chatStart(row.snapshot, row.runtime))
  } catch (reason) {
    error.value = message(reason)
  } finally {
    waiting.value = false
  }
}
async function stop() {
  try {
    await commands.chatStop()
  } catch (reason) {
    error.value = message(reason)
  }
}
function needsSetup(folder: string) {
  return props.models?.llm.options.find((item) => item.id === folder)?.needs_setup
}
function runtimeOf(row: Row) {
  return row.runtime ?? row.snapshot?.runtime ?? ''
}
function runtimeLabel(snapshot: ChatSnapshot, runtime: string) {
  const name = runtimeName(runtime)
  return runtime === recommendedRuntime(snapshot)
    ? words.value.hubRecommended.replace('{runtime}', name)
    : name
}
function chooseRuntime(row: Row, event: Event) {
  if (disabled.value) return
  row.runtime = (event.target as HTMLSelectElement).value
}
/** Open Settings › Runtimes on that runtime's Advanced area with the offered version chosen. */
function openOffer(offer: Offer) {
  runtimeFocus.value = {
    runtime: offer.runtime,
    version: offer.version,
    label: offer.label,
    installed: offer.installed,
  }
  settingsSection.value = 'runtimes'
}
function offerText(offer: Offer) {
  return (offer.installed ? words.value.rtOfferInstalled : words.value.rtOffer)
    .replace('{runtime}', runtimeName(offer.runtime))
    .replace('{version}', offer.label)
}
function use(folder: string) {
  if (role.value) emit('use', role.value, folder)
}
const completed = computed(() =>
  transfer.value?.state === 'done' &&
  transfer.value.repo &&
  !rows.value.some((row) => row.repo === transfer.value?.repo)
    ? transfer.value
    : undefined,
)
const active = computed(() => role.value && props.models?.[role.value]?.current)
const useLabel = computed(() => role.value && words.value.hubUse.replace('{role}', props.names[role.value]))
</script>
<template>
  <section class="chat-hub" :aria-label="words.findChat">
    <div class="title">
      <CloudDownload :size="18" aria-hidden="true" />
      <h3>{{ words.findChat }}</h3>
      <button
        v-if="(searched || error || waiting || completed) && !running"
        class="linkbtn clear"
        @click="clear"
      >
        <X :size="14" />{{ words.hubClose }}
      </button>
    </div>
    <div class="controls">
      <select
        class="field"
        v-model="target"
        :aria-label="words.hubFor"
        :disabled="running || waiting"
        @change="changeTask"
      >
        <option v-for="(name, id) in names" :key="id" :value="id">{{ name }}</option>
        <optgroup v-if="audioTasks.length" :label="words.hubAudio">
          <option v-for="task in audioTasks" :key="task.id" :value="task.id">
            {{ task.id === 'speech' ? words.hubSpeechSinging : task.label }}
          </option>
        </optgroup>
      </select>
      <label class="query">
        <Search :size="15" aria-hidden="true" />
        <input
          ref="input"
          type="search"
          class="field"
          v-model="query"
          :placeholder="words.hubQuery"
          :aria-label="words.findChat"
          spellcheck="false"
          :disabled="running"
          @input="resetResults"
          @keydown.enter.prevent.stop="search(query)"
        />
      </label>
      <button
        class="btn primary"
        :disabled="searchDisabled || (!!role && !query.trim())"
        @click="search(query)"
      >
        {{ tr('Search') }}
      </button>
    </div>
    <div v-if="target === 'speech' && !running" class="examples">
      {{ words.hubExamples }}
      <button :disabled="searchDisabled" @click="search('singing')">{{ words.hubSing }}</button>
    </div>
    <div v-if="!searched && !waiting && !running && role" class="examples">
      {{ words.hubExamples }}
      <button
        v-for="name in ['Qwen3', 'Gemma', 'SmolLM2']"
        :key="name"
        :disabled="disabled"
        @click="search(name)"
      >
        {{ name }}
      </button>
    </div>
    <p v-if="role === 'reviewer'" class="small">{{ words.hubListen }}</p>
    <div v-if="waiting" class="small" role="status">
      <span class="spin"></span> {{ tr('Asking Hugging Face…') }}
    </div>
    <div v-if="running" role="status" class="transfer">
      <span>
        <span class="spin"></span> {{ phase
        }}<template v-if="transfer?.repo"> · {{ transfer.repo }}</template>
        <template v-if="measured.length"> · {{ measured.join(' · ') }}</template>
        <template v-else-if="!transfer?.progress && transfer?.size && transfer.downloaded != null">
          · {{ modelSize(transfer.downloaded) }} / {{ modelSize(transfer.size) }}
        </template>
        <!-- measured bytes fill it; runtime setup and validation leave it indeterminate -->
        <progress
          :value="fraction"
          max="1"
          :aria-label="phase"
          :aria-valuetext="measured.join(' · ') || undefined"
        />
      </span>
      <button class="btn" @click="stop">{{ words.hubStop }}</button>
    </div>
    <p v-if="transfer?.state === 'stopped'" role="status">{{ words.hubStopped }}</p>
    <div v-if="completed" class="transfer" role="status">
      <span>{{ words.hubDone }} · {{ completed.repo }}</span>
      <button
        v-if="completed.folder && role && active !== completed.folder"
        class="btn primary"
        :disabled="busy"
        @click="use(completed.folder)"
      >
        {{ useLabel }}
      </button>
      <b v-else-if="completed.folder === active">{{ words.hubUsed }}</b>
    </div>
    <p v-if="error" class="small warn" role="alert">{{ error }}</p>
    <p v-if="searched && !rows.length" class="small">{{ words.hubEmpty }}</p>
    <div v-if="rows.length" class="results">
      <label class="small hub-filter"
        ><input type="checkbox" v-model="compatible" />{{ tr('Compatible only') }}</label
      >
      <div v-for="row in visibleRows" :key="row.repo" class="result">
        <div class="model">
          <a :href="'https://huggingface.co/' + row.repo" target="_blank" rel="noopener"
            >{{ row.repo }} <ExternalLink :size="12"
          /></a>
          <button
            v-if="row.snapshot && !row.snapshot.folder"
            type="button"
            class="linkbtn"
            :disabled="disabled"
            @click="localImportRequest = { repo: row.repo, role }"
          >
            {{ lang === 'zh' ? '使用本地文件…' : 'Use local files…' }}
          </button>
          <div v-if="row.snapshot" class="small" :title="row.snapshot.revision">
            {{ modelSize(row.snapshot.size) }} · {{ runtimeName(runtimeOf(row)) }} ·
            {{ row.snapshot.licence || words.hubUnknown }}
            <span v-if="row.snapshot.folder" class="installed"> · {{ tr('Installed') }}</span>
          </div>
          <div v-else-if="row.issue" class="small warn">
            {{ row.issue }}
            <MetadataAdvice v-if="!row.offers?.length" :repo="row.repo" />
            <!-- inside the issue: an element between the branches would take over their v-else -->
            <div v-for="offer in row.offers ?? []" :key="offer.runtime + offer.version" class="offer">
              {{ offerText(offer) }}
              <button class="linkbtn" @click="openOffer(offer)">
                {{ words.rtOpenRuntimes }}
              </button>
            </div>
          </div>
          <div v-else class="small"><span class="spin"></span> {{ words.hubCheck }}</div>
          <div v-if="row.snapshot" class="small"><HardwareBadge :hardware="row.snapshot.hardware" /></div>
          <label
            v-if="row.snapshot && !row.snapshot.folder && runtimeChoices(row.snapshot).length > 1"
            class="runtime small"
          >
            {{ words.hubRuntime }}
            <select
              class="field"
              :value="runtimeOf(row)"
              :aria-label="words.hubRuntimeFor.replace('{repo}', row.repo)"
              :disabled="disabled"
              @change="chooseRuntime(row, $event)"
            >
              <option v-for="choice in runtimeChoices(row.snapshot)" :key="choice" :value="choice">
                {{ runtimeLabel(row.snapshot, choice) }}
              </option>
            </select>
          </label>
          <div v-if="row.snapshot && !row.snapshot.chat" class="small warn">{{ words.hubNoChat }}</div>
        </div>
        <template v-if="row.snapshot">
          <button
            v-if="row.snapshot.folder && needsSetup(row.snapshot.folder)"
            class="btn"
            :disabled="disabled"
            @click="setupRuntime(row.snapshot.runtime)"
          >
            {{ words.setupRuntime.replace('{runtime}', runtimeName(row.snapshot.runtime)) }}
          </button>
          <span v-else-if="row.snapshot.folder && active === row.snapshot.folder" class="used" role="status"
            ><Check :size="15" />{{ words.hubUsed }}</span
          >
          <button
            v-else-if="row.snapshot.folder"
            class="btn primary"
            :disabled="disabled"
            @click="use(row.snapshot.folder)"
          >
            {{ useLabel }}
          </button>
          <button
            v-else-if="!(running && transfer?.repo === row.repo)"
            class="btn"
            :disabled="disabled"
            @click="download(row)"
          >
            <Download :size="14" />{{ words.download }}
          </button>
        </template>
      </div>
      <p v-if="compatible && checking" class="small" role="status">
        <span class="spin"></span> {{ tr('Checking compatibility… ({n})', { n: checking }) }}
      </p>
      <p v-else-if="compatible && !visibleRows.length" class="small" role="status">
        {{ tr('No compatible builds in these results.') }}
        <button class="linkbtn" @click="compatible = false">{{ tr('Show all results') }}</button>
      </p>
      <button v-if="remaining.length" class="linkbtn more" :disabled="disabled" @click="more">
        {{ words.hubMore }}
      </button>
    </div>
    <p v-if="rows.length" class="small">{{ words.hubAdvice }}</p>
  </section>
</template>
<style scoped>
.chat-hub {
  padding: 14px 16px;
  background: color-mix(in srgb, var(--accent) 5%, var(--sheet));
  border: 1px solid var(--sel-edge);
  border-radius: 13px;
  overflow-wrap: anywhere;
}
.title,
.examples,
.controls,
.result,
.transfer,
.used,
.clear {
  display: flex;
  align-items: center;
  gap: 8px;
}
.title > svg {
  color: var(--accent-text);
}
.title h3 {
  margin: 0;
  font-size: 14px;
}
.clear {
  margin-left: auto;
  gap: 3px;
  font-size: 12px;
}
.controls {
  margin-top: 12px;
}
.controls .field,
.controls .btn {
  height: 32px;
}
.controls select {
  max-width: 29%;
}
.controls .btn {
  padding: 0 18px;
}
.query {
  flex: 1;
  position: relative;
  min-width: 0;
}
.query svg {
  position: absolute;
  left: 9px;
  top: 50%;
  transform: translateY(-50%);
  color: var(--label2);
}
.query input {
  min-width: 0;
  width: 100%;
  padding-left: 30px;
}
.examples,
.transfer,
p,
.chat-hub > div.small {
  margin: 10px 0 0;
}
.examples {
  color: var(--label2);
  font-size: 12px;
  flex-wrap: wrap;
  gap: 6px;
}
.examples button {
  border: 0;
  background: var(--sel);
  color: var(--accent-text);
  padding: 3px 9px;
  border-radius: 14px;
  font-size: 12px;
}
.examples button:hover {
  background: var(--sel-edge);
}
.results {
  margin-top: 12px;
  background: var(--sheet);
  border-radius: 9px;
  padding: 0 12px;
}
.result,
.transfer {
  justify-content: space-between;
  flex-wrap: wrap;
}
.result {
  padding: 11px 0;
}
.result + .result,
.more {
  border-top: 1px solid var(--sep);
}
.model {
  flex: 1 1 215px;
  min-width: 0;
}
.model a {
  font-weight: 600;
  color: var(--label);
}
.model a:hover {
  color: var(--accent-text);
}
.model .small {
  margin-top: 4px;
}
.installed {
  color: var(--green);
}
.runtime {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--label2);
}
.runtime .field {
  height: 26px;
  max-width: 100%;
  font-size: 12px;
}
.used {
  color: var(--green);
  gap: 4px;
}
.more {
  display: block;
  width: 100%;
  padding: 10px 0;
}
@media (max-width: 540px) {
  .controls {
    flex-wrap: wrap;
  }
  .controls select {
    max-width: 100%;
    width: 100%;
  }
  .chat-hub {
    padding: 12px;
  }
  .controls .btn {
    padding: 0 12px;
  }
}
</style>
