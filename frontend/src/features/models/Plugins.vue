<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { focusRow } from './reveal'
import { marketplaceSearch } from './preferences'
import { AudioLines, BookOpen, Boxes, CloudDownload, Plus, RefreshCw, Search } from '@lucide/vue'
import { commands, type catalog, type RegistryEntry, type ModelRow } from './catalog'
import { tr } from '../../api/shared'

const props = defineProps<{ lang: 'en' | 'zh'; view: ReturnType<typeof catalog> }>()
const ui = (en: string, zh: string) => (props.lang === 'zh' ? zh : en)
const emit = defineEmits<{ viewModel: [row: ModelRow] }>()
const root = ref<HTMLElement>()
async function focusPlugin(id: string) {
  query.value = ''
  community.value = false
  await nextTick()
  focusRow(root.value?.querySelector<HTMLElement>(`[data-installed="${CSS.escape(id)}"]`))
}
defineExpose({ focusPlugin })
const community = ref(false)
const query = ref('')
const loaded = ref(false)
const loading = ref(false)
const refreshing = ref(false)
const problem = ref('')
const entries = ref<RegistryEntry[]>([])

async function refresh() {
  if (community.value) return browse()
  if (refreshing.value) return
  refreshing.value = true
  try {
    await commands.refreshInstalled()
  } finally {
    refreshing.value = false
  }
}
async function browse() {
  if (loading.value) return
  loading.value = true
  problem.value = ''
  try {
    entries.value = (await commands.marketplace()).plugins
    loaded.value = true
  } catch (e) {
    problem.value = e instanceof Error ? e.message : String(e)
  } finally {
    loading.value = false
  }
}

function switchSource(online: boolean) {
  community.value = online
  if (online && !loaded.value) void browse()
}

watch(
  marketplaceSearch,
  (search) => {
    if (search === undefined) return
    marketplaceSearch.value = undefined
    query.value = search
    switchSource(true)
  },
  { immediate: true },
)

const local = computed(() => new Map(props.view.plugins.map((p) => [p.id, p])))
const listed = computed(() => new Map(entries.value.map((p) => [p.id, p])))
function matches(...values: (string | undefined)[]) {
  const text = values.join(' ').toLowerCase()
  return query.value
    .trim()
    .toLowerCase()
    .split(/\s+/)
    .every((part) => text.includes(part))
}
function newer(entry: RegistryEntry) {
  const plugin = local.value.get(entry.id)
  if (!plugin?.added || !plugin.version || !/^\d+\.\d+\.\d+$/.test(plugin.version)) return false
  const current = plugin.version.split('.').map(Number)
  const next = entry.version.split('.').map(Number)
  const index = next.findIndex((v, i) => current[i] !== v)
  return index >= 0 && next[index] > current[index]
}
function update(id: string) {
  const entry = listed.value.get(id)
  return entry && newer(entry) ? entry : undefined
}
function review(entry: RegistryEntry) {
  commands.reviewPlugin(entry.id, entry.sha256)
}
const workflows = () => ui('Book workflow', '有声书工作流')
const marketplace = computed(() =>
  entries.value.filter((p) =>
    matches(
      p.id,
      p.name,
      p.description,
      p.repository,
      p.code_licence,
      ...p.operations,
      ...p.backends,
      p.kind === 'workflow' ? workflows() : '',
    ),
  ),
)
const groups = computed(() => {
  const rows = props.view.plugins.filter((p) =>
    matches(
      p.id,
      p.name,
      p.about,
      p.adds,
      p.task,
      p.source,
      p.workflow ? workflows() : p.provider ? ui('Model provider', '模型提供程序') : '',
      ...p.operations,
    ),
  )
  return [
    { title: ui('Added by you', '你添加的插件'), rows: rows.filter((p) => p.source !== 'bundled') },
    {
      title: ui('Bundled with Kakapo', '随 Kakapo 提供'),
      rows: rows.filter((p) => p.source === 'bundled'),
    },
  ].filter((g) => g.rows.length)
})
</script>

