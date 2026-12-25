<script setup lang="ts">
// Settings › Runtimes: one compact row per runtime library with the version in use and ONE recommended action (install
// the verified version, update to a newer verified one, or check for updates); everything else (channels, other
// versions, manual install, pins, details) sits in a collapsed Advanced area. Every button is a request the server says
// works here (runtime.actions, runtime.recommended); nothing runs on its own.
import { computed, onActivated, onUnmounted, reactive, ref, watch } from 'vue'
import {
  ChevronRight,
  RefreshCw,
  Undo2,
  Download,
  Trash2,
  Pin,
  PinOff,
  Check,
  TriangleAlert,
} from '@lucide/vue'
import { messages } from '../../locales/messages'
import { serverText } from '../../api/shared'
import { runtimeName } from './runtimes'
import { fileSize } from './modelStorage'
import {
  CHANNEL_WORDS,
  activeVersion,
  can,
  canMove,
  candidates,
  checkText,
  commitId,
  installRequest,
  summaryState,
  jobText,
  missingStable,
  modelGroups,
  newReleases,
  recommendation,
  recommendedRequest,
  runtimeCommands as api,
  runtimeFocus,
  validationText,
  type Job,
  type Listing,
  type Program,
  type Runtime,
  type RuntimeVersion,
} from './runtimeManager'

const props = defineProps<{ lang: 'en' | 'zh' }>()
const emit = defineEmits<{ changed: [uses?: Runtime['uses']] }>()
const words = computed(() => messages[props.lang] as Record<string, string>)
const data = ref<Listing>()
const job = ref<Job>({ state: 'idle' })
const error = ref('')
/** What the last instant action (check, remove, unpin, check models) did; cleared by the next action. */
const done = ref('')
const pending = ref(false)
const channel = reactive<Record<string, 'stable' | 'latest' | 'experimental'>>({})
const commit = reactive<Record<string, string>>({})
/** Per runtime: whether Advanced is open, the installed version shown there, and the version chosen to install. */
const advanced = reactive<Record<string, boolean>>({})
const picked = reactive<Record<string, string>>({})
const candidate = reactive<Record<string, string>>({})
const suggested = reactive<Record<string, string>>({})
let timer: number | undefined
let disposed = false
const running = computed(() => job.value.state === 'running')
const busy = computed(() => running.value || pending.value)
const name = (id: string) =>
  data.value?.programs?.find((p) => p.id === id)?.name ??
  data.value?.runtimes.find((r) => r.id === id)?.name ??
  runtimeName(id)

function message(reason: unknown) {
  return reason instanceof Error ? serverText(reason.message) : words.value.assistantUnavailable
}
async function refresh() {
  try {
    data.value = await api.list()
    track(data.value.job)
  } catch (reason) {
    error.value = message(reason)
  }
}
function track(next: Job, submitted = false) {
  const was = job.value.state
  job.value = next
  window.clearTimeout(timer)
  if (disposed) return
  if (next.state === 'running') timer = window.setTimeout(poll, 1000)
  else if (was === 'running' || submitted) {
    // A refused switch for the listening Reviewer is worded in the job bar, with its way out.
    if (next.state === 'error' && next.code !== 'listening') error.value = serverText(next.error ?? '')
    void refresh()
    if (next.state === 'done')
      emit('changed', data.value?.runtimes.find((r) => r.id === next.runtime)?.uses ?? 'plugins')
  }
}
async function poll() {
  try {
    track(await api.job())
  } catch (reason) {
    if (!disposed) timer = window.setTimeout(poll, 3000)
    error.value = message(reason)
  }
}
async function act(
  work: () => Promise<Job | Listing>,
  said?: (listing: Listing) => string,
  uses?: Runtime['uses'],
) {
  if (busy.value) return
  pending.value = true
  error.value = ''
  done.value = ''
  try {
    const result = await work()
    if ('runtimes' in result) {
      data.value = result
      track(result.job) // the server forgets a finished job once something else changed: hide its banner
      done.value = said?.(result) ?? ''
      emit('changed', uses)
    } else track(result, true)
  } catch (reason) {
    error.value = message(reason)
  } finally {
    pending.value = false
  }
}
onActivated(() => {
  if (!busy.value) void refresh()
})
onUnmounted(() => {
  disposed = true
  window.clearTimeout(timer)
})

