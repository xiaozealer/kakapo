<script setup lang="ts">
import { namePrefixes } from '../../api/names'
import SettingsNavigation from './SettingsNavigation.vue'
import GeneralSettings from './GeneralSettings.vue'
import { settingsSection as section } from './preferences'
import ModelFiles from './ModelFiles.vue'
import ChatHub from './ChatHub.vue'
import LocalImport from './LocalImport.vue'
import { useModelStorage, fileSize } from './modelStorage'
import Plugins from './Plugins.vue'
import Runtimes from './Runtimes.vue'
import type { Role } from './catalog'
import { ref, computed, nextTick, onMounted, onUnmounted, reactive, watch } from 'vue'
import {
  RefreshCw,
  CloudDownload,
  HardDrive,
  ChevronDown,
  Plus,
  ChevronLeft,
  AudioLines,
} from '@lucide/vue'
import { roles, useModelRoles } from './modelRoles'
import ModelOptions from './ModelOptions.vue'
import { useModelOptions } from './modelOptions'
import LocalModelRow from './LocalModelRow.vue'
import { runtimeName } from './runtimes'
import { messages } from '../../locales/messages'
import { tr } from '../../api/shared'
import { commands as api, type catalog, type ModelRow as Row } from './catalog'
import ModelRow from './ModelRow.vue'
import CapabilityBadges from './CapabilityBadges.vue'
import {
  CAPABILITIES,
  GROUP_WORDS,
  localOperations,
  badges,
  capabilityOf,
  fold,
  preferred,
  series,
  sizeOf,
  standing,
  type Capability,
  type Series,
} from './capabilities'
import { focusRow, revealModel, revealedModel, localImportRequest } from './reveal'
import AssistantModel from './AssistantModel.vue'
import AssistantHooks from './AssistantHooks.vue'
import AssistantLimits from './AssistantLimits.vue'
import AssistantMode from './AssistantMode.vue'
import Icon from '../../components/Icon.vue'
const props = defineProps<{ view: ReturnType<typeof catalog>; lang: 'en' | 'zh' }>()
const hub = ref<InstanceType<typeof ChatHub>>()
const ui = (en: string, zh: string) => (props.lang === 'zh' ? zh : en)
const adding = ref(false)
function showAdd(add: boolean) {
  localImportRequest.value = undefined
  adding.value = add
  if (add) connected.value = ''
  discover.value = false
  importing.value = false
  cleanup.value = false
  query.value = ''
}
// Models that run from the user's own server on this computer, connected or not.
const servers = computed(() =>
  props.view.groups.flatMap((g) => g.rows.filter((r) => r.server && r.runsHere)),
)
const connected = ref('') // the server connected last: its row in My models offers the next step
const library = ref<HTMLElement>()
const notice = ref<HTMLElement>()
const plugins = ref<InstanceType<typeof Plugins>>()
async function managePlugin(id: string) {
  section.value = 'plugins'
  await nextTick()
  plugins.value?.focusPlugin(id)
}
async function showRoles() {
  section.value = 'ai'
  await nextTick()
  document.getElementById('assistant-model')?.focus()
}
async function viewProvider(row: Row) {
  section.value = 'library'
  revealModel(row.id)
  await showModel(row.id, !onDisk(row))
}
async function showModel(id: string, add = false) {
  showAdd(add)
  await nextTick()
  focusRow(library.value?.querySelector<HTMLElement>(`[data-plugin="${CSS.escape(id)}"]`))
}
function serverConnected(id: string) {
  connected.value = id
  storage.notice = ''
}
// The refreshed list no longer has the row under Add model. Follow it to My models.
watch(
  () => servers.value.some((r) => r.id === connected.value && r.server?.set_up),
  (ready) => {
    if (ready && adding.value) void showModel(connected.value)
  },
)
async function serverDisconnected(id: string) {
  connected.value = ''
  const name = servers.value.find((r) => r.id === id)?.name ?? id
  storage.notice = ui(
    `Disconnected ${name}. Kakapo does not stop your server. Connect again from Add model.`,
    `已断开 ${name}。Kakapo 不会停止你的服务，可从“添加模型”重新连接。`,
  )
  await nextTick()
  notice.value?.focus() // the row and its button are about to leave this list
}
const onDisk = (r: Row) => !!r.external || r.installed || storage.index.plugins.has(r.id)
function missingRuntime(row: Row) {
  const local = row.folder && selection.data?.llm.options.find((m) => m.id === row.folder)
  return local && local.needs_setup ? local.runtime : undefined
}
const discover = ref(false)
const importing = ref(false)
const importSession = ref(0)
watch(localImportRequest, async (request) => {
  if (!request) return
  section.value = 'library'
  adding.value = true
  cleanup.value = discover.value = false
  query.value = ''
  importSession.value++
  importing.value = true
  await nextTick()
  focusRow(library.value?.querySelector<HTMLElement>('.import-local'))
})
function togglePanel(panel: 'importing' | 'discover') {
  importing.value = panel === 'importing' && !importing.value
  discover.value = panel === 'discover' && !discover.value
}
const cleanup = ref(false)
const query = ref('')
const storage = useModelStorage(
  () => props.lang,
  () => props.view.busy || selection.saving || !!hub.value?.disabled,
  removed,
)
function refresh() {
  storage.notice = ''
  void selection.refresh()
  void api.refreshPluginModels()
}
function downloaded() {
  void selection.refresh()
}
async function setupRuntime(runtime: string) {
  await nextTick()
  await hub.value?.setupRuntime(runtime)
}
async function removed(speech: boolean) {
  hub.value?.clear()
  await Promise.all([selection.refresh(), api.afterUninstall(speech)])
}
async function reinstall(repo: string) {
  await find('assistant')
  await hub.value?.search(repo)
}
async function find(role: Role) {
  showAdd(true)
  discover.value = true
  section.value = 'library'
  await nextTick()
  hub.value?.focus(role)
}
function reveal(id: string, folder?: string) {
  if (tuningLocked.value || !settings.value?.modelKey(id, folder)) return
  section.value = 'defaults'
  void settings.value?.reveal(id, folder)
}
const settings = ref<InstanceType<typeof ModelOptions>>()
// A link can arrive while the library is already open with a restrictive filter.
watch(revealedModel, (id) => {
  if (id) {
    showAdd(!props.view.groups.some((g) => g.rows.some((r) => r.id === id && onDisk(r))))
  }
})
const words = computed(() => messages[props.lang])
const selection = useModelRoles(
  () => props.lang,
  () => props.view.busy,
)
// Only scan on the library screen. Re-read role bindings and files after jobs or model selection changes.
watch(
  [
    section,
    () => props.view.busy,
    () => selection.data,
    () =>
      props.view.groups
        .flatMap((g) =>
          g.rows.filter((r) => r.installed || r.action === 'current').map((r) => r.id + ':' + r.action),
        )
        .join('|'),
  ],
  ([page, busy]) => {
    if (page === 'library' && !busy) void storage.refresh()
  },
  { immediate: true },
)
const extras = computed(() => {
  const seen = new Set(props.view.groups.flatMap((g) => g.rows.map((r) => r.id)))
  const folders = new Set(selection.data?.llm.options.map((r) => r.id))
  return (storage.report?.rows ?? [])
    .filter((r) =>
      r.plugin
        ? !seen.has(r.plugin)
        : (r.kind === 'local' || r.kind === 'chat') && !folders.has(r.paths[0]),
    )
    .filter((r) => matches(r.name, ...r.paths))
})
function runtimeChanged(uses?: 'chat' | 'plugins') {
  if (uses === 'plugins') void api.refreshPluginModels()
  void selection.refresh()
}
const options = useModelOptions(() => selection.data)
const limits = ref<InstanceType<typeof AssistantLimits>>()
const tuningLocked = computed(
  () => props.view.busy || selection.saving || options.saving.value || options.dirty.value,
)
// Plugin changes can affect role choices and per-operation defaults while Settings stays open.
watch(
  () => JSON.stringify(props.view.plugins.map((p) => [p.id, p.version, p.ready])),
  () => {
    if (!selection.saving && !props.view.busy) void selection.refresh()
  },
)
const sheet = () => document.getElementById('setupsheet')
function checkClose(event: Event) {
  if (options.saving.value || limits.value?.busy || selection.saving) {
    event.preventDefault()
    return
  }
  const pages = []
  if (limits.value?.changed) pages.push(ui('Assistant limits', '助手限额'))
  if (options.dirty.value) pages.push(ui('Model defaults', '模型默认值'))
  if (!pages.length) return
  if (
    !window.confirm(
      ui(`Discard unsaved changes to ${pages.join(' and ')}?`, `放弃对${pages.join('和')}的未保存更改？`),
    )
  ) {
    event.preventDefault()
    section.value = options.dirty.value ? 'defaults' : 'ai'
  }
}
onMounted(() => sheet()?.addEventListener('cancel', checkClose))
onUnmounted(() => sheet()?.removeEventListener('cancel', checkClose))
const normalize = (text: string) => text.toLowerCase().replace(/[\s._-]/g, '')
const term = computed(() => normalize(query.value))
function matches(...fields: string[]) {
  return fields.some((field) => normalize(field).includes(term.value))
}
const capabilityName = (task: string, operations?: string[]) =>
  words.value[GROUP_WORDS[capabilityOf(task, operations)]]
