<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { Archive, ArchiveRestore, ArrowLeft, Pencil, Pin, PinOff, Search, Trash2 } from '@lucide/vue'
import { AssistantError, request, type Context } from './protocol'
import { ChatNavigationError, type Chat, type Saved } from './sessions'
import SavedTranscript from './SavedTranscript.vue'

const props = defineProps<{
  visit: (chat: Chat, visible: () => boolean) => Promise<void>
  context: Context
  current?: string
  hasDraft: boolean
  ui: (en: string, zh: string) => string
}>()
const emit = defineEmits<{
  back: []
  resume: []
  forget: [id: string]
  rename: [id: string, title: string]
}>()
const query = ref('')
const view = ref<'here' | 'all' | 'archived'>('here')
const items = ref<Chat[]>([])
const groups = computed(() => {
  const sections = new Map<string, Chat[]>()
  for (const chat of items.value) {
    const key = view.value === 'here' ? '' : chat.group
    if (!sections.has(key)) sections.set(key, [])
    sections.get(key)!.push(chat)
  }
  return sections
})
const more = ref(false)
const problem = ref(false)
const loading = ref(false)
const reading = ref<Saved>()
const selected = ref<Chat>()
const reason = ref('')
const opening = ref(false)
const editing = ref('')
const removing = ref('')
const title = ref('')
const retention = ref('')
const choice = ref('')
const field = ref<HTMLInputElement>()
let generation = 0
let disposed = false
onUnmounted(() => {
  disposed = true
})

function cancel() {
  editing.value = removing.value = ''
}

async function load(append = false) {
  const token = ++generation
  loading.value = true
  problem.value = false
  try {
    const data = await request<{ items: Chat[]; more: boolean; days: string }>('/sessions', {
      query: query.value.trim(),
      context: view.value === 'here' ? props.context : undefined,
      archived: view.value === 'archived',
      offset: append ? items.value.length : 0,
    })
    if (token !== generation) return
    items.value = append ? items.value.concat(data.items) : data.items
    more.value = data.more
    retention.value = choice.value = data.days
  } catch {
    if (token === generation) problem.value = true
  } finally {
    if (token === generation) loading.value = false
  }
}
watch(view, () => {
  cancel()
  items.value = []
  void load()
})
watch(query, (_, __, cleanup) => {
  generation++
  cancel()
  const timer = window.setTimeout(() => load(), 150)
  cleanup(() => clearTimeout(timer))
})
void load()
nextTick(() => field.value?.focus())

async function openChat(item: Chat, unarchive = false) {
  if (opening.value) return
  opening.value = true
  selected.value = item
  problem.value = false
  reason.value = ''
  try {
    if (unarchive) {
      await request('/sessions/flag', { id: item.id, flag: 'archived', value: false })
      if (disposed) return
      view.value = 'all'
    }
    if (view.value !== 'archived') {
      try {
        await props.visit(item, () => !disposed)
        return
      } catch (error) {
        // Keep the text accessible if the original document has gone away.
        reason.value = error instanceof ChatNavigationError
            ? error.message
            : props.ui(
                'Could not reopen the original workspace. Check that it still exists.',
                '无法重新打开原工作区，请检查它是否仍然存在。',
              )
      }
    }
    if (disposed) return
    reading.value = await request<Saved>('/sessions/open', { id: item.id, context: props.context })
  } catch {
    problem.value = true
  } finally {
    opening.value = false
  }
}
async function update(
  action: string,
  body: { id?: string; title?: string; flag?: string; value?: boolean; days?: string },
) {
  loading.value = true
  try {
    await request('/sessions/' + action, body)
    if (disposed) return
    if (body.id && (action === 'delete' || (body.flag === 'archived' && body.value)))
      emit('forget', body.id)
    if (body.id && body.title) emit('rename', body.id, body.title)
    if (action === 'retention' && props.current && !['off', 'forever'].includes(choice.value)) {
      // Preserve live controls unless this very chat was pruned by the policy.
      try {
        await request('/sessions/open', { id: props.current, context: props.context })
      } catch (error) {
        if (error instanceof AssistantError && error.status === 404) emit('forget', props.current)
        else throw error
      }
    }
    cancel()
    await load()
  } catch {
    loading.value = false
    problem.value = true
  }
}
function remove(id: string) {
  cancel()
  removing.value = id
}
function rename(chat: Chat) {
  cancel()
  editing.value = chat.id
  title.value = chat.title
  nextTick(() => document.querySelector<HTMLInputElement>('#history-title')?.select())
}
</script>

