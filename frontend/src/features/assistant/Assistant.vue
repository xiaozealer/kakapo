<script setup lang="ts">
import { marketplaceSearch, openPreferences } from '../models/preferences'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { registerUpdateGuard } from '../../native/updates'
import {
  ArrowDown,
  ArrowUp,
  ArrowUpLeft,
  ArrowUpRight,
  AudioLines,
  BookOpen,
  Check,
  ChevronDown,
  CircleAlert,
  Download,
  FileText,
  History,
  Layers3,
  MessageCircleMore,
  Mic,
  RotateCcw,
  Sparkles,
  Settings2,
  SlidersHorizontal,
  Square,
  SquarePen,
  X,
} from '@lucide/vue'
import ChatHistory from './ChatHistory.vue'
import SavedTranscript from './SavedTranscript.vue'
import { usageLine } from './budgets'
import { goalButtons, goalLine } from './goals'
import { canApprove, draftScope, draftState, pending as pendingDrafts } from './chapterDrafts'
import type { Chat } from './sessions'
import Commands from '../../components/Commands.vue'
import AttachmentPicker from './AttachmentPicker.vue'
import VoiceReferencePicker from './VoiceReferencePicker.vue'
import { useVoiceReference, type VoiceReferenceResult } from './voiceReference'
import type { Proposal } from '../../actions/registry'
import { shortcut } from '../../platform'
import { useStudio } from '../../stores/studio'
import { production } from '../production/workspace'
import EditWithAI from './EditWithAI.vue'
import { waveRange, rangeLabel, selectSpan } from './waveRange'
import Suggestions from './Suggestions.vue'
import AuditionPlayer from './AuditionPlayer.vue'
import ApprovalScope from './ApprovalScope.vue'
import ResultList from './ResultList.vue'
import { localAudio, maxMessageChars, subtitleFile, type Reply, type ReplyLink } from './protocol'
import { openTarget, finderProject } from './scope'
import { auditionPlaying, needsAudition, useAssistant } from './useAssistant'
import ActivityLog from './ActivityLog.vue'
import ActivitySummary from './ActivitySummary.vue'
import RunProgress from './RunProgress.vue'
import StreamingMarkdown from './StreamingMarkdown.vue'
import { MarkdownInline } from './markdown'
import QueuedMessages from './QueuedMessages.vue'
import { sameText, timeline, type TimelineItem } from './liveStatus'
import type { RunState } from './activity'
import './assistant.css'

const studio = useStudio()

const {
  open,
  sessions,
  reopen,
  inspector,
  guide,
  ui,
  choice,
  automatic,
  suggestions,
  specific,
  first,
  last,
  limit,
  invalid,
  draft,
  turns,
  attachments,
  changedReferences,
  active,
  phase,
  job,
  busy,
  status,
  elapsed,
  canStop,
  stopRequest,
  scope,
  sync,
  useSelection,
  detachSelection,
  actionScope,
  preview,
  send,
  check,
  loadAudition,
  resumeLabel,
  invoke,
  undoControl,
  act,
  decline,
  mode,
  approvePlan,
  cancelPlan,
  goalControl,
  goalEntry,
  approveDraft,
  approveAllDrafts,
  undoDraft,
  loadDraftAudition,
  draftHeard,
  lang,
  now,
  queue,
  background,
  canSteer,
  enqueue,
  retargeted,
  retargetQueued,
  unverifiedTurn,
  steerNow,
  sendQueued,
  editQueued,
  removeQueued,
  retry,
} = useAssistant()

