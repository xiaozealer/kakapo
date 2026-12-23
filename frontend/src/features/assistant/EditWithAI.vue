<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { ArrowUp, Sparkles, X } from '@lucide/vue'
import { useStudio } from '../../stores/studio'
import { readScope, type Scope } from './scope'
import { activeSpan, selectSpan, startRange, validSpan, wave, waveRange } from './waveRange'

const props = defineProps<{ busy: boolean; scope: Scope }>()
const emit = defineEmits<{ send: [message: string, stamp: string] }>()
const studio = useStudio()
const ui = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
const target = shallowRef<Scope>()
const panel = ref<HTMLElement>()
const input = ref<HTMLTextAreaElement>()
const message = ref('')
const duration = ref(0),
  start = ref(0),
  end = ref(0)
const partial = ref(false)
const issue = ref(false)
const invalid = computed(
  () => partial.value && !validSpan({ rangeStart: start.value, rangeEnd: end.value }, duration.value),
)
const stale = computed(() => issue.value || target.value?.stamp !== props.scope.stamp)
const visible = computed(() => target.value?.context.clip || target.value?.context.line)
const hint = computed(() =>
  partial.value
    ? ui('Fade out just this range…', '仅在此范围淡出…')
    : duration.value
      ? ui('Describe the change to this clip…', '描述想对该片段做的调整…')
      : ui('Try “Make this performance sound relieved”…', '例如“这句换成温柔一点的语气”…'),
)
let origin: HTMLElement | undefined
let x = 0,
  y = 0
let abortGesture: (() => void) | undefined
function place() {
  const box = panel.value
  if (!box?.matches(':popover-open')) return
  box.style.left = Math.max(8, Math.min(innerWidth - box.offsetWidth - 8, x + 6)) + 'px'
  const below = y + 10
  box.style.top =
    Math.max(
      8,
      below + box.offsetHeight < innerHeight - 8
        ? below
        : Math.min(innerHeight - box.offsetHeight - 8, y - box.offsetHeight - 10),
    ) + 'px'
}
function close() {
  panel.value?.hidePopover()
  if (origin?.isConnected) origin.focus({ preventScroll: true })
}
async function edit(event: Event) {
  if (!(event instanceof CustomEvent) || document.querySelector('dialog[open]')) return
  const detail = event.detail
  const source = readScope('auto')
  const { project, clip, line } = source.context
  if (
    !detail ||
    source.locked ||
    (!clip && !line) ||
    project !== detail.project ||
    clip !== detail.clip ||
    line !== detail.line
  )
    return
  if (target.value?.stamp !== source.stamp) message.value = ''
  target.value = source
  issue.value = false
  const span = clip && activeSpan()
  const item = clip ? wave(clip) : undefined
  duration.value = item?.duration ?? 0
  partial.value = !!span
  start.value = span ? span.rangeStart : 0
  end.value = span ? span.rangeEnd : duration.value
  origin =
    (clip
      ? document.querySelector<HTMLElement>('.pj-clip.on[data-cid]')
      : document.getElementById('ln' + (line! - 1))) ?? undefined
  x = detail.x
  y = detail.y
  await nextTick()
  if (!panel.value || document.querySelector('dialog[open]')) return
  panel.value.showPopover()
  place()
  input.value?.focus({ preventScroll: true })
}
function mode(range: boolean) {
  partial.value = range
  nextTick(place)
}
function submit() {
  const text = message.value.trim()
  if (!text || props.busy || invalid.value || stale.value || document.querySelector('dialog[open]')) return
  if (
    target.value?.stamp !== readScope('auto').stamp ||
    !selectSpan(partial.value ? { rangeStart: start.value, rangeEnd: end.value } : undefined)
  ) {
    issue.value = true
    return
  }
  const confirmed = readScope('auto')
  message.value = ''
  panel.value?.hidePopover()
  emit('send', text, confirmed.stamp)
}
function type(e: KeyboardEvent) {
  if (e.isComposing || e.keyCode === 229) return
  if (e.key === 'Escape') {
    e.preventDefault()
    close()
  }
  if (e.target === input.value && e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    submit()
  }
}
function surface(target: EventTarget | null) {
  if (
    !(target instanceof Element) ||
    document.querySelector('dialog[open]') ||
    target.closest('input,textarea,select,button,a')
  )
    return
  return target.closest<HTMLElement>('#pjtl .pj-clip, #abbody .pj-clip, #lines .ln')
}
function context(el: HTMLElement, clientX: number, clientY: number) {
  el.dispatchEvent(
    new MouseEvent('contextmenu', { button: 2, bubbles: true, cancelable: true, clientX, clientY }),
  )
}
function pointer(e: PointerEvent) {
  const el = surface(e.target)
  if (!el || e.button !== 0) return
  // A control-click can arrive as a plain primary press in embedded WebKit.
  // A following native contextmenu simply replaces this same menu.
  if (e.ctrlKey && /Mac/.test(navigator.platform)) {
    e.preventDefault()
    e.stopPropagation()
    context(el, e.clientX, e.clientY)
    return
  }
  if (e.shiftKey && el.dataset.cid) {
    abortGesture = startRange(e, el)
    return
  }
  if (waveRange.value) selectSpan()
}
function keyboard(e: KeyboardEvent) {
  const el = surface(e.target)
  if (!el || e.isComposing || e.repeat) return
  if (e.key === 'Escape' && activeSpan()) {
    e.preventDefault()
    e.stopPropagation()
    selectSpan()
    return
  }
  if (e.key === 'ContextMenu' || (e.key === 'F10' && e.shiftKey)) {
    e.preventDefault()
    e.stopPropagation()
    const b = el.getBoundingClientRect()
    context(el, b.left + 10, b.top + 12)
  }
}
onMounted(() => {
  window.addEventListener('studio:edit', edit)
  document.addEventListener('pointerdown', pointer, true)
  document.addEventListener('keydown', keyboard, true)
  window.addEventListener('resize', place)
})
onBeforeUnmount(() => {
  abortGesture?.()
  window.removeEventListener('studio:edit', edit)
  document.removeEventListener('pointerdown', pointer, true)
  document.removeEventListener('keydown', keyboard, true)
  window.removeEventListener('resize', place)
})
</script>