const badgeWords = (operations: string[], namedOnly: string[]) =>
  badges(operations, namedOnly).map((b) => words.value[b.key])
const local = computed(() => {
  // Catalog-managed folders already have a row with setup and removal controls.
  const catalogued = new Set(props.view.groups.flatMap((g) => g.rows.map((r) => r.folder)))
  const models = selection.data
  return (models?.llm.options ?? []).filter((model) => {
    if (adding.value || catalogued.has(model.id)) return false
    const assigned = roles.filter((role) => models?.[role]?.current === model.id)
    return matches(
      words.value.localLanguage,
      words.value.capLanguage,
      ...badgeWords(localOperations(model, models), []),
      model.label,
      model.id,
      ...(model.runtime ? [model.runtime, runtimeName(model.runtime)] : []),
      ...assigned.map((role) => selection.names[role]),
    )
  })
})
const visible = computed(() => {
  return props.view.groups
    .map((g) => ({
      ...g,
      rows: g.rows.filter(
        (r) =>
          (adding.value ? !onDisk(r) : onDisk(r)) &&
          matches(
            g.label,
            capabilityName(g.task, r.operations),
            r.name,
            r.id,
            r.about,
            ...r.stems,
            r.runtime,
            ...(storage.index.plugins.get(r.id)?.paths ?? []),
            ...badgeWords(r.operations, r.namedOnly),
            ...assigned(r),
          ),
      ),
    }))
    .filter((g) => g.rows.length)
})
// The roles a catalogued chat model's folder holds (Director, Reviewer, Assistant).
function assigned(row: Row) {
  const models = selection.data
  if (!row.folder || !models) return []
  return roles.filter((role) => models[role]?.current === row.folder).map((role) => selection.names[role])
}
// Each task's models, sizes of one model merged into one choice, alternatives folded unless they stand.
const picked = reactive<Record<string, string>>({})
const opened = reactive(new Set<string>())
type Unit = Series<Row>
const chosen = (unit: Unit) => preferred(unit.members, picked[unit.key], revealedModel.value)
const stands = (unit: Unit) => unit.members.some((m) => standing(m) || storage.index.plugins.has(m.id))
const filtering = computed(() => !!term.value || !adding.value)
const sections = computed(() => {
  const order: Capability[] = [...CAPABILITIES, 'other']
  return order
    .map((id) => {
      const tasks = visible.value
        .map((g) => ({ ...g, rows: g.rows.filter((r) => capabilityOf(g.task, r.operations) === id) }))
        .filter((g) => g.rows.length)
        .map((g) => {
          const units = !adding.value
            ? g.rows.map((r) => ({ key: r.id, name: r.name, members: [r] }))
            : series(g.rows)
          const { shown, folded } = fold(units, stands)
          // a filter, a deep link to a folded model or the user's own choice shows them all
          const forced =
            filtering.value || folded.some((u) => u.members.some((m) => m.id === revealedModel.value))
          const open = forced || opened.has(g.task)
          return {
            ...g,
            findable: adding.value && g.more,
            duplicates: namePrefixes(
              g.rows,
              (row) => row.id,
              (row) => row.name,
            ),
            units: open ? units : shown,
            total: units.length,
            more: forced ? 0 : folded.length,
            open,
          }
        })
      const models = id === 'language' ? local.value : []
      const count = tasks.reduce((n, g) => n + g.total, 0) + models.length
      const duplicates = namePrefixes(
        models,
        (m) => m.id,
        (m) => m.label,
      )
      return { id, label: words.value[GROUP_WORDS[id]], tasks, local: models, duplicates, count }
    })
    .filter((c) => c.count)
})
function toggle(task: string) {
  if (opened.has(task)) opened.delete(task)
  else opened.add(task)
}
function pick(unit: Unit, event: Event) {
  picked[unit.key] = (event.target as HTMLSelectElement).value
  if (revealedModel.value && unit.members.some((m) => m.id === revealedModel.value))
    revealedModel.value = ''
}
function sizeLabel(row: Row) {
  const state = row.failed
    ? words.value.capFailed
    : row.action === 'current'
      ? tr('In use')
      : row.installed
        ? tr('Installed')
        : ''
  return [sizeOf(row.name), state].filter(Boolean).join(' · ')
}
</script>
<template>
  <SettingsNavigation
    :ai-dirty="!!limits?.changed"
    :adding="adding"
    @home="showAdd(false)"
    :lang="lang"
    :dirty="options.dirty.value"
  />
  <Plugins
    v-if="section === 'plugins'"
    ref="plugins"
    :lang="lang"
    :view="view"
    @view-model="viewProvider"
  />
  <GeneralSettings v-if="section === 'general'" :lang="lang" />
  <div v-show="section === 'ai'">
    <AssistantModel
      :selection="selection"
      :options="options"
      :lang="lang"
      :busy="view.busy"
      @find="find"
      @tune="reveal"
    />
    <label v-if="selection.data?.translation" class="translation small">
      <input
        type="checkbox"
        :checked="selection.data.translation.local"
        :disabled="view.busy || selection.saving"
        @change="selection.translateLocally(($event.target as HTMLInputElement).checked)"
      />
      <span
        ><b>{{ words.localTranslation }}</b
        ><span class="hint">{{ words.localTranslationAbout }}</span></span
      >
    </label>
    <AssistantMode :lang="lang" />
    <AssistantLimits ref="limits" :lang="lang" />
    <AssistantHooks :lang="lang" />
  </div>
  <!-- Keep polling an install if the user switches to Speech or Model library. -->
  <KeepAlive>
    <Runtimes v-if="section === 'runtimes'" :lang="lang" @changed="runtimeChanged" />
  </KeepAlive>
  <div v-show="section === 'defaults'">
    <ModelOptions ref="settings" :lang="lang" :busy="view.busy || selection.saving" :options="options" />
  </div>
  <div v-show="section === 'library'">
    <div ref="library" class="library" :class="{ downloaded: !adding }">
      <div class="overview">
        <template v-if="!adding">
          <span class="small" v-if="storage.report"
            >{{ storage.index.plugins.size + storage.index.folders.size }}
            {{ ui('downloaded', '已下载') }} ·
            {{ fileSize(Math.max(0, storage.report.bytes - storage.index.bytes)) }}
            {{ ui('on disk', '已占用') }}</span
          >
          <span v-else />
          <button class="btn primary" @click="showAdd(true)">
            <Plus :size="15" />{{ ui('Add model', '添加模型') }}
          </button>
        </template>
        <template v-else>
          <button class="linkbtn" @click="showAdd(false)">
            <ChevronLeft :size="15" />{{ ui('My models', '我的模型') }}
          </button>
          <button class="linkbtn" :aria-expanded="importing" @click="togglePanel('importing')">
            <HardDrive :size="15" />{{
              servers.length
                ? ui('Use local files or server', '使用本地文件或服务')
                : ui('Use local files', '使用本地文件')
            }}
          </button>
          <button
            class="linkbtn"
            :aria-expanded="discover || hub?.running"
            @click="togglePanel('discover')"
          >
            <CloudDownload :size="15" />{{ words.findChat }}
          </button>
          <button class="linkbtn" @click="api.chooseNarrator()">
            <AudioLines :size="15" />{{ ui('Choose a narrator', '选择旁白模型') }}
          </button>
        </template>
      </div>
      <div class="model-search">
        <input
          type="search"
          v-model="query"
          class="field"
          :placeholder="adding ? words.filterModels : ui('Search downloaded models', '搜索已下载的模型')"
          :aria-label="words.filterModels"
        />
        <button
          class="ib sm"
          :title="words.refreshLocal"
          :aria-label="words.refreshLocal"
          :disabled="storage.locked"
          @click="refresh"
        >
          <RefreshCw :size="15" aria-hidden="true" />
        </button>
      </div>
      <p v-if="storage.notice" ref="notice" tabindex="-1" role="status" class="small">
        {{ storage.notice }}
      </p>
      <p v-if="storage.error" role="alert" class="small warn">{{ storage.error }}</p>
      <LocalImport
        v-if="adding && importing"
        :key="importSession"
        :request="localImportRequest"
        :lang="lang"
        :busy="view.busy || storage.locked || !!hub?.disabled"
        :selection="selection"
        :servers="servers"
        @connected="serverConnected"
        @show="showModel"
      />
      <div v-show="(adding && discover) || hub?.running" class="discover-panel">
        <ChatHub
          ref="hub"
          :lang="lang"
          :busy="view.busy || selection.saving || storage.pending"
          :names="selection.names"
          :audio-tasks="view.audioTasks"
          :models="selection.data"
          @installed="downloaded"
          @use="selection.apply"
        />
        <details v-if="storage.report?.previous.length" class="previous">
          <summary>{{ ui('Download again', '重新下载') }}</summary>
          <button
            v-for="repo in storage.report.previous"
            :key="repo"
            class="linkbtn"
            :disabled="storage.locked"
            @click="reinstall(repo)"
          >
            {{ repo }}
          </button>
        </details>
      </div>
      <p v-if="selection.error" class="small warn" role="alert">{{ selection.error }}</p>
      <div v-if="view.err" class="small warn" role="alert">
        {{ tr('Could not read the plugins: {err}', { err: view.err }) }}
      </div>
      <p
        v-if="!sections.length && (adding || !extras.length) && !view.err && !selection.error"
        class="small"
      >
        {{
          !adding && !query
            ? ui(
                'No models downloaded. Choose Add model to get started.',
                '尚未下载模型，点击添加模型即可开始。',
              )
            : messages[lang].noModels
        }}
      </p>
      <section
        v-for="cap in sections"
        :key="cap.id"
        class="capgroup"
        :data-capability="cap.id"
        :aria-labelledby="'cap-' + cap.id"
      >
        <h4 :id="'cap-' + cap.id" class="cap-title">
          {{ words.capGroup.replace('{group}', cap.label).replace('{n}', String(cap.count)) }}
        </h4>
        <section v-if="cap.local.length" class="setgroup" :aria-label="words.localLanguage">
          <div class="group">
            <LocalModelRow
              v-for="model in cap.local"
              :key="model.id"
              :model="model"
              :show-id="cap.duplicates.has(model.id)"
              :lang="lang"
              :selection="selection"
              :busy="view.busy || storage.pending"
              :storage="storage"
              :setting-up="hub?.disabled"
              @setup="setupRuntime"
              @roles="showRoles"
            >
              <button
                v-if="settings?.modelKey(model.id)"
                type="button"
                :disabled="tuningLocked"
                :title="
                  options.dirty.value
                    ? ui('Save or discard your model defaults first.', '请先保存或放弃模型默认值的更改。')
                    : undefined
                "
                class="linkbtn tune"
                @click="reveal(model.id)"
              >
                {{ words.modelSettings }}
              </button>
            </LocalModelRow>
          </div>
        </section>
        <div v-for="g in cap.tasks" :key="g.task" class="setgroup" :data-task="g.task">
          <div v-if="adding" class="lbl-top">
            {{ g.label }} <span v-if="g.info" :class="{ warn: g.problem }">{{ g.info }}</span>
            <button v-if="g.more" class="linkbtn" :aria-expanded="g.open" @click="toggle(g.task)">
              {{
                g.open
                  ? words.capFewer
                  : g.more === 1
                    ? words.capOneMore
                    : words.capMore.replace('{n}', String(g.more))
              }}
            </button>
            <button v-if="g.findable" class="linkbtn" @click="api.find(g.task)">
              <Icon name="down" />{{ tr('Find More…') }}
            </button>
          </div>
          <div class="group">
            <ModelRow
              v-for="u in g.units"
              :key="u.key"
              :row="chosen(u)"
              :show-id="g.duplicates.has(chosen(u).id)"
              :missing-runtime="missingRuntime(chosen(u))"
              :connected="connected === chosen(u).id"
              @setup-runtime="setupRuntime"
              @roles="showRoles"
              @manage-plugin="managePlugin"
              @connected="serverConnected"
              @disconnected="serverDisconnected"
              :storage="storage"
              :busy="view.busy || storage.pending"
            >
              <template #badges>
                <CapabilityBadges
                  :lang="lang"
                  :name="u.name"
                  :operations="chosen(u).operations"
                  :named-only="chosen(u).namedOnly"
                  :runtime="chosen(u).runtime"
                  :assigned="assigned(chosen(u))"
                />
                <span v-if="chosen(u).stems.length" class="hint">{{ chosen(u).stems.join(' · ') }}</span>
              </template>
              <label v-if="u.members.length > 1" class="size small">
                {{ words.modelSize }}
                <select
                  class="field"
                  :value="chosen(u).id"
                  :aria-label="words.modelSizeFor.replace('{name}', u.name)"
                  :disabled="u.members.some((m) => m.running)"
                  @change="pick(u, $event)"
                >
                  <option v-for="m in u.members" :key="m.id" :value="m.id">{{ sizeLabel(m) }}</option>
                </select>
              </label>
              <button
                v-if="settings?.modelKey(chosen(u).id, chosen(u).folder)"
                type="button"
                :disabled="tuningLocked"
                :title="
                  options.dirty.value
                    ? ui('Save or discard your model defaults first.', '请先保存或放弃模型默认值的更改。')
                    : undefined
                "
                class="linkbtn tune"
                @click="reveal(chosen(u).id, chosen(u).folder)"
              >
                {{ words.modelSettings }}
              </button>
            </ModelRow>
          </div>
        </div>
      </section>
      <template v-if="!adding">
        <div v-if="extras.length" class="group">
          <div v-for="row in extras" :key="row.id" class="gr setrow">
            <b class="glabel">{{ row.name }}</b>
            <ModelFiles :file="row" :lang="lang" :storage="storage" />
          </div>
        </div>
        <div v-if="storage.index.leftover.length" class="model-storage small">
          <HardDrive :size="14" /> {{ fileSize(storage.index.bytes) }}
          {{ ui('in cached or unfinished downloads', '缓存或未完成下载') }}
          <button class="linkbtn discover" :aria-expanded="cleanup" @click="cleanup = !cleanup">
            {{ ui('Review files', '检查文件') }}<ChevronDown :size="13" />
          </button>
        </div>
        <section v-if="cleanup && storage.report" class="cleanup">
          <div class="group">
            <div v-for="row in storage.index.leftover" :key="row.id" class="gr setrow">
              <div class="glabel">
                <b>{{ storage.label(row) }}</b>
                <span class="hint">{{
                  row.blocked
                    ? ui('Referenced by a plugin', '插件仍在引用')
                    : row.kind === 'cache'
                      ? ui(
                          'Outside the catalog. Other tools may use these files.',
                          '未列入模型库，其他工具可能使用这些文件。',
                        )
                      : row.kind === 'partial'
                        ? ui('Incomplete download', '未完成的下载')
                        : ui('Left behind after removal', '卸载后遗留的文件')
                }}</span>
                <details class="small">
                  <summary>{{ ui('Files', '文件') }} · {{ fileSize(row.bytes) }}</summary>
                  <div v-for="path in row.paths" :key="path" dir="ltr">{{ path }}</div>
                </details>
              </div>
              <button
                v-if="!row.blocked"
                class="btn"
                :disabled="storage.locked"
                @click="storage.remove(row)"
              >
                {{ storage.action(row) }}
              </button>
            </div>
            <p v-if="!storage.index.leftover.length" class="small">
              {{ ui('No unused files', '没有未使用的文件') }}
            </p>
          </div>
        </section>
      </template>
    </div>
  </div>
