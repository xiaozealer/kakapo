<script setup lang="ts">
// Messages typed while the assistant works. Each waits for the next turn, or goes to the running turn with
// "Send now". Queued, sending, uncertain and returned messages look different; received ones move into the chat.
// A message is only sent for what it was typed about: when the panel shows something else, it waits and says so,
// and only the user can send it to the current selection instead (queue.ts).
import { ArrowUp, Pencil, X } from '@lucide/vue'
import { inFlight, type Queued } from './queue'

const props = defineProps<{
  items: Queued[]
  /** A turn is running and can take a message now. */
  canSteer: boolean
  /** Nothing is running: a queued message can be sent as a new turn. */
  idle: boolean
  /** Ids of messages typed about another target than the one shown now. */
  retargeted?: string[]
  /** The last turn's outcome could not be verified: nothing is sent by itself until the user checks. */
  unverified?: boolean
  ui: (en: string, zh: string) => string
}>()
defineEmits<{
  steer: [id: string]
  send: [id: string]
  retarget: [id: string]
  edit: [id: string]
  remove: [id: string]
}>()

const held = (item: Queued) => !!props.retargeted?.includes(item.id)
const target = (item: Queued) => {
  const scope = item.about?.scope as { item?: unknown } | undefined
  return typeof scope?.item === 'string' && scope.item ? scope.item : ''
}

function state(item: Queued) {
  const ui = props.ui
  if (item.status === 'sending') return ui('Sending…', '正在发送…')
  if (item.status === 'sent')
    return ui('Sent · waiting for the assistant to read it', '已发送 · 等待助手读取')
  if (item.status === 'uncertain')
    return ui('Delivery not confirmed · it may have reached the assistant', '未确认送达 · 助手可能已收到')
  if (held(item)) {
    const was = target(item)
    return was
      ? ui(`Written for ${was} · the selection changed`, `针对「${was}」· 选区已改变`)
      : ui('Written for another selection · it changed', '针对其他选区 · 选区已改变')
  }
  if (item.status === 'returned') return ui('Not read · back in the queue', '未被读取 · 已放回队列')
  if (props.idle && props.unverified)
    return ui('Waiting · check the last action’s result first', '等待中 · 请先检查上一操作的结果')
  return props.idle
    ? ui('Queued · not sent', '排队中 · 尚未发送')
    : ui('Queued · sends when this turn finishes', '排队中 · 本轮结束后发送')
}
</script>

<template>
  <section v-if="items.length" class="assistant-queue" :aria-label="ui('Queued messages', '排队的消息')">
    <ol aria-live="polite">
      <li
        v-for="item in items"
        :key="item.id"
        class="assistant-queued"
        :class="[item.status, { held: held(item) }]"
      >
        <span class="assistant-queued-text" :title="item.text">{{ item.text }}</span>
        <small class="assistant-queued-state">{{ state(item) }}</small>
        <span v-if="!inFlight(item)" class="assistant-queued-actions">
          <button v-if="held(item)" type="button" class="link" @click="$emit('retarget', item.id)">
            {{ ui('Use current selection', '改用当前选区') }}
          </button>
          <button
            v-else-if="canSteer && item.status !== 'uncertain'"
            type="button"
            class="link"
            @click="$emit('steer', item.id)"
          >
            {{ ui('Send now', '立即发送') }}
          </button>
          <button
            v-else-if="idle"
            type="button"
            class="ib sm"
            :aria-label="
              item.status === 'uncertain'
                ? ui('Send again as a new message', '作为新消息再次发送')
                : ui('Send queued message', '发送排队的消息')
            "
            :title="item.status === 'uncertain' ? ui('Send again', '再次发送') : ui('Send', '发送')"
            @click="$emit('send', item.id)"
          >
            <ArrowUp :size="13" />
          </button>
          <button
            type="button"
            class="ib sm"
            :aria-label="ui('Edit queued message', '编辑排队的消息')"
            :title="ui('Edit', '编辑')"
            @click="$emit('edit', item.id)"
          >
            <Pencil :size="13" />
          </button>
          <button
            type="button"
            class="ib sm"
            :aria-label="ui('Remove queued message', '移除排队的消息')"
            :title="ui('Remove', '移除')"
            @click="$emit('remove', item.id)"
          >
            <X :size="13" />
          </button>
        </span>
      </li>
    </ol>
  </section>
</template>