<template>
  <section class="history" @keydown.esc.stop="reading ? (reading = undefined) : emit('back')">
    <button class="link back" @click="reading ? (reading = undefined) : emit('back')">
      <ArrowLeft :size="15" />{{
        reading ? ui('Chat history', '对话历史') : ui('Back to chat', '返回对话')
      }}
    </button>
    <h3>{{ reading?.title || ui('Chat history', '对话历史') }}</h3>
    <p v-if="opening" role="status" class="small">{{ ui('Opening chat…', '正在打开对话…') }}</p>
    <template v-if="reading">
      <p class="small">
        {{ reading.scope }} ·
        {{
          view === 'archived'
            ? ui(
                'Read only. Unarchive to continue in the original workspace.',
                '只读。取消归档后可在原工作区继续。',
              )
            : reason
        }}
      </p>
      <button
        v-if="selected"
        class="link back"
        :disabled="opening"
        @click="openChat(selected, view === 'archived')"
      >
        {{
          view === 'archived'
            ? ui('Unarchive and continue', '取消归档并继续')
            : ui('Retry opening', '重试打开')
        }}
      </button>
      <div class="list"><SavedTranscript :chat="reading" :ui="ui" /></div>
    </template>
    <template v-else>
      <div class="filters" :inert="opening">
        <button :aria-pressed="view === 'here'" @click="view = 'here'">{{ ui('Here', '当前') }}</button>
        <button :aria-pressed="view === 'all'" @click="view = 'all'">
          {{ ui('All chats', '全部对话') }}
        </button>
        <button :aria-pressed="view === 'archived'" @click="view = 'archived'">
          {{ ui('Archived', '已归档') }}
        </button>
      </div>
      <label class="search">
        <Search :size="15" />
        <input
          ref="field"
          v-model="query"
          type="search"
          maxlength="160"
          :aria-label="ui('Search chats', '搜索对话')"
          :placeholder="ui('Search titles and messages', '搜索标题和消息')"
        />
      </label>
      <button v-if="hasDraft && view === 'here' && !query" class="link back" @click="emit('resume')">
        {{ ui('Resume unsent draft', '继续未发送的草稿') }}
      </button>
      <p v-if="problem" role="alert" class="assistant-error">
        {{ ui('Could not update local history.', '无法更新本地记录。') }}
        <button class="link" @click="load()">{{ ui('Retry', '重试') }}</button>
      </p>
      <div class="list" :inert="opening" :aria-busy="loading || opening">
        <p v-if="!loading && !problem && !items.length" class="small">
          {{
            query ? ui('No matching chats', '没有匹配的对话') : ui('No saved chats yet', '还没有保存的对话')
          }}
        </p>
        <template v-for="[group, chats] in groups" :key="group">
          <h4 v-if="group">{{ chats[0].scope.split(' · ')[0] || ui('Studio', '工作室') }}</h4>
          <div v-for="item in chats" :key="item.id" class="row" :class="{ chosen: item.id === current }">
            <form
              v-if="editing === item.id"
              @submit.prevent="update('rename', { id: item.id, title: title.trim() })"
            >
              <input
                id="history-title"
                v-model="title"
                class="field"
                maxlength="120"
                :aria-label="ui('Chat title', '对话标题')"
              />
              <button class="link" :disabled="!title.trim() || loading">{{ ui('Save', '保存') }}</button>
              <button type="button" class="link" @click="cancel">{{ ui('Cancel', '取消') }}</button>
            </form>
            <template v-else-if="removing === item.id">
              <span>{{ ui('Delete this chat permanently?', '永久删除此对话？') }}</span>
              <button class="link danger" :disabled="loading" @click="update('delete', { id: item.id })">
                {{ ui('Delete', '删除') }}
              </button>
              <button class="link" @click="cancel">{{ ui('Cancel', '取消') }}</button>
            </template>
            <template v-else>
              <button class="chat-item" :title="item.title" :disabled="loading" @click="openChat(item)">
                <strong>{{ item.title }}</strong>
                <span>{{ new Date(item.updated * 1000).toLocaleDateString() }} · {{ item.scope }}</span>
              </button>
              <button
                v-if="view !== 'archived'"
                class="ib"
                :disabled="loading"
                :aria-label="item.pinned ? ui('Unpin chat', '取消置顶') : ui('Pin chat', '置顶对话')"
                @click="update('flag', { id: item.id, flag: 'pinned', value: !item.pinned })"
              >
                <Pin v-if="!item.pinned" :size="14" />
                <PinOff v-else :size="14" style="color: var(--accent-text)" />
              </button>
              <button
                class="ib"
                :disabled="loading"
                :aria-label="
                  view === 'archived' ? ui('Unarchive chat', '取消归档') : ui('Archive chat', '归档对话')
                "
                @click="update('flag', { id: item.id, flag: 'archived', value: view !== 'archived' })"
              >
                <ArchiveRestore v-if="view === 'archived'" :size="14" />
                <Archive v-else :size="14" />
              </button>
              <button class="ib" :aria-label="ui('Rename chat', '重命名对话')" @click="rename(item)">
                <Pencil :size="14" />
              </button>
              <button class="ib" :aria-label="ui('Delete chat', '删除对话')" @click="remove(item.id)">
                <Trash2 :size="14" />
              </button>
            </template>
          </div>
        </template>
        <button v-if="more" class="link" :disabled="loading" @click="load(true)">
          {{ ui('Load more', '加载更多') }}
        </button>
      </div>
      <label v-if="retention" class="retention">
        {{ ui('Keep local chats', '保留本地对话') }}
        <select v-model="choice" class="field" :aria-label="ui('Chat retention', '对话保留时间')">
          <option value="forever">{{ ui('Until deleted', '直到手动删除') }}</option>
          <option v-for="days in [90, 30, 7]" :key="days" :value="String(days)">
            {{ ui(days + ' days', days + ' 天') }}
          </option>
          <option value="off">{{ ui('Stop saving', '停止保存') }}</option>
        </select>
      </label>
      <template v-if="retention !== choice">
        <p class="small" v-if="choice !== 'off' && choice !== 'forever'">
          {{
            ui(
              'Chats inactive longer than this will be permanently deleted.',
              '超过此期限未使用的对话将被永久删除。',
            )
          }}
        </p>
        <div class="controls">
          <button class="link" :disabled="loading" @click="update('retention', { days: choice })">
            {{ ui('Confirm change', '确认更改') }}
          </button>
          <button class="link" @click="choice = retention">{{ ui('Cancel', '取消') }}</button>
        </div>
      </template>
      <p v-else class="small">
        {{
          retention === 'off'
            ? ui('New messages are not saved. Existing chats remain.', '新消息不会保存。已有对话仍保留。')
            : ui(
                'Saved in this local workspace. Audio and attachments stay out of chat history.',
                '仅保存在本地工作区。对话历史不保存音频和附件。',
              )
        }}
      </p>
    </template>
  </section>
