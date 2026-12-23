<script lang="ts">
// Context playback uses a detached Audio element. Keep only one queue active
// even when the inbox, sidebar and comparison dialog are mounted together.
let stopActive: (() => void) | undefined
export function stopContext() {
  stopActive?.()
}
</script>
<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { CirclePlay, Square } from '@lucide/vue'
import { type Neighbors, ui } from './review'
import { tr } from '../../api/shared'

// Only audition saved, directly adjacent speech. Never invoke Play All here:
// it can generate unfinished lines and advance the chapter's active selection.
const props = defineProps<{ neighbors: Neighbors; url: string; label?: string }>()
const emit = defineEmits<{ play: [] }>()
const playing = ref(false)
const failed = ref(false)
let current: HTMLAudioElement | undefined
function stop() {
  if (stopActive === stop) stopActive = undefined
  document.removeEventListener('play', stop, true)
  if (current) {
    current.onended = null
    current.pause()
    current = undefined
  }
  playing.value = false
}
function play() {
  if (playing.value) {
    stop()
    return
  }
  stopContext()
  emit('play')
  stopActive = stop
  document.addEventListener('play', stop, true)
  const queue = [props.neighbors.before, props.url, props.neighbors.after].filter((v): v is string => !!v)
  const player = (current = new Audio())
  failed.value = false
  playing.value = true
  function next() {
    const url = queue.shift()
    if (player !== current) return
    if (!url) {
      stop()
      return
    }
    player.src = url
    player.play().catch(() => {
      if (current === player) {
        stop()
        failed.value = true
      }
    })
  }
  player.onended = next
  next()
}
watch([() => props.url, () => props.neighbors.before, () => props.neighbors.after], stop)
onBeforeUnmount(stop)
defineExpose({ stop })
</script>
<template>
  <button v-if="neighbors.before || neighbors.after" class="context" @click="play">
    <Square v-if="playing" :size="14" fill="currentColor" aria-hidden="true" />
    <CirclePlay v-else :size="16" aria-hidden="true" />
    {{ playing ? tr('Stop') : ui('Listen in context', '连同相邻句试听') }}{{ label ? ' · ' + label : '' }}
  </button>
  <p v-if="failed" role="alert">
    {{ tr('This recording could not be played: its file is missing or unreadable') }}
  </p>
</template>
<style scoped>
.context {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 4px;
  min-height: 30px;
  background: none;
  border: none;
  border-radius: 6px;
  font-size: 12px;
  color: var(--label);
}
.context:hover {
  background: var(--hover);
}
.context svg {
  color: var(--accent-text);
}
[role='alert'] {
  font-size: 12px;
  color: var(--red);
}
</style>