// The voice reference picker, inline above the composer: suggested when the
// message asks for the user's own voice, or opened from the attach menu.
const voiceReference = useVoiceReference(() => ({
  draft: draft.value,
  context: scope.value.context,
  busy: busy.value,
  referenced: attachments.items.some((x) => !x.ready || x.ready.kind !== 'text'),
}))
watch([draft, busy, () => attachments.items.length], () => voiceReference.sync())
watch(
  () => scope.value.context.project,
  (project) => voiceReference.moved(project),
)
function attachVoiceReference(result: VoiceReferenceResult) {
  attachments.select(result, voiceReference.picker?.project ?? null)
  voiceReference.used()
}
type Text = Extract<TimelineItem, { type: 'text' }>
// A working run as the conversation shows it: steps and commentary, and the reply being written (`tail`).
// Once the card arrives it is authoritative: streamed text it already shows is not shown again.
function liveView(state: RunState, reply?: Reply): { items: TimelineItem[]; tail?: Text } {
  const view = timeline(state)
  const prose = reply ? [reply.detail, reply.intro] : []
  const shown = (text: string) => !prose.some((p) => sameText(text, p))
  const items = view.items.filter((item) => item.type !== 'text' || shown(item.text))
  const tail = view.tail && shown(view.tail.text) ? view.tail : undefined
  if (tail && reply) return { items: [...items, tail] }
  return { items, tail }
}
const views = computed(() => {
  const map = new Map<object, ReturnType<typeof liveView>>()
  for (const entry of turns.value) if (entry.live) map.set(entry, liveView(entry.live, entry.reply))
  for (const item of background.value) if (item.live) map.set(item, liveView(item.live, item.reply))
  return map
})
const modeHint = computed(
  () =>
    ({
      plan: ui(
        'Plan: the assistant reads and proposes a plan for you to approve. Nothing is drafted or changed.',
        '规划：助手只读取内容并提出计划，由你批准。不会生成草稿或修改内容。',
      ),
      interactive: ui(
        'Interactive: each preview asks before it renders. Applying always asks.',
        '逐步确认：每次生成试听前都会询问。应用更改始终需要确认。',
      ),
      autonomous: ui(
        'Draft renders without a click: private previews run on their own. Applying always asks.',
        '自动草稿：私有试听会自动生成。应用更改始终需要确认。',
      ),
    })[mode.value],
)
const { browsing, saved, id: chatId, error: historyError, title: chatTitle, switching } = sessions
// The goal row's buttons: Pause and Stop also while a round runs (goals.ts).
const goalRow = computed(() =>
  goalButtons(goalEntry.value?.reply?.goal, {
    busy: busy.value,
    stale: goalEntry.value?.stale,
    waiting: !!goalEntry.value?.reply?.token,
  }),
)
const stopLabel = computed(() => {
  if (active.value?.stopping) return ui('Stopping', '正在停止')
  if (!canStop.value) return ui('Cannot stop this step', '当前步骤无法停止')
  return job.value ? ui('Cancel job', '取消任务') : ui('Stop request', '停止请求')
})
const commands = ref<InstanceType<typeof Commands>>()
function previewAction(proposal: Proposal) {
  if (!open.value) useSelection()
  present()
  stop()
  void preview(proposal)
}
const panel = ref<HTMLElement>()
const scroll = ref<HTMLElement>()
const input = ref<HTMLTextAreaElement>()
const more = ref(false)
const unread = ref(false)
const bars = ['#toolbar', '#projview > .toolbar', '#exportsview .ev-head']
const hotkey = shortcut('J')
const name = 'AI Kakapo'
const examples = computed(() => {
  const context = scope.value.context
  const { workspace, project, book } = context
  const rank = (key: string) =>
    key === workspace
      ? 0
      : (project && key === 'timeline') || (book && key === 'script')
        ? 1
        : key === 'studio'
          ? 2
          : 3
  const list = (guide.value?.capabilities || []).filter(
    (c) => c.example && c.title && (!c.requires || context[c.requires]),
  )
  return list.sort((a, b) => rank(a.workspace) - rank(b.workspace))
})
const book = computed(() =>
  automatic.value.context.book ? automatic.value : scope.value.context.book ? scope.value : undefined,
)
const autoBook = computed(() => {
  const source = book.value
  if (!source) return ''
  const name = source.context.line ? source.item : source.parent || ui('Current chapter', '当前章节')
  return ui('Auto', '自动') + ' · ' + name
})
const starters = computed(() => {
  const context = scope.value.context
  if (context.book)
    return [
      ui('Make it cinematic.', '加点电影感。'),
      ui('How would you build tension here?', '这里怎么处理会更有悬念？'),
      ui('Add soft rain under the narration.', '在旁白下面加一点轻柔的雨声。'),
    ]
  if (context.project) return [ui('How could I give this mix more depth?', '怎么让混音更有层次感？')]
  if (context.voice)
    return [ui('Write a short audition script for this voice.', '帮这个声音写一段试音台词。')]
  return [ui('How would you set a scene using only sound?', '只用声音，怎么让听众感受到场景？')]
})
const prompt = computed(() =>
  busy.value
    ? ui('Type a follow-up · Enter queues it', '输入后续消息 · 回车加入队列')
    : ((active.value?.reply && !active.value.stale && !active.value.dismissed && !active.value.detached) ||
    (!active.value && saved.value))
    ? ui('Ask a follow-up or try another idea…', '继续聊聊，或试试别的想法…')
    : ui('Ask anything or describe what you imagine…', '随便问问，或说说你的想法…'),
)
function conversational(reply: Reply) {
  return (
    reply.detail &&
    !reply.token &&
    !reply.undo &&
    !reply.job &&
    (reply.action === 'discussion' || reply.action === 'advice' || reply.action === 'clarify')
  )
}
// Only auditionable sound layers have supplementary technical notes.
// Keep all other plans and missing-capability instructions expanded.
const soundLayers = new Set([
  'book-ambience',
  'book-sound',
  'book-sound-edit',
  'book-crowd-edit',
  'book-quieter',
  'book-score',
])
function soundPreview(reply: Reply) {
  return soundLayers.has(reply.action ?? '') && reply.audio?.some((take) => localAudio(take.url))
}
// When the model answered in its own words (`intro`) over what a read-only tool found, its prose already says what
// the facts show: they fold under one line, as checked results do. A card without that answer (the facts are the
// answer), or one that waits for approval, runs a job or can be undone, keeps them open.
function folded(reply: Reply) {
  return soundPreview(reply) || (!!reply.intro && !reply.token && !reply.job && !reply.undo)
}
let previousFocus: HTMLElement | null
let media: HTMLAudioElement | undefined
function stop() {
  media?.pause()
}
function audition(audio: HTMLAudioElement) {
  if (audio !== media) stop()
  production.stop()
  document.querySelectorAll<HTMLAudioElement>('audio').forEach((other) => {
    if (other !== audio) other.pause()
  })
  media = audio
}
function otherPlayback(event: Event) {
  if (
    event.target !== media &&
    event.target instanceof HTMLMediaElement &&
    !panel.value?.contains(event.target)
  )
    stop()
}
function example(message: string) {
  draft.value = message
  focus()
}
function dismiss() {
  const entry = active.value
  decline(entry)
  if (entry?.reply?.undo) {
    entry.reply = {
      title: ui('Preview dismissed', '已放弃预览'),
      scope: entry.reply.scope,
      used: 'rules',
      detail: ui('The previous edit is still applied.', '上一步编辑仍已应用。'),
      undo: entry.reply.undo,
    }
  } else if (entry) entry.dismissed = true
  stop()
  focus()
}
function focus() {
  nextTick(() => input.value?.focus({ preventScroll: true }))
}
function present() {
  if (!open.value) previousFocus = document.activeElement as HTMLElement | null
  sync()
  browsing.value = false
  open.value = true
  unread.value = false
  document.body.classList.add('assistant-open')
  focus()
}
function close(restore = true) {
  browsing.value = false
  stop()
  open.value = false
  attachments.dragging = false
  document.body.classList.remove('assistant-open')
  if (restore)
    nextTick(() => {
      const origin =
        previousFocus?.getClientRects().length && previousFocus !== document.body
          ? previousFocus
          : Array.from(document.querySelectorAll<HTMLElement>('.assistant-trigger')).find(
              (b) => b.getClientRects().length,
            )
      origin?.focus({ preventScroll: true })
    })
}
function toggle(e?: Event) {
  if (document.querySelector('dialog[open]')) return
  const message = e instanceof CustomEvent ? e.detail?.message : undefined
  if (typeof message === 'string') {
    e?.preventDefault()
    useSelection()
    present()
    if (busy.value) draft.value = [draft.value, message].filter(Boolean).join('\n')
    else send(message, 'editor')
  } else if (open.value) close()
  else present()
}
function openSelection() {
  if (busy.value || document.querySelector('dialog[open]')) return false
  useSelection()
  present()
  return true
}
function edit(message: string | undefined, stamp: string) {
  if (!openSelection()) return
  if (
    stamp === scope.value.stamp &&
    (specific.value || scope.value.context.playheadLine) &&
    !scope.value.locked
  ) {
    // A typed project question uses normal chat. Explicit suggestions are scoped edits.
    const typedClip = message === undefined && studio.project && scope.value.context.clip
    send(message, typedClip ? 'editor' : 'selection')
  }
}
function fromFinder(event: Event) {
  if (event instanceof CustomEvent)
    finderProject(
      event.detail?.project,
      () => busy.value || !!draft.value.trim(),
      () => close(false),
    )
}
function askSelection(message?: string) {
  // Inspector edits and suggestions belong to the visible selection even
  // when the previous plan targeted another layer in the same project.
  edit(message, (open.value ? scope.value : automatic.value).stamp)
}
function chapterEffects() {
  document.getElementById('abaddmenu')!.hidePopover()
  if (busy.value || document.querySelector('dialog[open]')) return
  present()
  detachSelection()
  const { stamp, context } = scope.value
  if (!context.book || context.enhance !== 'chapter' || invalid.value) return
  // Typed arguments, exactly as the Actions form sends them. No prose to interpret.
  void preview({
    stamp,
    context,
    title: ui('Sound effects for entire chapter', '为整章添加音效'),
    request: { steps: [{ op: 'score', layers: ['effects'] }] },
  })
}
function enhanceHere() {
  if (document.querySelector('dialog[open]')) return
  present()
  if (busy.value) return
  if (!scope.value.context.book) useSelection(true)
  if (!scope.value.context.book || invalid.value) return
  // The bound selection supplies the address, including an explicitly cleared
  // chip or a range. Do not overwrite it with a chapter name in the prompt.
  send(
    ui(
      'Make it cinematic with music that follows the story, ambience and synchronized effects.',
      '添加随剧情变化的电影感配乐、环境声和同步音效。',
    ),
    'score',
  )
}
function key(e: KeyboardEvent) {
  if (e.isComposing || e.keyCode === 229 || document.querySelector('dialog[open]')) return
  if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'j') {
    e.preventDefault()
    if (!e.repeat) toggle()
  } else if (
    open.value &&
    e.key === 'Escape' &&
    panel.value?.contains(e.target as Node) &&
    !panel.value?.querySelector('.attach-picker[data-expanded=true]') &&
    !(e.target instanceof HTMLSelectElement)
  ) {
    e.preventDefault()
    e.stopPropagation()
    if (browsing.value) toggleHistory()
    else close()
  }
}
function outside(e: Event) {
  if (
    open.value &&
    innerWidth <= 1100 &&
    e.target instanceof Element &&
    !e.target.closest('#assistant-panel, .assistant-trigger, dialog, [popover]')
  )
    close(false)
}
function submit() {
  if (invalid.value || attachments.blocked) return
  if (busy.value) {
    // Typing continues while the assistant works: Enter queues the message for the next turn.
    if (draft.value.trim() && !switching.value && enqueue(draft.value)) draft.value = ''
    return
  }
  if (draft.value.trim()) {
    more.value = false
    send()
    focus()
  }
}
function type(e: KeyboardEvent) {
  if (e.key !== 'Enter' || e.shiftKey || e.isComposing || e.keyCode === 229) return
  e.preventDefault()
  submit()
}
function toggleHistory() {
  stop()
  browsing.value = !browsing.value
  if (!browsing.value) focus()
}
async function restoreChat(chat: Chat, visible: () => boolean) {
  stop()
  await reopen(chat, visible)
  if (!browsing.value && open.value) focus()
}
function fresh() {
  if (busy.value) return
  stop()
  sessions.clear()
  more.value = false
  focus()
}
function downloadSubtitles(link: ReplyLink) {
  if (!subtitleFile(link)) return
  const anchor = document.createElement('a')
  const url = URL.createObjectURL(new Blob([link.text], { type: 'text/plain;charset=utf-8' }))
  anchor.href = url
  anchor.download = link.filename
  document.body.append(anchor)
  try {
    anchor.click()
  } finally {
    anchor.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 30_000)
  }
}
function selectText(event: FocusEvent) {
  if (event.target instanceof HTMLTextAreaElement) event.target.select()
}
declare function closeSettings(): boolean
function jump({ target, plugin, query }: ReplyLink) {
  if (document.querySelector('dialog[open]')) return
  if (!plugin) close(false)
  if (target === 'plugins' || target === 'marketplace') {
    if (target === 'marketplace') marketplaceSearch.value = typeof query === 'string' ? query.slice(0, 100) : ''
    void openPreferences('plugins')
    return
  }
  const source = active.value
  if (!plugin || source?.reply?.setupPlugin !== plugin || !source.reply.canAdvance) {
    openTarget(target, plugin)
    return
  }
  // The original turn is the only authority to prepare another preview.
  // Never send the composer's current text or click the approval button.
  const turn = source.reply.turn
  openTarget(target, plugin, () => {
    if (active.value !== source || source.reply?.turn !== turn || source.dismissed || busy.value) return
    if (document.querySelector('dialog[open]:not(#setupsheet)')) return
    if (!closeSettings()) return
    sync()
    void act('advance')
  })
}
watch([draft, open], async () => {
  await nextTick()
  const el = input.value
  if (el) {
    el.style.height = 'auto'
    el.style.height = Math.min(el.scrollHeight, 122) + 'px'
  }
})
// Follow new output only while the reader is at the bottom. Reading earlier messages keeps the position,
// and new content below offers "Jump to latest" instead.
const following = ref(true)
const unseen = ref(false)
const log = ref<HTMLElement>()
let quietUntil = 0
function onScroll() {
  const chat = scroll.value
  if (!chat) return
  following.value = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 40
  if (following.value) unseen.value = false
}
function toLatest() {
  const chat = scroll.value
  if (chat) chat.scrollTop = chat.scrollHeight
  following.value = true
  unseen.value = false
}
watch(log, (element, _, cleanup) => {
  if (!element || typeof ResizeObserver === 'undefined') return
  let height = element.offsetHeight
  const observer = new ResizeObserver(() => {
    const grew = element.offsetHeight > height
    height = element.offsetHeight
    if (!grew || performance.now() < quietUntil) return
    if (following.value) toLatest()
    else unseen.value = true
  })
  observer.observe(element)
  cleanup(() => observer.disconnect())
})
watch([open, active, phase, saved, browsing, () => active.value?.failed], async (next, previous) => {
  await nextTick()
  const chat = scroll.value
  if (!chat) return
  // Opening the panel, a new message, another chat or leaving history starts at the latest output.
  const moved = [0, 1, 3, 4].some((i) => next[i] !== previous[i])
  const answer = chat.querySelector('.assistant-turn:last-child .assistant-prose')
  if (
    answer &&
    active.value?.reply &&
    conversational(active.value.reply) &&
    !phase.value &&
    !active.value.failed &&
    !active.value.streamed &&
    (moved || following.value)
  ) {
    // Long answers should open on the first paragraph, with the model visible.
    chat.scrollTop += answer.getBoundingClientRect().top - chat.getBoundingClientRect().top - 44
    quietUntil = performance.now() + 400
    unseen.value = false
  } else if (moved || following.value) {
    chat.scrollTop = active.value || saved.value ? chat.scrollHeight : 0
    following.value = true
    unseen.value = false
  }
})
watch(busy, (next, previous) => {
  if (previous && !next && !open.value) unread.value = true
})
watch(() => scope.value.stamp, stop)
onMounted(() => {
  registerUpdateGuard(() => busy.value || !!draft.value.trim() || attachments.items.length > 0)
  window.addEventListener('keydown', key, true)
  window.addEventListener('studio:assistant', toggle)
  window.addEventListener('studio:enhance', enhanceHere)
  window.addEventListener('studio:openProject', fromFinder)
  document.addEventListener('focusin', outside)
  document.addEventListener('pointerdown', outside)
  document.addEventListener('play', otherPlayback, true)
})
onUnmounted(() => {
  close(false)
  window.removeEventListener('keydown', key, true)
  window.removeEventListener('studio:assistant', toggle)
  window.removeEventListener('studio:enhance', enhanceHere)
  window.removeEventListener('studio:openProject', fromFinder)
  document.removeEventListener('focusin', outside)
  document.removeEventListener('pointerdown', outside)
  document.removeEventListener('play', otherPlayback, true)
})
</script>

