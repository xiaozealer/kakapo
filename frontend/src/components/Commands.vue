<script setup lang="ts">
import { computed, ref, shallowRef, nextTick, onMounted, onBeforeUnmount, watch } from 'vue'
import { Search, CornerDownLeft, Command, SlidersHorizontal, Inbox } from '@lucide/vue'
import { useI18n } from 'vue-i18n'
import { isMac, shortcut } from '../platform'
import { useStudio } from '../stores/studio'
import { editor } from '../api/editor'
import { hostCommands } from '../actions/host'
import { nativeMenu } from '../actions/native'
import ActionForm from '../actions/ActionForm.vue'
import { registry, type Catalogue, type Action, type Proposal, type Pending } from '../actions/registry'
import { dirty, type Scope } from '../features/assistant/scope'
import { search, type Searchable } from './paletteSearch'

const props = defineProps<{ current: () => Scope; busy: boolean }>()
const emit = defineEmits<{ preview: [request: Proposal] }>()
const studio = useStudio(),
  { t } = useI18n()
const ui = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
const modal = ref<HTMLDialogElement>(),
  query = ref(''),
  index = ref(0)
const target = shallowRef<Scope>()
const actionsOnly = ref(false)
const notice = ref('')
const catalogue = shallowRef<Catalogue>()
const chosen = shallowRef<Action | Pending>()
const local = shallowRef(new Map<string, { title: string; guard?: string }>())
let request: AbortController | undefined
const label = computed(() => {
  const s = target.value
  if (!s) return ''
  const { context: c } = s
  if (c.enhance === 'book') return ui('Entire book', '整本书')
  if (c.startLine) return [s.parent, ui('Lines ', '行 ') + c.startLine + '–' + c.endLine].join(' · ')
  const span =
    c.rangeStart != null && c.rangeEnd != null
      ? c.rangeStart.toFixed(2) + '–' + c.rangeEnd.toFixed(2) + ' s'
      : ''
  return [s.parent, (c.clip || c.line) && s.item, span].filter(Boolean).join(' · ') || c.voice || 'Studio'
})
interface Item extends Searchable {
  run: () => void
  type?: 'action' | 'pending'
}
const results = computed(() => {
  const items: Item[] = []
  const closeWith = (title: string, run: () => void, detail?: string) =>
    items.push({
      title,
      run: () => {
        modal.value?.close()
        run()
      },
      detail,
    })
  for (const item of catalogue.value?.pending || []) {
    items.push({
      title: item.title,
      detail: ui('External proposal', '外部提议'),
      type: 'pending',
      run: () => choose(item),
    })
  }
  const formal = () => {
    // Keep operations for the current selection ahead of workspace-wide settings.
    // Retain provider order within each scope, including third-party registrations.
    const rank = (a: Action) =>
      a.scope === 'studio' ? 2 : a.scope === 'book' || a.scope === 'project' ? 1 : 0
    const bound = [...(catalogue.value?.actions || [])].sort((a, b) => rank(a) - rank(b))
    for (const action of bound) {
      items.push({
        title: action.label,
        detail: action.group,
        names: [action.id, action.id.replaceAll('_', ' ')],
        keywords: [
          action.description,
          ...Object.values(action.parameters.properties).map((f) => f.title),
        ].join(' '),
        type: 'action',
        run: () => choose(action),
      })
    }
  }
  if (actionsOnly.value) formal()
  for (const [name, { title, guard }] of local.value) {
    // A local command answers to its spoken name only; an identifier names the registered action of that name.
    items.push({ title, names: [name.replaceAll('_', ' ')], run: () => invoke(name, title, guard) })
  }
  if (!actionsOnly.value) {
    for (const item of studio.library.items) {
      if (item.kind === 'project') closeWith(item.title, () => editor.project(item.key))
      else if (item.kind === 'book') {
        closeWith(item.title, () => editor.manage(item.key), t('chapters'))
        for (const c of item.chapters) closeWith(c.title, () => editor.read(item.key, c.n), item.title)
      } else for (const c of item.chapters) closeWith(c.title, () => editor.own(c.n), t('own'))
    }
    for (const v of studio.cast) closeWith(v.title, () => editor.refs(v.name), t('voices'))
    formal()
  }
  return search(items, query.value)
})
watch(query, () => {
  index.value = 0
  modal.value?.querySelector('[role=listbox]')?.scrollTo(0, 0)
})
function focus() {
  nextTick(() =>
    modal.value?.querySelector<HTMLInputElement>('[role=combobox],input,select,textarea')?.focus(),
  )
}
function toggleMode() {
  actionsOnly.value = !actionsOnly.value
  index.value = 0
  focus()
}
function choose(item?: Action | Pending) {
  chosen.value = item
  focus()
}
function stale() {
  if (target.value?.stamp === props.current().stamp && !dirty()) return false
  notice.value = ui('Selection changed. Reopen Actions to refresh.', '选区已改变，请重新打开操作列表。')
  return true
}
function close() {
  if (modal.value?.open) return
  request?.abort()
  request = undefined
  catalogue.value = undefined
  target.value = undefined
  chosen.value = undefined
  local.value.clear()
}
async function open(actions = false) {
  if (document.querySelector('dialog[open]')) return
  request?.abort()
  catalogue.value = undefined
  chosen.value = undefined
  const snapshot = props.current()
  target.value = snapshot
  actionsOnly.value = actions
  query.value = ''
  index.value = 0
  notice.value = ''
  const context = { ...snapshot.context, dirty: dirty() }
  local.value = new Map(
    Array.from(hostCommands(context, studio, t), ([name, { title, guard }]) => [name, { title, guard }]),
  )
  modal.value?.showModal()
  focus()
  if (context.dirty) {
    notice.value = ui('Save your current edit to see actions.', '保存当前编辑后即可查看操作。')
    return
  }
  const control = (request = new AbortController())
  try {
    const data = await registry.list(context, control.signal)
    if (!control.signal.aborted && !stale()) catalogue.value = data
  } catch {
    if (!control.signal.aborted)
      notice.value = ui('Could not load actions for this selection.', '无法加载当前选区的操作。')
  }
}
function invoke(name: string, title: string, guard?: string) {
  if (stale() || !target.value) return
  const { context } = target.value
  modal.value?.close()
  const live = hostCommands(context, studio, t).get(name)
  if (live?.title === title && live.guard === guard) live.run()
}
function preview(title: string, proposal: Proposal['request']) {
  if (props.busy || stale() || !target.value) return
  const { stamp, context } = target.value
  modal.value?.close()
  emit('preview', { stamp, context, title, request: proposal })
}
async function decline(id: string) {
  if (!target.value || !catalogue.value) return
  const menu = catalogue.value
  try {
    await registry.dismiss(id, target.value.context)
    if (menu !== catalogue.value) return
    catalogue.value = { ...menu, pending: menu.pending.filter((p) => p.id !== id) }
    index.value = 0
    choose()
  } catch {
    if (menu === catalogue.value)
      notice.value = ui('Proposal expired. Reopen Actions.', '提议已过期，请重新打开操作列表。')
  }
}
function move(n: number) {
  const count = results.value.length
  if (!count) return
  index.value = (index.value + n + count) % count
  nextTick(() => modal.value?.querySelector('[aria-selected=true]')?.scrollIntoView({ block: 'nearest' }))
}
function key(e: KeyboardEvent) {
  if (
    (e.metaKey || e.ctrlKey) &&
    e.key.toLowerCase() === 'k' &&
    !e.isComposing &&
    !document.querySelector('dialog[open]')
  ) {
    e.preventDefault()
    if (!e.repeat) void open()
  }
}
function native(e: Event) {
  nativeMenu(
    e,
    props.busy,
    () => void open(true),
    (ctx) => hostCommands(ctx, studio, t),
  )
}
onMounted(() => {
  window.addEventListener('keydown', key, true)
  window.addEventListener('studio:actions', native)
})
onBeforeUnmount(() => {
  request?.abort()
  window.removeEventListener('keydown', key, true)
  window.removeEventListener('studio:actions', native)
})
defineExpose({ open })
</script>
<template>
  <button class="launch" :class="{ named: !isMac }" aria-keyshortcuts="Meta+K Control+K" @click="open()">
    <Search :size="15" /><span>{{ t('search') }}</span><kbd v-if="isMac"><Command :size="11" />K</kbd><kbd v-else>{{ shortcut('K') }}</kbd>
  </button>
  <Teleport to="body">
    <dialog
      ref="modal"
      class="palette"
      :aria-label="t('search')"
      @close="close"
      @click.self="modal?.close()"
    >
      <p v-if="notice" role="status">{{ notice }}</p>
      <ActionForm
        v-if="chosen && catalogue"
        :item="chosen"
        :scope="label"
        :catalogue="catalogue"
        :blocked="busy || !!notice"
        @back="choose()"
        @preview="preview"
        @decline="decline"
      />
      <template v-else>
        <div class="search">
          <Search :size="18" /><input
            role="combobox"
            aria-autocomplete="list"
            aria-controls="commands"
            aria-expanded="true"
            :aria-activedescendant="results.length ? 'command-' + index : undefined"
            autofocus
            v-model="query"
            :aria-label="actionsOnly ? ui('Search actions', '搜索操作') : t('jump')"
            :placeholder="actionsOnly ? ui('Search actions…', '搜索操作…') : t('jump')"
            @keydown.down.prevent="move(1)"
            @keydown.up.prevent="move(-1)"
            @keydown.enter.prevent="!$event.isComposing && results[index]?.run()"
          />
          <button
            class="ib"
            type="button"
            :aria-pressed="actionsOnly"
            :aria-label="ui('Actions only', '只显示操作')"
            @click="toggleMode"
          >
            <SlidersHorizontal :size="16" />
          </button>
        </div>
        <div v-if="actionsOnly" class="scope">
          <span>{{ label }}</span><small>{{ results.length }} {{ ui('actions', '项操作') }}</small>
        </div>
        <div role="listbox" id="commands">
          <div
            role="option"
            v-for="(item, i) in results"
            :key="i"
            :id="'command-' + i"
            :aria-selected="i === index"
            @mousemove="index = i"
            @click="item.run()"
          >
            <Inbox v-if="item.type === 'pending'" :size="15" />
            <SlidersHorizontal v-if="item.type === 'action'" :size="14" />
            <span>{{ item.title }}</span><small>{{ item.detail }}</small>
            <CornerDownLeft v-if="i === index" :size="14" />
          </div>
          <p v-if="!results.length">
            {{ !notice && !catalogue ? ui('Loading actions…', '加载操作…') : t('noResults') }}
          </p>
        </div>
      </template>
    </dialog>
  </Teleport>