<template>
  <section ref="root" class="plugins">
    <div class="toolbar">
      <div class="sources" role="group" :aria-label="ui('Plugin source', '插件来源')">
        <button :aria-pressed="!community" @click="switchSource(false)">
          {{ ui('Installed', '已安装') }}
        </button>
        <button :aria-pressed="community" @click="switchSource(true)">
          {{ ui('Marketplace', '插件市场') }}
        </button>
      </div>
      <button class="btn primary" :disabled="!view.available || view.busy" @click="commands.addPlugin()">
        <Plus :size="14" />{{ ui('Add plugin…', '添加插件…') }}
      </button>
    </div>
    <p class="hint">
      {{
        community
          ? ui(
              'Browse the community registry. Review the publisher and source before installing.',
              '浏览社区注册表。安装前请核实发布者和来源。',
            )
          : ui(
              'Add plugins by link, ZIP or folder. Manage downloads and storage in My models.',
              '可通过链接、压缩包或文件夹添加插件。请在“我的模型”中管理下载和存储空间。',
            )
      }}
    </p>
    <div class="toolbar">
      <label class="search">
        <Search :size="15" />
        <input
          class="field"
          type="search"
          v-model="query"
          :aria-label="ui('Search plugins', '搜索插件')"
          :placeholder="ui('Search plugins by name or capability', '按名称或功能搜索插件')"
        />
      </label>
      <button class="btn" :disabled="community ? loading : refreshing" @click="refresh">
        <RefreshCw :size="14" />{{ ui('Refresh', '刷新') }}
      </button>
    </div>
    <template v-if="community">
      <p role="status" v-if="loading">{{ ui('Reading the registry…', '正在读取注册表…') }}</p>
      <p role="alert" class="problem" v-else-if="problem">{{ problem }}</p>
      <p v-else-if="!marketplace.length" role="status">
        {{ ui('No matching plugins.', '没有匹配的插件。') }}
      </p>
      <template v-else>
        <h3>{{ ui('Community plugins', '社区插件') }} · {{ marketplace.length }}</h3>
        <div class="group">
          <article v-for="plugin in marketplace" :key="plugin.id" :data-listing="plugin.id">
            <component :is="plugin.kind === 'workflow' ? BookOpen : Boxes" class="icon" :size="18" />
            <div class="summary">
              <b>{{ plugin.name }}</b> <small>{{ plugin.version }}</small>
              <div>{{ plugin.description }}</div>
              <small>{{
                [
                  plugin.id,
                  plugin.kind === 'workflow' ? workflows() : plugin.operations.join(', '),
                  ...plugin.backends,
                  plugin.code_licence,
                ]
                  .filter(Boolean)
                  .join(' · ')
              }}</small>
              <small>
                <a :href="plugin.repository" target="_blank" rel="noopener noreferrer">{{
                  plugin.repository
                }}</a>
              </small>
            </div>
            <div class="controls">
              <button
                v-if="!local.has(plugin.id) || newer(plugin)"
                class="btn"
                :disabled="view.busy || !view.available || local.get(plugin.id)?.running"
                @click="review(plugin)"
              >
                <CloudDownload :size="14" />{{
                  newer(plugin) ? ui('Update…', '更新…') : ui('Install…', '安装…')
                }}
              </button>
              <small v-else>{{ ui('Installed', '已安装') }} {{ local.get(plugin.id)?.version }}</small>
            </div>
          </article>
        </div>
      </template>
    </template>
    <template v-else>
      <p v-if="view.err" class="problem" role="alert">{{ view.err }}</p>
      <p v-else-if="!view.available" role="status">{{ ui('Plugins are unavailable.', '插件不可用。') }}</p>
      <div v-for="issue in view.problems" :key="issue.id" class="problem" role="alert">
        <b>{{ issue.id }} · {{ tr('Could not be loaded') }}</b>
        <div>{{ issue.problem.split(issue.folder + '/').join('') }}</div>
      </div>
      <p v-if="view.available && !groups.length" role="status">
        {{ ui('No matching plugins.', '没有匹配的插件。') }}
      </p>
      <template v-for="group in groups" :key="group.title">
        <h3>{{ group.title }} · {{ group.rows.length }}</h3>
        <div class="group">
          <article v-for="plugin in group.rows" :key="plugin.id" :data-installed="plugin.id">
            <component :is="plugin.workflow ? BookOpen : AudioLines" class="icon" :size="18" />
            <div class="summary">
              <b>{{ plugin.name }}</b> <small>{{ plugin.version }}</small>
              <div>{{ plugin.about }}</div>
              <small>{{
                [
                  plugin.id,
                  plugin.workflow
                    ? workflows()
                    : plugin.provider
                      ? ui('Model provider', '模型提供程序')
                      : plugin.operations.join(', '),
                ]
                  .filter(Boolean)
                  .join(' · ')
              }}</small>
              <small v-if="plugin.workflow">{{
                ui('Open a book chapter to run this workflow.', '打开书籍章节即可使用此工作流。')
              }}</small>
              <small v-if="plugin.adds">{{ plugin.adds }}</small>
              <small v-if="plugin.note && !plugin.workflow" :class="{ problem: plugin.failed }">{{
                plugin.note
              }}</small>
              <small v-if="plugin.ready || plugin.workflow" class="ready">{{ ui('Ready', '可用') }}</small>
              <small v-else-if="plugin.inLibrary && plugin.action === 'setup'">{{
                ui('Model setup required', '模型尚未设置')
              }}</small>
            </div>
            <div class="controls">
              <button v-if="plugin.inLibrary" class="btn" @click="emit('viewModel', plugin)">
                {{ ui('View model', '查看模型') }}
              </button>
              <button v-else-if="plugin.running" class="btn" @click="commands.stop(plugin.id)">
                {{ ui('Stop', '停止') }}
              </button>
              <button
                v-else-if="!plugin.workflow && !plugin.provider && plugin.action === 'setup'"
                class="btn"
                :disabled="view.busy"
                @click="commands.setup(plugin.id)"
              >
                {{ ui('Set up', '设置') }}
              </button>
              <button
                v-if="update(plugin.id)"
                class="btn"
                :disabled="view.busy"
                @click="review(update(plugin.id)!)"
              >
                {{ ui('Update…', '更新…') }}
              </button>
              <button
                v-if="plugin.added && plugin.removable"
                class="linkbtn"
                :disabled="view.busy"
                @click="commands.remove(plugin.id)"
              >
                {{ ui('Remove…', '移除…') }}
              </button>
            </div>
          </article>
        </div>
      </template>
    </template>
  </section>