<template>
  <Teleport to="#abaddmenu">
    <button role="menuitem" :disabled="busy" @click="chapterEffects">
      <Sparkles :size="14" aria-hidden="true" />
      {{ ui('Sound effects for entire chapter…', '为整章添加音效…') }}
    </button>
  </Teleport>
  <Teleport to="#studio-tools">
    <Commands
      ref="commands"
      :current="actionScope"
      :busy="busy || (open && invalid)"
      @preview="previewAction"
    />
  </Teleport>
  <EditWithAI :scope="automatic" :busy="busy" @send="edit" />
  <Teleport v-for="bar in bars" :key="bar" :to="bar">
    <button
      class="tb assistant-trigger"
      :class="{ unread, working: busy }"
      :aria-label="name"
      :title="name + ' (' + hotkey + ')'"
      aria-controls="assistant-panel"
      :aria-expanded="open"
      aria-keyshortcuts="Meta+J Control+J"
      @click="toggle"
    >
      <MessageCircleMore :size="17" />
      <span>{{ name }}</span>
    </button>
  </Teleport>
  <Teleport to="#assistant-context">
    <section
      v-if="inspector && !open && automatic.item && !automatic.locked"
      class="assistant-compact"
      @keydown.stop
    >
      <button
        class="assistant-compact-heading"
        :title="name + ' (' + hotkey + ')'"
        @click="openSelection()"
      >
        <MessageCircleMore :size="15" /><strong>{{ name }}</strong
        ><ArrowUpRight :size="14" />
      </button>
      <div v-if="automatic.context.rangeStart != null && waveRange" class="assistant-span">
        <AudioLines :size="13" />{{ rangeLabel(waveRange) }}
        <button type="button" class="link" @click="selectSpan()">
          {{ ui('Use whole clip', '选整段') }}
        </button>
      </div>
      <form class="assistant-quick" @submit.prevent="askSelection()">
        <input
          v-model="draft"
          :maxlength="maxMessageChars"
          :aria-label="
            automatic.context.clip
              ? ui('Ask about this clip', '询问这个片段')
              : ui('Ask about this line', '询问这句台词')
          "
          :placeholder="ui('Ask a question or suggest an edit…', '提问或说说想怎么改…')"
          @keydown.enter="($event.isComposing || $event.keyCode === 229) && $event.preventDefault()"
        />
        <button
          type="submit"
          class="ib"
          :aria-label="ui('Send request', '发送请求')"
          :disabled="busy || !draft.trim()"
        >
          <ArrowUp :size="15" />
        </button>
      </form>
      <Suggestions
        :items="suggestions"
        :busy="busy"
        :line-inspector="!!automatic.context.book"
        @choose="askSelection"
      />
    </section>
  </Teleport>
  <Teleport to="body">
    <aside
      v-if="open"
      id="assistant-panel"
      ref="panel"
      :aria-label="name"
      @keydown.stop
      @dragenter="attachments.drag($event, busy)"
      @dragover="attachments.drag($event, busy)"
      @dragleave="attachments.leave"
      @drop="attachments.drag($event, busy)"
    >
      <header class="insp-top assistant-head">
        <button class="ib" :disabled="busy" :aria-pressed="browsing"
          :aria-label="ui('Chat history', '对话历史')" :title="ui('Chat history', '对话历史')"
          @click="toggleHistory"><History :size="17" /></button>
        <h2>{{ name }}</h2>
        <button
          class="action-launch"
          :aria-label="ui('Studio Actions', '工作室操作')"
          :title="`${ui('Browse actions', '浏览操作')} (${shortcut('K')})`"
          @click="commands?.open(true)"
        >
          <SlidersHorizontal :size="15" /><span>{{ ui('Actions', '操作') }}</span>
        </button>
        <button
          class="ib"
          :aria-label="ui('Conversation memory', '对话记忆')"
          :title="ui('Conversation memory', '对话记忆')"
          aria-haspopup="dialog"
          @click="openPreferences()"
        >
          <Settings2 :size="16" />
        </button>
        <button
          class="ib"
          :aria-label="ui('Close AI Kakapo', '关闭 AI Kakapo')"
          :title="ui('Close AI Kakapo', '关闭 AI Kakapo') + ' (' + hotkey + ')'"
          @click="close()"
        >
          <X :size="17" />
        </button>
      </header>
      <div class="assistant-thread">
        <button class="link thread-title" :disabled="busy" :title="chatTitle"
          :aria-label="ui('Switch chat', '切换对话')" :aria-expanded="browsing" @click="toggleHistory">
          <span>{{ chatTitle || ui('Choose a chat', '选择对话') }}</span>
          <ChevronDown :size="14" />
        </button>
        <button class="link thread-new" :disabled="busy" @click="fresh">
          <SquarePen :size="14" />{{ ui('New chat', '新对话') }}
        </button>
      </div>
      <p v-if="switching && phase !== 'navigate'" role="status" class="assistant-note">
        {{ ui('Finishing in the previous workspace before switching chats.', '正在完成上一个工作区的任务，随后将切换对话。') }}
      </p>
      <ChatHistory
        v-if="browsing"
        :context="scope.context"
        :current="chatId"
        :has-draft="sessions.hasDraft.value"
        @resume="sessions.resumeDraft(); focus()"
        :ui="ui"
        @back="toggleHistory"
        :visit="restoreChat"
        @forget="sessions.forget"
        @rename="(id, title) => { if (id === chatId) chatTitle = title }"
      />
      <template v-else>
      <div class="assistant-scope">
        <label>
          <Mic v-if="scope.context.voice" :size="15" />
          <Layers3 v-else-if="scope.context.project" :size="15" />
          <BookOpen v-else-if="scope.context.book" :size="15" />
          <FileText v-else :size="15" />
          <select v-model="choice" :aria-label="ui('AI Kakapo context', 'AI Kakapo 上下文')">
            <option value="auto">
              {{
                (automatic.context.book && autoBook) ||
                automatic.item ||
                automatic.parent ||
                (automatic.context.workspace === 'exports'
                  ? ui('Exports', '导出')
                  : ui('Workspace', '当前工作区'))
              }}
            </option>
            <option v-if="automatic.context.project && automatic.item && automatic.parent" value="parent">
              {{ ui('Whole project', '整个项目') }} · {{ automatic.parent }}
            </option>
            <template v-if="book">
              <option v-if="!automatic.context.book" value="script">{{ autoBook }}</option>
              <option value="scene" :disabled="!limit">{{ ui('Line range…', '指定句子范围…') }}</option>
              <option value="chapter">{{ ui('Whole chapter', '整章') }} · {{ book.parent }}</option>
              <option v-if="book.context.book !== '000000000000'" value="book">
                {{ ui('Entire book', '整本书') }}
              </option>
            </template>
            <option value="studio">{{ ui('Studio · no selection', '工作室 · 不附带选区') }}</option>
            <optgroup v-if="studio.cast.length" :label="ui('Voices', '声音')">
              <option v-for="v in studio.cast" :key="v.name" :value="'voice:' + v.name">
                {{ ui('Voice', '声音') }} · {{ v.title }}
              </option>
            </optgroup>
          </select>
          <ChevronDown :size="13" />
        </label>
        <button
          v-if="choice !== 'studio'"
          class="ib"
          :aria-label="ui('Clear context', '清除上下文')"
          :title="ui('Clear context', '清除上下文')"
          @click="choice = 'studio'"
        >
          <X :size="14" />
        </button>
      </div>
      <section v-if="choice === 'scene'" class="assistant-range">
        <div class="assistant-lines">
          <label
            >{{ ui('From line', '起始句') }}
            <input v-model.number="first" type="number" min="1" :max="limit" :aria-invalid="invalid"
          /></label>
          <label
            >{{ ui('To line', '结束句') }}
            <input v-model.number="last" type="number" :min="first" :max="limit" :aria-invalid="invalid"
          /></label>
        </div>
        <p v-if="invalid && first && last" class="warn" role="alert">
          {{
            ui(`Choose lines in order from 1 to ${limit}.`, `请按顺序选择第 1 至 ${limit} 句之间的范围。`)
          }}
        </p>
      </section>
      <div v-if="scope.context.rangeStart != null && waveRange" class="assistant-span">
        <AudioLines :size="13" />{{ ui('Clip range', '片段范围') }} · {{ rangeLabel(waveRange) }}
        <button type="button" class="link" @click="selectSpan()">
          {{ ui('Use whole clip', '选整段') }}
        </button>
      </div>
      <div ref="scroll" class="assistant-chat" @scroll.passive="onScroll">
        <p v-if="historyError" role="status" class="assistant-note">{{ ui('Chat history is unavailable. New messages may not be saved.', '对话历史不可用，新消息可能无法保存。') }}</p>
        <section v-if="!turns.length && !saved" class="assistant-welcome">
          <div class="assistant-mark" aria-hidden="true">
            <AudioLines :size="30" /><Sparkles :size="14" />
          </div>
          <h3>{{ ui('What’s on your mind?', '想聊点什么？') }}</h3>
          <p>
            {{
              ui(
                'Talk through an idea, ask a question or describe an edit. You decide what to apply.',
                '可以一起想点子、聊聊问题，或说说想怎么改。任何修改都会先让你确认。',
              )
            }}
          </p>
          <div class="assistant-ideas">
            <button
              v-for="starter in starters"
              :key="starter"
              :disabled="!!draft"
              @click="example(starter)"
            >
              {{ starter }}<ArrowUpLeft :size="15" />
            </button>
            <template v-if="!specific">
              <button
                v-for="item in examples.slice(0, more ? undefined : scope.context.book ? 0 : 1)"
                :key="item.title + item.example"
                :disabled="!!draft"
                @click="example(item.example)"
              >
                <strong>{{ item.title }}</strong>
                <span>{{ item.example }}</span>
                <ArrowUpLeft :size="15" />
              </button>
            </template>
          </div>
          <Suggestions v-if="specific" :items="suggestions" :busy="busy" @choose="askSelection" />
          <button
            v-else-if="examples.length > (scope.context.book ? 0 : 1)"
            class="link"
            :aria-expanded="more"
            @click="more = !more"
          >
            {{ more ? ui('Show less', '收起') : ui('More examples', '更多示例') }}
          </button>
        </section>
        <div
          ref="log"
          role="log"
          :aria-label="ui('Conversation', '对话')"
          aria-live="polite"
          aria-relevant="additions text"
        >
          <SavedTranscript v-if="saved" :chat="saved" :ui="ui"/>
          <article v-for="(entry, index) in turns" :key="index" class="assistant-message assistant-turn">
            <small
              v-if="entry.scope.context.clip || entry.scope.context.line"
              class="assistant-attached-target"
              >{{ entry.scope.item }}</small
            >
            <small
              v-if="entry.references?.length"
              class="assistant-attached-target"
              :title="entry.references.map((a) => a.name).join(', ')"
            >
              {{ ui('References', '参考') }} ·
              {{ entry.references.map((a, i) => i + 1 + ' ' + a.name).join(' · ') }}
            </small>
            <p class="assistant-user">{{ entry.prompt }}</p>
            <p v-for="(text, i) in entry.steered" :key="'steered' + i" class="assistant-steered">
              <span>{{ text }}</span><small>{{ ui('Received', '已收到') }}</small>
            </p>
            <ActivityLog
              v-if="entry.live && views.get(entry)?.items.length"
              :items="views.get(entry)!.items"
              :lang="lang"
              :now="now"
              :ui="ui"
            />
            <ActivitySummary v-else-if="entry.activity" :summary="entry.activity" :lang="lang" :ui="ui" />
            <ActivitySummary
              v-if="entry.jobActivity && !entry.jobLive"
              :summary="entry.jobActivity"
              :lang="lang"
              :ui="ui"
            />
            <template v-if="!entry.reply && views.get(entry)?.tail">
              <div v-if="guide?.model" class="assistant-byline">
                <MessageCircleMore :size="15" /><span :title="guide.model">{{ guide.model }}</span>
              </div>
              <StreamingMarkdown
                class="assistant-prose assistant-streaming"
                :text="views.get(entry)!.tail!.text"
                :streaming="views.get(entry)!.tail!.streaming"
                :aria-busy="views.get(entry)!.tail!.streaming"
              />
            </template>
            <template v-if="entry.reply">
              <div v-if="entry.reply.used === 'model'" class="assistant-byline">
                <MessageCircleMore v-if="conversational(entry.reply)" :size="15" />
                <AudioLines v-else :size="15" />
                <span :title="entry.reply.model">{{
                  entry.reply.model || ui('Local model', '本地模型')
                }}</span>
                <span v-if="conversational(entry.reply)" class="assistant-discussion">{{
                  ui('Chat only', '仅对话')
                }}</span>
              </div>
              <StreamingMarkdown v-if="conversational(entry.reply)" class="assistant-prose" :text="entry.reply.detail" />
              <template v-else>
                <StreamingMarkdown
                  v-if="entry.reply.intro && entry.reply.intro !== entry.reply.detail"
                  class="assistant-prose"
                  :text="entry.reply.intro"
                />
                <h3 v-if="!entry.reply.intro || !soundPreview(entry.reply)">{{ entry.reply.title }}</h3>
                <ApprovalScope
                  v-if="entry.reply.subjects?.length && entry.reply.token"
                  :key="entry.reply.turn"
                  :items="entry.reply.subjects"
                />
                <p v-else-if="entry.reply.scope" class="assistant-target">{{ entry.reply.scope }}</p>
                <StreamingMarkdown v-if="entry.reply.detail" :text="entry.reply.detail" />
              </template>
              <ol
                v-if="entry.reply.stages?.length && entry === active"
                class="assistant-stages"
                :aria-label="ui('Stages', '阶段')"
              >
                <li v-for="(stage, i) in entry.reply.stages" :key="i" :class="stage.status">
                  <span aria-hidden="true">{{
                    stage.status === 'done' ? '✓' : stage.status === 'in_progress' ? '▸' : '○'
                  }}</span>
                  {{ stage.title }}
                </li>
              </ol>
              <div
                v-if="entry.reply.goal && entry === goalEntry"
                class="assistant-goal"
                :class="entry.reply.goal.status"
                role="group"
                :aria-label="ui('Goal', '目标')"
              >
                <span class="assistant-goal-objective">{{ entry.reply.goal.objective }}</span>
                <small>{{ goalLine(entry.reply.goal, ui('en', 'zh') as 'en' | 'zh') }}</small>
                <span v-if="goalRow.stop" class="assistant-goal-actions">
                  <button v-if="goalRow.pause" type="button" class="link" @click="goalControl('pause')">
                    {{ ui('Pause', '暂停') }}
                  </button>
                  <button v-if="goalRow.resume" type="button" class="link" @click="goalControl('resume')">
                    {{ ui(...goalRow.resumeLabel) }}
                  </button>
                  <button v-if="goalRow.stop" type="button" class="link" @click="goalControl('stop')">
                    {{ ui('Stop', '停止') }}
                  </button>
                </span>
              </div>
              <div
                v-if="entry.reply.chapterDrafts?.length"
                class="assistant-chapter-drafts"
                role="group"
                :aria-label="ui('Chapter drafts', '章节草稿')"
              >
                <ol>
                  <li v-for="item in entry.reply.chapterDrafts" :key="item.subagent" :class="item.state">
                    <div class="assistant-chapter-draft-head">
                      <span>
                        <strong>{{ draftScope(item, ui('en', 'zh') as 'en' | 'zh') }}</strong>
                        <small>{{ item.title }}</small>
                      </span>
                      <button
                        v-if="item.token && item.confirm"
                        type="button"
                        class="btn"
                        :disabled="busy || entry.stale || !canApprove(item)"
                        @click="approveDraft(entry, item)"
                      >
                        {{ item.confirm }}
                      </button>
                      <small v-if="item.state" class="assistant-note" role="status">
                        {{ draftState(item, ui('en', 'zh') as 'en' | 'zh') }}
                      </small>
                    </div>
                    <!-- The row's own reply: its preview, measurements, warning, receipt and Undo. -->
                    <div v-if="item.reply" class="assistant-chapter-draft-result">
                      <StreamingMarkdown v-if="item.reply.detail" :text="item.reply.detail" />
                      <ResultList v-if="item.reply.details?.length" :items="item.reply.details" />
                      <p v-if="item.reply.warning" class="assistant-note">
                        <CircleAlert :size="15" />{{ item.reply.warning }}
                      </p>
                      <AuditionPlayer
                        v-if="item.reply.audio?.length"
                        :key="item.reply.turn"
                        :reply="item.reply"
                        :active="item.state === 'next' && !entry.stale"
                        :load="(index, signal) => loadDraftAudition(entry, item, index, signal)"
                        @play="audition"
                        @playing="draftHeard(item, $event)"
                      />
                    </div>
                    <ApprovalScope
                      v-if="item.changed?.length"
                      :items="item.changed"
                      :aria-label="ui('Changed', '已更改')"
                    />
                    <button
                      v-if="item.undo && item.state === 'applied'"
                      type="button"
                      class="btn"
                      :disabled="busy || entry.stale"
                      @click="undoDraft(entry, item)"
                    >
                      {{ ui('Undo', '撤销') }}
                    </button>
                  </li>
                </ol>
                <div class="assistant-choices">
                  <button
                    v-if="pendingDrafts(entry.reply.chapterDrafts).length > 1"
                    type="button"
                    class="btn primary"
                    :disabled="busy || entry.stale"
                    @click="approveAllDrafts(entry)"
                  >
                    {{ ui('Approve all', '全部批准') }}
                  </button>
                  <small class="assistant-note">
                    {{
                      ui(
                        'Each chapter has its own approval. A preview still asks before it is applied.',
                        '每章单独确认。试听后应用前仍会询问。',
                      )
                    }}
                  </small>
                </div>
              </div>
              <p v-if="entry.reply.usage?.length && entry === active" class="assistant-usage">
                {{ usageLine(entry.reply.usage, ui('en', 'zh') as 'en' | 'zh') }}
              </p>
              <template v-if="entry.reply.planReview?.length">
                <ol class="assistant-stages assistant-plan" :aria-label="ui('Proposed plan', '建议的计划')">
                  <li v-for="(stage, i) in entry.reply.planReview" :key="i">
                    <span aria-hidden="true">{{ i + 1 }}</span>
                    <span>
                      <strong>{{ stage.title }}</strong>
                      <small>{{ stage.detail }}</small>
                    </span>
                  </li>
                </ol>
                <div
                  v-if="entry === active && !busy && !entry.dismissed"
                  class="assistant-choices"
                  role="group"
                  :aria-label="ui('Review the plan', '审阅计划')"
                >
                  <button type="button" class="btn primary" @click="approvePlan">
                    {{ ui('Approve plan', '批准计划') }}
                  </button>
                  <button type="button" class="btn" @click="focus">{{ ui('Revise', '修改') }}</button>
                  <button type="button" class="btn" @click="cancelPlan">{{ ui('Cancel', '取消') }}</button>
                  <small class="assistant-note">
                    {{
                      ui(
                        'Approving the plan applies nothing. Each preview and edit still asks.',
                        '批准计划不会应用任何更改。每次试听和编辑仍会询问。',
                      )
                    }}
                  </small>
                </div>
              </template>
              <div
                v-if="entry.reply.choices?.length && entry === active && !busy"
                class="assistant-choices"
                role="group"
                :aria-label="ui('Suggested answers', '建议回答')"
              >
                <button
                  v-for="choice in entry.reply.choices"
                  :key="choice"
                  type="button"
                  class="btn"
                  @click="send(choice)"
                >
                  {{ choice }}
                </button>
              </div>
              <component
                :is="folded(entry.reply) ? 'details' : 'div'"
                v-if="entry.reply.details?.length"
                class="assistant-checks"
              >
                <summary v-if="soundPreview(entry.reply)">
                  {{ ui('Sound and checks', '音效与检查') }}
                </summary>
                <summary v-else-if="folded(entry.reply)">
                  {{ ui(`Details (${entry.reply.details.length})`, `详情（${entry.reply.details.length}）`) }}
                </summary>
                <ResultList :key="entry.reply.turn" :items="entry.reply.details" />
              </component>
              <details
                v-if="entry.reply.checked?.length"
                class="assistant-checks"
                :open="entry.reply.resume === 'preview'"
              >
                <summary>{{ ui('Checked locally', '本地查询结果') }}</summary>
                <ul>
                  <li v-for="(line, i) in entry.reply.checked" :key="i"><MarkdownInline :text="line" /></li>
                </ul>
              </details>
              <p v-if="entry.reply.warning" class="assistant-note">
                <CircleAlert :size="15" />{{ entry.reply.warning }}
              </p>
              <AuditionPlayer
                v-if="entry.reply.audio?.length"
                :key="entry.reply.turn"
                :reply="entry.reply"
                :active="entry === active && !entry.stale && !entry.dismissed && !entry.detached"
                :load="(index, signal) => loadAudition(entry, index, signal)"
                @play="audition"
                @playing="auditionPlaying(entry, $event)"
              />
              <div
                v-if="(entry.reply.remaining?.length || entry.reply.canReviseStep) && entry === active && !entry.stale && !entry.dismissed"
                class="assistant-next"
              >
                <template v-if="entry.reply.remaining?.length">
                  <strong>{{ ui('Next steps', '后续步骤') }}</strong>
                  <span v-for="(item, i) in entry.reply.remaining" :key="i">{{ i + 1 }}. {{ item }}</span>
                  <small>{{ ui('Each change needs your approval.', '每项更改都需单独确认。') }}</small>
                </template>
                <small v-if="entry.reply.canReviseStep">
                  {{ ui('Want a change? Describe it in chat before approving this step.', '想调整？确认这一步前，在对话中告诉我。') }}
                </small>
              </div>
              <div
                v-if="entry === active && !entry.stale && !entry.dismissed && !busy"
                class="assistant-actions"
              >
                <p
                  v-if="
                    changedReferences &&
                    (entry.commandLabel ||
                      entry.reply.resume ||
                      entry.reply.canPlan ||
                      entry.reply.canAdvance ||
                      entry.reply.token)
                  "
                  class="assistant-note"
                >
                  {{ ui('References changed. Send a new request.', '参考资料已变化，请重新发送请求。') }}
                </p>
                <button
                  v-if="entry.commandLabel"
                  :disabled="changedReferences"
                  class="btn primary"
                  @click="invoke"
                >
                  {{ entry.commandLabel }}
                </button>
                <button
                  v-if="entry.reply.resume"
                  class="btn"
                  :disabled="changedReferences"
                  @click="act('resume')"
                >
                  <RotateCcw :size="14" />{{ resumeLabel(entry.reply) }}
                </button>
                <button
                  v-if="entry.reply.canPlan"
                  class="link"
                  :title="ui('Preview my last request as an edit', '按上一条请求生成编辑预览')"
                  :disabled="changedReferences"
                  @click="act('plan')"
                >
                  {{ ui('Try as an edit', '尝试编辑') }}<ArrowUpRight :size="13" />
                </button>
                <button
                  v-for="option in entry.reply.modelAlternatives"
                  :key="option.name"
                  class="btn primary"
                  :disabled="changedReferences"
                  @click="act('advance', option.name)"
                >
                  {{ option.label }}
                </button>
                <small v-if="entry.reply.setupPlugin" class="assistant-note">
                  {{
                    ui(
                      'After setup, Studio will prepare this preview again. Nothing will be applied.',
                      '安装完成后将自动重新准备预览，不会自动应用更改。',
                    )
                  }}
                </small>
                <button
                  v-else-if="entry.reply.canAdvance"
                  class="btn primary"
                  :disabled="changedReferences"
                  @click="act('advance')"
                >
                  {{ ui('Preview next step', '预览下一步') }}<ArrowUpRight :size="14" />
                </button>
                <template v-if="entry.reply.token && entry.reply.confirm">
                  <label v-if="(entry.reply.draftBranches?.length ?? 0) > 1" class="assistant-branches">
                    {{ ui('Alternative', '备选方案') }}
                    <select
                      :value="entry.reply.draftBranches!.find((b) => b.active)?.name"
                      :disabled="changedReferences"
                      @change="act('switch', ($event.target as HTMLSelectElement).value)"
                    >
                      <option v-for="branch in entry.reply.draftBranches" :key="branch.name" :value="branch.name">
                        {{ branch.name }} · {{ branch.edits }}
                      </option>
                    </select>
                  </label>
                  <p v-if="needsAudition(entry)" class="assistant-note">
                    {{ ui('Listen to the proposed version before applying.', '应用前请先试听建议版本。') }}
                  </p>
                  <button
                    class="btn primary"
                    :disabled="changedReferences || needsAudition(entry)"
                    @click="act('confirm')"
                  >
                    <Check :size="14" />{{ entry.reply.confirm }}
                  </button>
                  <button class="link" @click="dismiss">
                    {{ ui('Dismiss', '放弃') }}
                  </button>
                </template>
                <button v-if="entry.localUndo" class="btn" @click="undoControl">
                  <RotateCcw :size="14" />{{ ui('Undo', '撤销') }}
                </button>
                <button v-else-if="entry.reply.undo" class="btn" @click="act('undo')">
                  <RotateCcw :size="14" />{{
                    entry.reply.token ? ui('Undo previous edit', '撤销上一步编辑') : ui('Undo', '撤销')
                  }}
                </button>
                <template v-for="link in entry.reply.links" :key="link.target">
                  <template v-if="entry.reply.action === 'subtitles' && subtitleFile(link)">
                    <button type="button" class="btn primary" @click="downloadSubtitles(link)">
                      <Download :size="14" />{{ link.label }}
                    </button>
                    <details class="assistant-subtitles">
                      <summary>
                        {{ ui('Select text to copy', '选择并复制文本') }} · {{ link.filename }}
                      </summary>
                      <textarea
                        readonly
                        rows="7"
                        spellcheck="false"
                        :aria-label="link.filename"
                        :value="link.text"
                        @focus="selectText"
                      />
                    </details>
                  </template>
                  <button
                    v-else-if="
                      link.target !== 'subtitle' &&
                      !(conversational(entry.reply) && link.target === 'inspector')
                    "
                    class="link"
                    @click="jump(link)"
                  >
                    {{ link.label }}<ArrowUpRight :size="13" />
                  </button>
                </template>
              </div>
              <p
                v-if="
                  entry.stale &&
                  (entry.reply.token ||
                    entry.reply.undo ||
                    entry.reply.resume ||
                    entry.reply.canAdvance ||
                    entry.commandLabel) &&
                  !entry.note
                "
                class="assistant-note"
              >
                {{
                  ui(
                    'Selection changed. Ask again to preview the current selection.',
                    '选区已改变，请重新请求预览当前选区。',
                  )
                }}
              </p>
            </template>
            <RunProgress
              v-if="entry.jobLive && entry.reply?.job"
              :state="entry.jobLive"
              :lang="lang"
              :now="now"
              :ui="ui"
            />
            <p v-if="entry.failed" role="alert" class="assistant-error">
              <CircleAlert :size="15" />{{ entry.failed }}
            </p>
            <p v-if="entry.note" class="assistant-note">{{ entry.note }}</p>
            <div
              v-if="entry === active && !busy && entry.origin && !entry.reply && (entry.failed || entry.dismissed)"
              class="assistant-recover"
            >
              <button type="button" class="btn" @click="retry(entry)">
                <RotateCcw :size="14" />{{ ui('Retry', '重试') }}
              </button>
            </div>
          </article>
          <!-- Work of this conversation that this view did not start: it keeps going and shows here. -->
          <article v-for="item in background" :key="item.run" class="assistant-message assistant-background">
            <small class="assistant-background-title">
              {{ item.title || ui('Earlier request', '之前的请求') }}
            </small>
            <template v-if="item.live">
              <ActivityLog
                v-if="views.get(item)?.items.length"
                :items="views.get(item)!.items"
                :lang="lang"
                :now="now"
                :ui="ui"
              />
              <StreamingMarkdown
                v-if="views.get(item)?.tail"
                class="assistant-prose assistant-streaming"
                :text="views.get(item)!.tail!.text"
                :streaming="views.get(item)!.tail!.streaming"
                :aria-busy="views.get(item)!.tail!.streaming"
              />
            </template>
            <template v-else>
              <ActivitySummary v-if="item.activity" :summary="item.activity" :lang="lang" :ui="ui" />
              <StreamingMarkdown
                v-if="typeof item.reply?.detail === 'string' && item.reply.detail"
                class="assistant-prose"
                :text="item.reply.detail"
              />
              <p class="assistant-note">{{ ui('Finished in the background.', '已在后台完成。') }}</p>
            </template>
          </article>
        </div>
        <Suggestions
          v-if="specific && (active?.stale || (saved && !active))"
          :items="suggestions"
          :busy="busy"
          @choose="askSelection"
        />
        <div v-if="unseen" class="assistant-jump-wrap">
          <button type="button" class="assistant-jump" @click="toLatest">
            <ArrowDown :size="13" aria-hidden="true" />{{ ui('Jump to latest', '跳到最新') }}
          </button>
        </div>
      </div>
      <footer>
        <QueuedMessages
          :items="queue"
          :can-steer="canSteer"
          :idle="!busy"
          :retargeted="retargeted"
          :unverified="unverifiedTurn"
          :ui="ui"
          @steer="steerNow"
          @send="sendQueued"
          @retarget="retargetQueued"
          @edit="(id) => { editQueued(id); focus() }"
          @remove="removeQueued"
        />
        <form
          class="assistant-composer"
          :class="{ 'attach-over': attachments.dragging }"
          @submit.prevent="submit"
        >
          <section v-if="attachments.dragging" class="assistant-drop" role="status">
            <Download :size="19" />{{ ui('Drop files to attach', '松开以添加附件') }}
          </section>
          <section
            v-if="scope.context.clip || scope.context.line"
            class="assistant-attachment"
            aria-live="polite"
          >
            <AudioLines :size="14" aria-hidden="true" />
            <span :title="scope.item"
              >{{ attachments.items.length ? ui('Target · ', '目标 · ') : '' }}{{ scope.item }}</span
            >
            <button
              type="button"
              class="ib sm"
              :aria-label="ui('Remove selection', '移除选区')"
              :title="ui('Remove selection', '移除选区')"
              @click="detachSelection"
            >
              <X :size="13" />
            </button>
          </section>
          <span
            v-else-if="scope.context.book && scope.context.enhance === 'auto'"
            class="assistant-default"
          >
            <BookOpen :size="13" />{{ ui('Whole chapter', '整章') }}
          </span>
          <section
            v-if="attachments.items.length || attachments.error"
            class="assistant-refs"
            :aria-label="ui('References', '参考资料')"
          >
            <small>{{ ui('References', '参考资料') }}</small>
            <ol aria-live="polite">
              <li v-for="(item, i) in attachments.items" :key="item.number">
                <span
                  class="reference-chip"
                  :class="{ failed: item.error }"
                  :title="item.ready?.name || item.name"
                >
                  <b>{{ i + 1 }}</b>
                  <CircleAlert v-if="item.error" :size="13" />
                  <span
                    v-else-if="!item.ready"
                    class="spin"
                    role="status"
                    :aria-label="ui('Attaching', '正在添加')"
                  />
                  <Mic v-else-if="item.ready.kind === 'voice'" :size="13" />
                  <FileText v-else-if="item.ready.kind === 'text'" :size="13" />
                  <AudioLines v-else :size="13" />
                  <span>{{ item.ready?.name || item.name }}</span>
                  <small v-if="item.ready?.duration_s">{{ item.ready.duration_s.toFixed(1) }}s</small>
                  <button
                    type="button"
                    class="ib sm"
                    :disabled="busy"
                    :aria-label="ui('Remove reference ', '移除参考资料 ') + (item.ready?.name || item.name)"
                    @click="attachments.remove(item)"
                  >
                    <X :size="13" />
                  </button>
                </span>
                <small v-if="item.error" role="alert">{{ item.error }}</small>
              </li>
            </ol>
            <small v-if="attachments.error" role="alert"
              >{{ attachments.error }}
              <button type="button" class="link" @click="attachments.error = ''">
                {{ ui('Dismiss', '关闭') }}
              </button></small
            >
          </section>
          <VoiceReferencePicker
            v-if="voiceReference.picker"
            :key="voiceReference.picker.serial"
            :ui="ui"
            :op="voiceReference.picker.op"
            :project="voiceReference.picker.project"
            @use="attachVoiceReference"
            @cancel="voiceReference.close()"
          />
          <textarea
            ref="input"
            v-model="draft"
            :readonly="switching"
            rows="2"
            :maxlength="maxMessageChars"
            :aria-label="ui('Message AI Kakapo', '发消息给 AI Kakapo')"
            :placeholder="prompt"
            @keydown="type"
          />
          <div>
            <template v-if="busy">
              <div class="assistant-pending">
                <span v-if="phase || active?.listening" class="spin" aria-hidden="true" />
                <span role="status">{{ status }}</span>
                <span
                  v-if="phase === 'ask' && guide?.model"
                  class="assistant-active-model"
                  :title="guide.model"
                  >{{ guide.model }}</span
                >
                <span role="timer" aria-live="off">{{ elapsed }}</span>
                <button v-if="job && !phase" class="link" type="button" @click="check()">
                  {{ ui('Check status', '查看进度') }}
                </button>
              </div>
              <button
                type="button"
                class="assistant-stop"
                :disabled="!canStop"
                :aria-label="stopLabel"
                :title="stopLabel"
                @click="stopRequest"
              >
                <Square :size="12" fill="currentColor" aria-hidden="true" />
              </button>
            </template>
            <template v-else>
              <AttachmentPicker
                :ui="ui"
                :context="scope.context"
                :item="scope.item"
                @files="attachments.files"
                @pin="attachments.pin"
                @voice="voiceReference.open()"
              />
              <select
                v-model="mode"
                class="assistant-mode"
                :aria-label="ui('AI Kakapo mode', 'AI Kakapo 模式')"
                :title="modeHint"
              >
                <option value="plan">{{ ui('Plan', '规划') }}</option>
                <option value="interactive">{{ ui('Interactive', '逐步确认') }}</option>
                <option value="autonomous">{{ ui('Autonomous', '自动草稿') }}</option>
              </select>
              <span>{{ ui('Shift + Enter for a new line', 'Shift + 回车换行') }}</span>
              <button
                type="submit"
                :aria-label="ui('Send message', '发送消息')"
                :disabled="invalid || attachments.blocked || !draft.trim()"
              >
                <ArrowUp :size="17" />
              </button>
            </template>
          </div>
        </form>
      </footer>
      </template>
    </aside>
  </Teleport>
</template>

<style scoped>
.action-launch {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  gap: 5px;
  padding: 5px 8px;
  border: 0;
  border-radius: 8px;
  font: 500 12px var(--font);
  color: var(--accent-text);
  background: var(--sel);
}
@media (max-width: 1470px) {
  .action-launch span { display: none; }
}
.action-launch:hover {
  background: var(--sel-edge);
}
.assistant-subtitles {
  width: 100%;
  min-width: 0;
  font-size: 12px;
  color: var(--label2);
}
.assistant-subtitles summary {
  cursor: pointer;
  overflow-wrap: anywhere;
}
.assistant-subtitles textarea {
  display: block;
  width: 100%;
  margin-top: 8px;
  padding: 8px;
  box-sizing: border-box;
  resize: vertical;
  border: 1px solid var(--separator);
  border-radius: 8px;
  color: var(--label);
  background: var(--fill);
  font:
    12px/1.5 ui-monospace,
    monospace;
}
</style>