const choice = (r: Runtime) => channel[r.id] ?? 'stable'
const typedCommit = (r: Runtime) => commitId(commit[r.id] ?? '')
const when = (seconds?: number) =>
  seconds ? new Date(seconds * 1000).toLocaleString(props.lang === 'zh' ? 'zh-CN' : 'en') : ''
const SOURCES: Record<string, string> = {
  studio: 'rtSourceStudio',
  existing: 'rtSourceExisting',
  'bundled lock': 'rtSourceLock',
  pypi: 'rtSourcePypi',
  github: 'rtSourceGithub',
  plugin: 'rtSourcePlugin',
}
const WHY: Record<string, string> = {
  active: 'rtWhyActive',
  'pinned by a model': 'rtWhyPinned',
  "Studio's own version": 'rtWhyStudio',
  'made by an earlier Studio; kept where it is': 'rtWhyEarlier',
  "managed by each model's set-up": 'rtWhyPlugin',
  "the plugin's own environment; kept where it is": 'rtWhyPluginEnv',
}
function facts(v: RuntimeVersion) {
  return [
    words.value[CHANNEL_WORDS[v.channel]],
    v.backend ? (words.value['rtBackend_' + v.backend] ?? v.backend) : '',
    words.value[SOURCES[v.source] ?? ''] ?? v.source,
    v.commit ? v.commit.slice(0, 12) : '',
    v.title ?? '',
  ]
    .filter(Boolean)
    .join(' · ')
}
function remove(r: Runtime, v: RuntimeVersion) {
  const ask = words.value.rtRemoveConfirm.replace('{runtime}', r.name).replace('{version}', v.label)
  if (window.confirm(ask))
    void act(
      () => api.remove(r.id, v.id),
      () => words.value.rtRemoved.replace('{runtime}', r.name).replace('{version}', v.label),
      r.uses,
    )
}
/** Check for updates, say what was found, and open the channel that lists it. */
function check(r: Runtime) {
  void act(
    () => api.check(r.id),
    (listing) => {
      const now = listing.runtimes.find((x) => x.id === r.id) ?? r
      if (choice(r) === 'stable' && newReleases(now).length) channel[r.id] = 'latest'
      else if (choice(r) === 'stable' && now.updates?.commits.some((c) => !c.installed))
        channel[r.id] = 'experimental'
      return checkText(now, words.value)
    },
  )
}
const notice = (r: Runtime) =>
  r.notice &&
  words.value.rtFallback
    .replace('{version}', r.notice.version)
    .replace('{fallback}', r.notice.fallback)
    .replace('{error}', r.notice.error)