</template>
<style scoped>
.tune {
  font-size: 12px;
  margin-top: 4px;
}
.model-search {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  position: sticky;
  top: 0;
  z-index: 2;
  background: var(--sheet);
  padding: 4px 0 8px;
}
.model-search .field {
  flex: 1;
  min-width: 150px;
}
.overview {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 10px;
}
.overview button {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.downloaded :deep(button.expand) {
  max-width: 100%;
  white-space: normal;
  overflow-wrap: anywhere;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--label);
  font: inherit;
  font-weight: 600;
  background: none;
  border: 0;
  padding: 0;
  text-align: left;
  cursor: pointer;
}
.downloaded :deep(button.expand[aria-expanded='true'] svg) {
  transform: rotate(90deg);
}
.downloaded .setgroup + .setgroup {
  margin-top: 5px;
}
.downloaded :deep(.setrow) {
  padding-block: 14px;
  align-items: center;
}
.downloaded :deep(.setrow .btn.uninstall) {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.model-storage,
.model-storage .linkbtn {
  display: flex;
  align-items: center;
  gap: 6px;
}
.model-storage {
  gap: 14px;
  flex-wrap: wrap;
  margin: 20px 0 12px;
}
.model-storage .linkbtn {
  font-size: 12px;
}
.discover {
  margin-left: auto;
}
.linkbtn[aria-expanded='true'] {
  text-decoration: underline;
}
.cleanup,
.discover-panel {
  margin-bottom: 16px;
  overflow-wrap: anywhere;
}
.cleanup .glabel {
  min-width: 0;
}
.cleanup details {
  margin-top: 4px;
  user-select: text;
}
summary {
  cursor: pointer;
}
.previous {
  margin: 10px 0;
  font-size: 12px;
}
.previous .linkbtn {
  display: block;
  margin-top: 8px;
}
.environment {
  margin-top: 18px;
}
@media (max-width: 580px) {
  .model-search .field {
    order: -2;
    min-width: 70%;
  }
  .model-search .ib {
    order: -1;
  }
  .discover {
    margin-left: 0;
  }
}
.setgroup {
  scroll-margin-top: 64px;
}
.lbl-top .linkbtn {
  margin-left: 8px;
}
.capgroup + .capgroup {
  margin-top: 22px;
}
.cap-title {
  font-size: 13px;
  margin: 8px 2px 6px;
  scroll-margin-top: 64px;
}
.size {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 4px;
}
.size .field {
  width: auto;
}
.translation {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin: 0 2px 12px;
}
.translation .hint {
  display: block;
}
</style>