<template>
  <Teleport to="body">
    <form
      id="edit-with-ai"
      ref="panel"
      popover="auto"
      role="dialog"
      aria-labelledby="edit-title"
      @keydown.stop="type"
      @submit.prevent="submit"
    >
      <template v-if="visible && target">
        <header>
          <Sparkles :size="16" />
          <strong id="edit-title">{{ ui('Edit with AI', '智能编辑') }}</strong>
          <button type="button" class="ib" :aria-label="ui('Close', '关闭')" @click="close">
            <X :size="15" />
          </button>
        </header>
        <p class="target" :title="target.parent + ' · ' + target.item">
          {{ target.parent }} · <b>{{ target.item }}</b>
        </p>
        <div v-if="duration" class="mode" role="group" :aria-label="ui('Edit scope', '编辑范围')">
          <button type="button" :aria-pressed="!partial" @click="mode(false)">
            {{ ui('Whole clip', '整个片段') }}
          </button>
          <button type="button" :aria-pressed="partial" @click="mode(true)">
            {{ ui('Time range', '时间范围') }}
          </button>
        </div>
        <div v-if="partial" class="bounds">
          <label
            >{{ ui('From', '从')
            }}<input type="number" min="0" :max="duration" step="any" v-model.number="start" required
          /></label>
          <label
            >{{ ui('To', '至')
            }}<input type="number" min="0" :max="duration" step="any" v-model.number="end" required
          /></label>
          {{ ui('s', '秒') }}
        </div>
        <div class="request">
          <textarea
            ref="input"
            rows="2"
            v-model="message"
            :placeholder="hint"
            :aria-label="ui('Edit request', '编辑要求')"
          />
          <button
            :disabled="!message.trim() || stale || invalid || busy"
            :aria-label="ui('Send to AI Kakapo', '发送给 AI Kakapo')"
          >
            <ArrowUp :size="16" />
          </button>
        </div>
        <p v-if="stale" role="alert">
          {{ ui('Selection changed. Open the menu again.', '选区已变更，请重新打开菜单。') }}
        </p>
        <p v-else-if="invalid" role="alert">
          {{
            ui(
              'Select at least 10 ms within 0–' + duration.toFixed(3) + ' s.',
              '请在 0 到 ' + duration.toFixed(3) + ' 秒内选择至少 10 毫秒。',
            )
          }}
        </p>
        <p v-else-if="busy" role="status">
          {{ ui('Wait for the current assistant request to finish.', '请等当前助手请求完成。') }}
        </p>
        <p v-else>
          {{
            partial
              ? ui('Seconds from the left edge of the clip.', '从片段左侧起算的秒数。')
              : duration
                ? ui('Shift-drag on a waveform to select time.', '按住 Shift 拖动波形，选取时间范围。')
                : ui('Only this line. Review changes before applying.', '只修改本句，确认后再应用。')
          }}
        </p>
      </template>
    </form>
  </Teleport>