/** The installed version Advanced shows: the one chosen there, else the active one, else the first. */
function shown(r: Runtime) {
  return r.versions.find((v) => v.id === picked[r.id]) ?? activeVersion(r) ?? r.versions[0]
}
const available = (r: Runtime) => candidates(r, choice(r), words.value, suggested[r.id])
/** The version chosen to install in the current channel (the first one offered until the user picks). */
function chosen(r: Runtime) {
  const offered = available(r)
  return offered.find((c) => c.id === candidate[r.id])?.id ?? offered[0]?.id ?? ''
}
function installChosen(r: Runtime, activate: boolean) {
  const id = choice(r) === 'experimental' ? typedCommit(r) : chosen(r)
  if (id) void act(() => api.install(installRequest(r.id, choice(r), id, activate)))
}
/** Run the recommended action: install or update installs the verified version and switches only after validation. */
function recommended(r: Runtime) {
  const rec = r.recommended
  if (!rec) return
  if (rec.action === 'check') return check(r)
  const run = recommendedRequest(r.id, rec)
  if (run?.kind === 'activate') void act(() => api.activate(run.runtime, run.version))
  else if (run) void act(() => api.install(run.request))
}
const ui = (en: string, zh: string) => (props.lang === 'zh' ? zh : en)
declare function ask(title: string, detail: string, yes: string, destructive: boolean): Promise<boolean>
const groups = computed(() =>
  (['installed', 'available', 'elsewhere'] as const)
    .map((id) => ({
      id,
      title: {
        installed: ui('Installed', '已安装'),
        available: ui('Available', '可下载'),
        elsewhere: ui('For other computers', '适用于其他电脑'),
      }[id],
      libraries: (data.value?.runtimes ?? []).filter(
        (r) => (r.versions.length ? 'installed' : r.available ? 'available' : 'elsewhere') === id,
      ),
      programs: (data.value?.programs ?? []).filter(
        (p) => !p.worker && (p.installed || p.bytes ? 'installed' : 'available') === id,
      ),
    }))
    .filter((g) => g.libraries.length || g.programs.length),
)
const workers = computed(() => data.value?.programs?.filter((p) => p.worker) ?? [])
function dependents(r: Runtime | Program) {
  if (!('versions' in r)) return r.models ?? []
  return [
    ...new Set(
      r.versions.flatMap((v) =>
        v.models.filter((m) => (m.using || m.pinned) && m.ready !== false).map((m) => m.label),
      ),
    ),
  ]
}
function current(r: Runtime | Program) {
  const models = dependents(r)
  const version =
    'versions' in r ? (activeVersion(r) ?? r.versions[0])?.label : r.installed ? r.version : ''
  const status = models.length
    ? ui(
        'Used by ' + models.length + (models.length === 1 ? ' model' : ' models'),
        models.length + ' 个模型使用',
      )
    : ui('No models using it', '暂无模型使用')
  if ('versions' in r && !r.active) return summaryState(r, words.value)
  if (!version) return ui('Runs compatible audio models', '运行兼容的音频模型')
  return [version, status, ...('bytes' in r && r.bytes ? [fileSize(r.bytes)] : [])].join(' · ')
}
async function uninstall(r: Runtime | Program) {
  const versions = 'versions' in r ? r.versions.map((v) => v.id) : [r.version]
  const names = dependents(r)
  const detail = [
    names.length
      ? ui('These models will need this runtime again: ', '以下模型需要重新安装该运行时：') +
        names.join(', ')
      : '',
    ui(
      'Removes all versions and clears version pins. Model files, projects and shared dependencies stay on disk.',
      '移除全部版本并清除版本固定。保留模型文件、项目和共享依赖。',
    ),
  ]
    .filter(Boolean)
    .join(' ')
  if (
    await ask(
      ui('Uninstall ' + r.name + '?', '卸载 ' + r.name + '？'),
      detail,
      ui('Uninstall', '卸载'),
      true,
    )
  )
    await act(
      () => api.uninstall(r.id, versions),
      () => ui('Uninstalled ', '已卸载 ') + r.name,
      'uses' in r ? r.uses : 'plugins',
    )
}
function checkAll() {
  void act(api.checkAll, (listing) => {
    const checked = Object.values(listing.checks ?? {})
    const failures = checked.filter((c) => c.error).length
    return (
      ui('Checked ' + checked.length + ' runtimes', '已检查 ' + checked.length + ' 个运行时') +
      (failures ? ui(' · ' + failures + ' failed', ' · ' + failures + ' 个失败') : '')
    )
  })
}
function programNotice(p: Program) {
  const latest = data.value?.checks?.[p.id]?.latest
  if (!latest) return ''
  return latest.localeCompare(p.version, 'en', { numeric: true }) > 0
    ? ui('Upstream ' + latest + ' is awaiting verification.', '上游 ' + latest + ' 待验证。')
    : ui('Up to date', '已是最新版本')
}
/** Find a Model's offer: open that runtime's Advanced area with the offered version chosen. */
watch(
  [runtimeFocus, data],
  ([focus, listing]) => {
    if (!focus || !listing) return
    const r = listing.runtimes.find((x) => x.id === focus.runtime)
    if (!r) return
    advanced[r.id] = true
    const installed = r.versions.find(
      (v) => v.id === focus.version || (!focus.installed && v.version === focus.label),
    )
    if (installed) picked[r.id] = installed.id
    else if (focus.installed) picked[r.id] = focus.version
    else {
      channel[r.id] = 'latest'
      suggested[r.id] = focus.label
      candidate[r.id] = focus.label
    }
    runtimeFocus.value = null
  },
  { immediate: true },
)
defineExpose({ refresh })
</script>
<template>
  <section class="runtimes" :aria-label="words.runtimes">
    <div class="runtime-controls">
      <span class="small">{{ ui('Updates use verified builds.', '更新使用已验证的版本。') }}</span>
      <button class="btn" :disabled="busy || !groups.some((g) => g.id === 'installed')" @click="checkAll">
        <RefreshCw :size="14" />{{ words.rtCheck }}
      </button>
    </div>
    <div v-if="job.state !== 'idle'" class="job" :class="job.state" role="status">
      <span>
        <span v-if="running" class="spin"></span>
        {{ jobText(job, words, name) }}
        <span v-if="running && job.log?.length" class="log">{{ job.log[job.log.length - 1] }}</span>
      </span>
      <button v-if="running" class="btn" @click="act(api.cancel)">{{ words.rtCancel }}</button>
      <button
        v-if="job.state === 'error' && job.code === 'listening' && job.runtime && job.folder"
        class="btn"
        :disabled="busy"
        @click="act(() => api.pin(job.runtime!, job.folder!, job.keep ?? 'app'))"
      >
        <Pin :size="12" />{{ words.rtKeepOnStudio.replace('{model}', job.label ?? '') }}
      </button>
      <button
        v-else-if="job.state === 'error' || job.state === 'stopped'"
        class="btn"
        :disabled="busy"
        @click="act(api.retry)"
      >
        {{ words.rtRetry }}
      </button>
    </div>
    <p v-if="error" class="small warn" role="alert">{{ error }}</p>
    <p v-else-if="done" class="small done" role="status">{{ done }}</p>
    <div v-for="group in groups" :key="group.id" class="runtime-group">
      <h4>{{ group.title }}</h4>
      <div class="group">
        <section
          v-for="r in group.libraries"
          :key="r.id"
          class="runtime"
          :data-runtime="r.id"
          :aria-labelledby="'rt-' + r.id"
        >
          <div class="group">
            <div class="gr setrow compact">
              <div class="glabel">
                <div class="summary">
                  <button
                    class="expand"
                    :id="'rt-' + r.id"
                    :aria-expanded="!!advanced[r.id]"
                    :disabled="!r.manage"
                    @click="advanced[r.id] = !advanced[r.id]"
                  >
                    {{ r.name }}<ChevronRight v-if="r.manage" :size="14" />
                  </button>
                </div>
                <span class="hint" dir="auto">{{ current(r) }}</span>
                <span v-if="!r.available" class="hint">{{ words.rtNotHere }}</span>
                <span v-else-if="!r.manage && r.reason" class="hint">{{ r.reason[lang] }}</span>
                <span v-if="r.updates && recommendation(r, words, when)?.hint" class="hint">{{
                  recommendation(r, words, when)!.hint
                }}</span>
                <span class="hint warn" v-if="data?.checks?.[r.id]?.error">{{
                  data.checks[r.id].error
                }}</span>
                <span v-if="r.notice" class="hint warn" role="alert"
                  ><TriangleAlert :size="13" /> {{ notice(r) }}</span
                >
              </div>
              <div class="actions">
                <button
                  v-if="r.recommended?.action !== 'check' && recommendation(r, words, when)"
                  class="btn primary"
                  :disabled="busy"
                  :data-action="r.recommended?.action"
                  @click="recommended(r)"
                >
                  <Download :size="14" aria-hidden="true" />
                  {{
                    r.recommended?.action === 'install'
                      ? words.rtInstall
                      : recommendation(r, words, when)!.label
                  }}
                </button>
                <button
                  v-if="r.manage && r.versions.length"
                  class="btn uninstall"
                  :disabled="busy"
                  @click="uninstall(r)"
                >
                  <Trash2 :size="14" />{{ ui('Uninstall', '卸载') }}
                </button>
              </div>
            </div>
          </div>

          <div v-if="r.manage && advanced[r.id]" class="advanced">
            <div class="lbl-top">{{ words.rtAdvanced }}</div>
            <p v-if="activeVersion(r)" class="hint small">
              {{ facts(activeVersion(r)!) }} · {{ validationText(activeVersion(r)!.validation, words) }}
            </p>
            <div v-if="r.previous && can(r, 'rollback')" class="part rollback">
              <button
                class="linkbtn"
                :disabled="busy"
                data-action="rollback"
                @click="act(() => api.rollback(r.id))"
              >
                <Undo2 :size="13" aria-hidden="true" />{{
                  (r.previous.default ? words.rtRollbackDefault : words.rtRollbackTo).replace(
                    '{version}',
                    r.previous.label,
                  )
                }}
              </button>
              <span v-if="r.previous.default" class="hint">{{ words.rtRollbackDefaultHint }}</span>
            </div>
            <div v-if="r.versions.length" class="part">
              <label class="lbl-top">
                {{ words.rtInstalledVersions }}
                <select
                  v-if="r.versions.length > 1"
                  class="field"
                  :value="shown(r)?.id"
                  @change="picked[r.id] = ($event.target as HTMLSelectElement).value"
                >
                  <option v-for="v in r.versions" :key="v.id" :value="v.id">
                    {{ v.label }} · {{ words[CHANNEL_WORDS[v.channel]]
                    }}{{ v.active ? ' · ' + words.rtActive : '' }}
                  </option>
                </select>
              </label>
              <div v-if="shown(r)" class="group">
                <div
                  v-for="v in [shown(r)!]"
                  :key="v.id"
                  class="gr setrow version"
                  :data-version="v.id"
                  :aria-current="v.active ? 'true' : undefined"
                >
                  <div class="glabel">
                    <div class="summary">
                      <b dir="ltr">{{ v.label }}</b>
                      <span v-if="v.active" class="tag on"><Check :size="12" />{{ words.rtActive }}</span>
                      <span v-else-if="v.default" class="tag">{{ words.rtDefault }}</span>
                    </div>
                    <span class="hint">{{ facts(v) }}</span>
                    <span
                      v-if="v.id !== 'app'"
                      class="hint"
                      :class="{ warn: v.validation && !v.validation.ok }"
                    >
                      {{ validationText(v.validation, words) }}
                    </span>
                    <span
                      v-if="v.discovery"
                      :title="v.discovery.reason || undefined"
                      class="hint"
                      :class="{ warn: v.discovery.status === 'failed' }"
                    >
                      {{
                        v.discovery.status === 'ready'
                          ? ui('Model families detected', '检测到的模型系列') + ' · ' + v.discovery.families
                          : v.discovery.status === 'failed'
                            ? ui(
                                'Could not read this version. Using the bundled catalog.',
                                '无法读取此版本，正在使用内置目录。',
                              )
                            : ui('Using the bundled model catalog', '正在使用内置模型目录')
                      }}
                    </span>
                    <div class="models small">
                      <template v-if="modelGroups(v).using.length">
                        {{ words.rtUsedBy }}:
                        <span v-for="m in modelGroups(v).using" :key="m.label" class="model">
                          {{ m.label }}<em v-if="m.pinned"> ({{ words.rtPinned }})</em
                          ><em v-if="m.listens" class="hint"> · {{ words.rtListens }}</em>
                          <button
                            v-if="m.pinned && can(r, 'pin') && m.folder && canMove(m, r.active)"
                            class="linkbtn"
                            :disabled="busy"
                            :title="words.rtUnpin"
                            @click="
                              act(
                                () => api.pin(r.id, m.folder!, null),
                                () =>
                                  words.rtUnpinned.replace('{model}', m.label).replace('{runtime}', r.name),
                                r.uses,
                              )
                            "
                          >
                            <PinOff :size="12" />{{ words.rtUnpin }}
                          </button>
                        </span>
                      </template>
                      <span v-else class="hint">{{ words.rtNoModels }}</span>
                      <template v-if="modelGroups(v).fits.length">
                        <br />{{ words.rtFits }}:
                        <span v-for="m in modelGroups(v).fits" :key="m.label" class="model">
                          {{ m.label }}
                          <button
                            v-if="can(r, 'pin') && m.folder && canMove(m, v.id, true)"
                            class="linkbtn"
                            :disabled="busy"
                            :title="words.rtPinTitle.replace('{model}', m.label)"
                            @click="act(() => api.pin(r.id, m.folder!, v.id))"
                          >
                            <Pin :size="12" />{{ words.rtPin }}
                          </button>
                        </span>
                      </template>
                    </div>
                    <details v-if="v.packages.length">
                      <summary>
                        {{ words.rtDependencies.replace('{n}', String(v.packages.length)) }}
                      </summary>
                      <span dir="ltr">{{ v.packages.map(([n, ver]) => `${n} ${ver}`).join(', ') }}</span>
                    </details>
                  </div>
                  <div class="actions">
                    <button
                      v-if="!v.active && can(r, 'activate')"
                      class="btn"
                      :disabled="busy"
                      @click="act(() => api.activate(r.id, v.id))"
                    >
                      {{ words.rtUse }}
                    </button>
                    <button
                      v-if="v.discovery || (can(r, 'probe') && r.uses === 'chat')"
                      class="linkbtn"
                      :disabled="busy"
                      @click="
                        act(
                          () => api.probe(r.id, v.id),
                          v.discovery
                            ? undefined
                            : () =>
                                words.rtProbed.replace('{runtime}', r.name).replace('{version}', v.label),
                          r.uses,
                        )
                      "
                    >
                      {{
                        v.discovery ? ui('Refresh model support', '刷新模型支持信息') : words.rtCheckModels
                      }}
                    </button>
                    <button
                      v-if="can(r, 'remove') && v.removable"
                      class="linkbtn icon"
                      :disabled="busy"
                      :title="words.rtRemove"
                      :aria-label="words.rtRemove + ' ' + v.label"
                      @click="remove(r, v)"
                    >
                      <Trash2 :size="14" />
                    </button>
                    <span v-else-if="v.why && !v.active" class="hint small">{{
                      words[WHY[v.why] ?? ''] ?? v.why
                    }}</span>
                  </div>
                </div>
              </div>
            </div>

            <div v-if="can(r, 'install')" class="part install">
              <div class="lbl-top head">
                <span>{{ words.rtInstallOther }}</span>
                <button v-if="can(r, 'check')" class="linkbtn" :disabled="busy" @click="check(r)">
                  <RefreshCw :size="13" aria-hidden="true" />{{ words.rtCheck }}
                </button>
              </div>
              <div class="channels" role="radiogroup" :aria-label="r.name">
                <label v-for="c in ['stable', 'latest', 'experimental'] as const" :key="c">
                  <input
                    type="radio"
                    :name="'ch-' + r.id"
                    :value="c"
                    :checked="choice(r) === c"
                    @change="channel[r.id] = c"
                  />
                  {{ words[CHANNEL_WORDS[c]] }}
                </label>
              </div>
              <p class="small hint">
                {{
                  choice(r) === 'stable'
                    ? words.rtStableHint
                    : choice(r) === 'latest'
                      ? words.rtLatestHint
                      : words.rtExperimentalHint
                }}
                <template v-if="choice(r) !== 'stable'">
                  {{
                    r.updates
                      ? words.rtChecked.replace('{when}', when(r.updates.checked))
                      : words.rtNeverChecked
                  }}
                </template>
              </p>
              <template v-if="choice(r) !== 'experimental'">
                <div v-if="available(r).length" class="offer">
                  <select
                    class="field"
                    :aria-label="words.rtVersion"
                    :value="chosen(r)"
                    @change="candidate[r.id] = ($event.target as HTMLSelectElement).value"
                  >
                    <option v-for="c in available(r)" :key="c.id" :value="c.id">
                      {{ c.text }}
                    </option>
                  </select>
                  <span>
                    <button class="btn" :disabled="busy" @click="installChosen(r, false)">
                      <Download :size="14" />{{ words.rtInstall }}
                    </button>
                    <button class="btn" :disabled="busy" @click="installChosen(r, true)">
                      {{ words.rtInstallUse }}
                    </button>
                  </span>
                </div>
                <p v-else-if="choice(r) === 'stable'" class="small hint">✓ {{ words.rtStable }}</p>
                <p v-else class="small hint">{{ r.updates ? words.rtNoUpdates : words.rtNoCandidates }}</p>
              </template>
              <template v-else>
                <select
                  v-if="candidates(r, 'experimental', words).length"
                  class="field"
                  :aria-label="words.rtVersion"
                  :value="typedCommit(r)"
                  @change="commit[r.id] = ($event.target as HTMLSelectElement).value"
                >
                  <option value="" disabled>{{ words.rtVersion }}</option>
                  <option v-for="c in candidates(r, 'experimental', words)" :key="c.id" :value="c.id">
                    {{ c.text }}
                  </option>
                </select>
                <div class="offer">
                  <input
                    v-model="commit[r.id]"
                    class="field mono"
                    spellcheck="false"
                    :placeholder="words.rtCommitHint.replace('{repo}', r.repository)"
                    :aria-label="words.rtCommit"
                  />
                  <button class="btn" :disabled="busy || !typedCommit(r)" @click="installChosen(r, false)">
                    <Download :size="14" />{{ words.rtInstall }}
                  </button>
                </div>
              </template>
            </div>
          </div>

          <details v-else-if="!r.manage && r.versions.length" class="advanced">
            <summary>{{ words.rtDetails }}</summary>
            <p v-for="v in r.versions" :key="v.id" class="small hint">
              <b dir="ltr">{{ v.label }}</b> · {{ facts(v) }}
              <template v-if="v.models.length"> · {{ v.models.map((m) => m.label).join(', ') }}</template>
            </p>
          </details>
        </section>

        <section
          v-for="p in group.programs"
          :key="p.id"
          class="runtime"
          :data-runtime="p.id"
          :aria-label="p.name"
        >
          <div class="gr setrow compact">
            <div class="glabel">
              <button
                class="expand"
                :aria-expanded="!!advanced[p.id]"
                @click="advanced[p.id] = !advanced[p.id]"
              >
                {{ p.name }}<ChevronRight :size="14" />
              </button>
              <span class="hint">{{ current(p) }}</span>
              <span class="hint" v-if="programNotice(p)">{{ programNotice(p) }}</span>
              <span class="hint warn" v-if="data?.checks?.[p.id]?.error">{{
                data.checks[p.id].error
              }}</span>
            </div>
            <div class="actions">
              <button
                v-if="!p.installed"
                class="btn primary"
                :disabled="busy"
                @click="act(() => api.program(p))"
              >
                <Download :size="14" />{{ p.bytes ? ui('Repair', '修复') : words.rtInstall }}
              </button>
              <button
                v-if="group.id === 'installed'"
                class="btn uninstall"
                :disabled="busy"
                @click="uninstall(p)"
              >
                <Trash2 :size="14" />{{ ui('Uninstall', '卸载') }}
              </button>
            </div>
          </div>
          <div v-if="advanced[p.id]" class="advanced small">
            <div>{{ ui('Verified version', '已验证版本') }} · {{ p.version }}</div>
            <div v-for="model in p.models" :key="model">{{ model }}</div>
            <div v-for="path in p.paths" :key="path" dir="ltr">{{ path }}</div>
          </div>
        </section>
      </div>
    </div>
    <details v-if="workers.length" class="worker-list">
      <summary>{{ ui('Specialized audio workers', '专用音频工作环境') }}</summary>
      <p class="hint">
        {{
          ui(
            'These workers use the dependency versions tested with this Studio release.',
            '这些工作环境使用当前版本测试过的依赖。',
          )
        }}
      </p>
      <div class="group">
        <div v-for="p in workers" :key="p.id" :data-runtime="p.id" class="gr setrow compact">
          <div class="glabel">
            <b>{{ p.name }}</b><span class="hint">{{
              p.installed
                ? current(p)
                : p.present
                  ? ui('Incomplete installation', '安装未完成')
                  : ui('Not installed', '尚未安装')
            }}</span>
          </div>
          <div class="actions">
            <button v-if="!p.installed" class="btn" :disabled="busy" @click="act(() => api.program(p))">
              <Download :size="14" />{{ p.present ? ui('Repair', '修复') : words.rtInstall }}
            </button>
            <button v-if="p.present" class="btn uninstall" :disabled="busy" @click="uninstall(p)">
              <Trash2 :size="14" />{{ ui('Uninstall', '卸载') }}
            </button>
          </div>
        </div>
      </div>
    </details>
    <section v-if="data?.unsupported.length" class="setgroup">
      <div class="lbl-top">{{ words.rtUnsupported }}</div>
      <p v-if="data.unsupported.some((m) => !m.fits.length)" class="small hint">
        {{ words.rtUnsupportedHint }}
      </p>
      <div class="group">
        <div v-for="m in data.unsupported" :key="m.folder" class="gr setrow">
          <div class="glabel">
            <b>{{ m.label }}</b>
            <span class="hint" dir="ltr">{{ m.model_type }}</span>
            <span v-for="fit in m.fits" :key="fit.runtime + fit.version" class="hint">
              {{
                words.rtOfferInstalled
                  .replace('{runtime}', name(fit.runtime))
                  .replace('{version}', fit.version)
              }}
              <button
                class="linkbtn"
                :disabled="busy"
                @click="act(() => api.pin(fit.runtime, m.folder, fit.version))"
              >
                <Pin :size="12" />{{ words.rtPin }}
              </button>
            </span>
          </div>
        </div>
      </div>
    </section>
  </section>