</template>

<style scoped>
.toolbar,
.sources,
.btn,
article,
.controls,
.search {
  display: flex;
  align-items: center;
  gap: 6px;
}
.toolbar {
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 10px;
}
.sources {
  background: var(--fill2);
  padding: 3px;
  border-radius: 8px;
  gap: 0;
}
.sources button {
  background: none;
  border: none;
  border-radius: 6px;
  padding: 4px 13px;
  font-weight: 500;
}
.sources button[aria-pressed='true'] {
  background: var(--control);
  box-shadow: var(--control-edge);
  color: var(--accent-text);
}
.search {
  position: relative;
  flex: 1;
  min-width: min(190px, 100%);
}
.search svg {
  position: absolute;
  left: 9px;
  color: var(--label2);
}
.search input {
  padding-left: 31px;
  height: 30px;
}
h3 {
  color: var(--label2);
  margin: 18px 0 7px;
  font-size: 12px;
  font-weight: 600;
}
.hint {
  margin: 9px 0 15px;
}
article {
  align-items: flex-start;
  padding: 14px;
  gap: 11px;
}
article:focus-visible {
  outline: 2px solid var(--accent-text);
  outline-offset: -2px;
}
article + article {
  border-top: 1px solid var(--sep);
}
.icon {
  color: var(--accent-text);
  flex: none;
  margin-top: 1px;
}
.summary {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
}
.summary div {
  margin: 4px 0;
  font-size: 12px;
}
small {
  font-size: 11.5px;
  color: var(--label2);
}
.summary > small:not(:first-of-type) {
  display: block;
  margin-top: 3px;
}
.controls {
  align-self: center;
  flex-direction: column;
  gap: 9px;
}
.ready {
  color: var(--green);
}
.problem {
  overflow-wrap: anywhere;
  margin-top: 12px;
  color: var(--red);
}
.summary a {
  color: var(--accent-text);
  text-decoration: none;
}
.summary a:hover {
  text-decoration: underline;
}
@media (max-width: 550px) {
  article {
    flex-wrap: wrap;
  }
  .controls {
    width: 100%;
    margin-left: 29px;
    flex-direction: row;
    flex-wrap: wrap;
  }
}
</style>