</template>
<style scoped>
.launch,
.search,
kbd,
[role='option'] {
  display: flex;
  align-items: center;
  gap: 8px;
}
.launch {
  width: 100%;
  border: 1px solid var(--sep);
  background: var(--bar);
  border-radius: 9px;
  padding: 7px 8px;
  color: var(--label2);
  font-size: 12px;
}
.launch svg,
.launch kbd {
  flex: none;
}
.launch span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.launch.named {
  gap: 5px;
  padding-inline: 6px;
}
.launch:hover {
  border-color: var(--sel-edge);
}
kbd {
  font: 11px var(--font);
  gap: 2px;
  margin-left: auto;
}
.palette {
  width: min(540px, 92vw);
  padding: 0;
  top: 14vh;
  bottom: auto;
  margin: 0 auto;
  border-radius: 17px;
  border: 1px solid var(--sep);
  color: var(--label);
  background: var(--sheet);
  box-shadow: var(--sheet-shadow);
}
.scope {
  display: flex;
  gap: 10px;
  align-items: center;
  padding: 10px 16px 4px;
  font-size: 12px;
  color: var(--label2);
}
.scope span {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.scope small {
  flex-shrink: 0;
}
[role='option'] svg {
  flex-shrink: 0;
  color: var(--accent-text);
}
.search input {
  min-width: 0;
}
.palette::backdrop {
  background: var(--scrim);
}
.search {
  padding: 15px;
  border-bottom: 1px solid var(--sep);
}
.search input {
  flex: 1;
  background: none;
  border: none;
  box-shadow: none;
  font-size: 16px;
}
[role='listbox'] {
  padding: 7px;
  overflow: auto;
  max-height: min(46vh, 365px);
}
[role='option'] {
  padding: 10px;
  border-radius: 8px;
  cursor: default;
}
[role='option'] span,
small {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
small {
  margin-left: auto;
  color: var(--label2);
}
[aria-selected='true'] {
  background: var(--sel);
  color: var(--accent-text);
}
p {
  color: var(--label2);
  text-align: center;
}
</style>