</template>
<style scoped>
.intro {
  margin: 0 2px 14px;
}
.job {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  margin-bottom: 12px;
  border-radius: 8px;
  background: var(--hover);
  font-size: 13px;
}
.done {
  margin: 0 2px 12px;
  color: var(--label2);
}
.job .log {
  display: block;
  color: var(--label2);
  font-size: 11px;
  font-family: ui-monospace, monospace;
  overflow-wrap: anywhere;
}
.worker-list {
  margin-top: 20px;
}
.worker-list summary {
  font-size: 13px;
  font-weight: 600;
}
.runtime-group h4 {
  margin: 21px 2px 8px;
}
.runtime-group > .group {
  padding: 0 12px;
}
.runtime-group .runtime {
  margin: 0;
  padding: 0;
}
.runtime-group .runtime + .runtime {
  border-top: 1px solid var(--sep);
}
.runtime > .group {
  background: transparent;
  padding: 0;
  margin: 0;
}
.runtime .compact {
  display: flex;
  gap: 10px;
  padding: 13px 2px;
}
.expand,
.runtime-controls,
.runtime-controls button {
  display: flex;
  align-items: center;
  gap: 6px;
}
.runtime-controls {
  justify-content: space-between;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.expand {
  color: var(--label);
  font: inherit;
  font-weight: 600;
  background: transparent;
  border: none;
  padding: 0;
  cursor: pointer;
}
.expand[aria-expanded='true'] svg {
  transform: rotate(90deg);
}
.advanced {
  padding-bottom: 14px;
  overflow-wrap: anywhere;
}
.uninstall:hover {
  color: var(--red);
}
.compact {
  align-items: center;
  flex-wrap: wrap;
}
.compact > .glabel {
  flex: 1 1 260px; /* on a narrow screen the action wraps below the text instead of squeezing it */
}
.compact .summary {
  flex-wrap: wrap;
  column-gap: 6px;
}
.compact .summary b {
  white-space: nowrap;
}
.compact .actions {
  flex-wrap: wrap;
  justify-content: flex-end;
}
.btn.quiet {
  background: transparent;
  color: var(--accent-text);
  border: 1px solid color-mix(in srgb, currentColor 30%, transparent);
}
.actions .btn,
.actions .linkbtn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
}
.advanced {
  margin: 6px 2px 0;
}
.advanced > summary {
  padding: 2px 0;
}
.part {
  margin-top: 10px;
}
.part > .lbl-top select {
  margin-left: 8px;
  max-width: 60%;
}
.install select.field {
  flex: 1;
  min-width: 0;
}
.head {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.tools {
  display: flex;
  gap: 10px;
}
.tools .linkbtn,
.models .linkbtn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
}
.version {
  flex-wrap: wrap;
}
.glabel {
  min-width: 0;
  overflow-wrap: anywhere;
}
.summary {
  display: flex;
  align-items: center;
  gap: 6px;
}
.tag {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-size: 11px;
  font-weight: 550;
  padding: 2px 6px;
  border-radius: 5px;
  background: color-mix(in srgb, currentColor 10%, transparent);
}
.tag.on {
  color: var(--accent-text);
}
.models {
  margin-top: 3px;
}
.model + .model::before {
  content: ', ';
}
.actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
}
details {
  font-size: 12px;
  color: var(--label2);
}
summary {
  cursor: pointer;
  width: fit-content;
}
details span {
  user-select: text;
}
.install {
  margin: 10px 2px 0;
}
.channels {
  display: flex;
  gap: 16px;
}
.channels label {
  display: flex;
  align-items: center;
  gap: 5px;
}
.offer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin: 6px 0;
}
.offer .btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.offer .field {
  flex: 1;
  min-width: 0;
}
.mono {
  font-family: ui-monospace, monospace;
}
</style>