</template>
<style scoped>
#edit-with-ai {
  margin: 0;
  inset: auto;
  position: fixed;
  width: min(350px, calc(100vw - 16px));
  max-height: calc(100dvh - 16px);
  padding: 12px;
  box-sizing: border-box;
  background: var(--win);
  color: var(--label);
  border: 1px solid var(--sep);
  border-radius: 15px;
  box-shadow: 0 6px 30px #0002;
  overflow: auto;
}
#edit-with-ai:popover-open {
  display: grid;
  gap: 8px;
}
header,
.mode,
.bounds,
label,
.request {
  display: flex;
  align-items: center;
  gap: 6px;
}
header {
  font-size: 13px;
}
header > svg {
  color: var(--accent-text);
}
header button {
  margin-left: auto;
}
p {
  margin: 0;
  font-size: 11px;
  line-height: 1.4;
  color: var(--label2);
  overflow-wrap: anywhere;
}
.target {
  font-size: 12px;
  max-height: 58px;
  overflow: auto;
}
b {
  color: var(--label);
  font-weight: 550;
}
.mode {
  border-radius: 8px;
  background: var(--fill);
  padding: 3px;
}
.mode button {
  background: transparent;
  color: var(--label2);
  border: 0;
  padding: 5px;
  border-radius: 6px;
  flex: 1;
  font-size: 12px;
}
.mode button[aria-pressed='true'] {
  background: var(--win);
  color: var(--label);
  box-shadow: 0 1px 4px #0001;
}
.bounds {
  font-size: 12px;
  justify-content: space-between;
  color: var(--label2);
}
label,
input {
  min-width: 0;
}
input {
  width: 100%;
  padding: 5px;
  border: 1px solid var(--sep);
  background: var(--win);
  color: var(--label);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  border-radius: 6px;
}
.request {
  align-items: end;
  background: var(--fill);
  border-radius: 10px;
  padding: 7px 8px;
}
.request:focus-within {
  box-shadow: var(--ring);
}
textarea {
  flex: 1;
  min-width: 0;
  font-size: 13px;
  line-height: 1.5;
  border: none;
  background: none;
  color: var(--label);
  resize: none;
  outline: 0;
  box-shadow: none;
}
textarea:focus {
  outline: none;
  box-shadow: none;
}
.request button {
  background: var(--accent);
  display: grid;
  place-items: center;
  color: white;
  border-radius: 50%;
  width: 26px;
  height: 26px;
  flex: none;
  border: none;
}
.request button:disabled {
  opacity: 0.4;
}
[role='alert'] {
  color: var(--red);
}
</style>