</template>

<style scoped>
.history {
  display: flex;
  flex: 1;
  min-height: 0;
  flex-direction: column;
  gap: 12px;
  padding: 6px 15px 16px;
  font-size: 13px;
}
.filters {
  display: flex;
  background: var(--fill);
  padding: 3px;
  border-radius: 9px;
}
.filters button {
  flex: 1;
  border: none;
  border-radius: 7px;
  background: transparent;
  font: inherit;
  color: var(--label2);
  padding: 5px 0;
}
.filters button[aria-pressed='true'] {
  color: var(--label);
  background: var(--win);
  box-shadow: 0 1px 3px #0002;
}
.back,
.search,
.row,
.row form,
.retention,
.controls {
  display: flex;
  align-items: center;
  gap: 6px;
}
.back {
  align-self: flex-start;
}
.search {
  border: 1px solid var(--sep);
  border-radius: 10px;
  background: var(--win);
  padding: 6px 10px;
  color: var(--label2);
}
.retention select {
  flex: 1;
  min-width: 0;
  max-width: 55%;
}
.search:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 2px var(--sel-edge);
}
#assistant-panel .search input:focus-visible {
  outline: 0;
}
.search input {
  background: transparent;
  color: var(--label);
  border: 0;
  flex: 1;
  min-width: 0;
  font: inherit;
}
.list {
  flex: 1;
  overflow: auto;
  min-height: 0;
}
h4 {
  font-size: 12px;
  font-weight: 600;
  color: var(--label2);
  margin: 9px 7px 3px;
  overflow-wrap: anywhere;
}
.row {
  border-radius: 9px;
  padding: 7px;
  min-height: 48px;
}
.row:hover,
.row.chosen {
  background: var(--sel);
}
.row form,
.row input,
.row span {
  min-width: 0;
  flex: 1;
}
.chat-item {
  display: grid;
  gap: 2px;
  text-align: left;
  flex: 1;
  min-width: 0;
  background: none;
  border: none;
  color: inherit;
  font: inherit;
  padding: 0;
}
.chat-item strong,
.chat-item span {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.small,
.chat-item span {
  color: var(--label2);
  font-size: 12px;
}
.retention {
  border-top: 1px solid var(--sep);
  padding-top: 12px;
  justify-content: space-between;
}
.danger {
  color: var(--red);
}
</style>
