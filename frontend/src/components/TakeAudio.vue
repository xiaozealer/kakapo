<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Pause, Play } from '@lucide/vue'
import { lang, tr } from '../api/shared'
import { waveform } from './waveform'
import { seconds } from './audioTime'

declare function evPeaks(url: string): Promise<Float32Array | null>

const props = withDefaults(
  defineProps<{
    url: string
    label: string
    caption?: string
    badge?: string
    accent?: boolean
    normalize?: boolean
    streaming?: boolean
  }>(),
  { normalize: true },
)
const emit = defineEmits<{ play: [audio: HTMLAudioElement]; playing: [] }>()
const audio = ref<HTMLAudioElement>()
const duration = ref(0)
const elapsed = ref(0)
const playing = ref(false)
const failure = ref(false)
const bars = ref('')
const progress = computed(() => (duration.value ? Math.min(1, elapsed.value / duration.value) : 0))
const time = (v: number) => (duration.value >= 60 ? seconds(v) : tr('{n} s', { n: v.toFixed(1) }))
let frame = 0
function track() {
  const el = audio.value
  if (!el) return
  elapsed.value = el.currentTime
  if (playing.value) frame = requestAnimationFrame(track)
}
function start() {
  if (!audio.value || audio.value.paused) return
  failure.value = false
  emit('play', audio.value)
  playing.value = true
  cancelAnimationFrame(frame)
  track()
}
function stopped() {
  cancelAnimationFrame(frame)
  playing.value = false
  const el = audio.value
  if (el) elapsed.value = el.ended ? 0 : el.currentTime
}
function pause() {
  audio.value?.pause()
  stopped()
}
// A chapter can be repositioned before WebKit has probed its WAV header.
// Position every comparison take together without starting playback.
let pending: number | undefined
function position(at: number) {
  pause()
  pending = Math.max(0, at)
  align()
}
function align() {
  const el = audio.value
  if (pending === undefined || !el?.readyState || !duration.value) return
  el.currentTime = elapsed.value = Math.min(pending, Math.max(0, duration.value - 0.01))
  pending = undefined
}
function seek(at?: number) {
  const el = audio.value
  if (!el) return
  if (at != null) el.currentTime = Math.max(0, at)
  el.play().catch((error) => {
    if (error.name !== 'AbortError' && audio.value === el) failure.value = true
  })
}
function scrub(event: Event) {
  const el = audio.value
  if (el) el.currentTime = elapsed.value = (event.target as HTMLInputElement).valueAsNumber
}
function ready() {
  const d = audio.value?.duration
  duration.value = d && Number.isFinite(d) ? d : 0
  align()
}
watch(
  () => props.url,
  () => {
    pause()
    pending = undefined
    duration.value = elapsed.value = 0
    failure.value = false
    bars.value = ''
  },
)
watch(
  () => [duration.value, props.normalize],
  async (_, __, cleanup) => {
    // Avoid decoding an entire long recording solely to draw its scrubber.
    if (props.streaming || !duration.value || duration.value > 120) return
    let active = true
    cleanup(() => {
      active = false
    })
    const peaks = await evPeaks(props.url)
    if (active && peaks) bars.value = waveform(peaks, props.normalize)
  },
)
onBeforeUnmount(pause)
defineExpose({ pause, seek, position })
</script>

<template>
  <div class="take-audio" :class="{ accent, playing }">
    <audio
      :key="url"
      ref="audio"
      :aria-label="label"
      :src="url"
      preload="metadata"
      @loadedmetadata="ready"
      @durationchange="ready"
      @play="start"
      @playing="emit('playing')"
      @pause="stopped"
      @ended="stopped"
      @error="failure = true"
    />
    <button
      class="toggle"
      :aria-label="(playing ? tr('Pause') : tr('Play')) + ' · ' + label"
      @click="playing ? pause() : seek()"
    >
      <span class="round"
        ><Pause v-if="playing" :size="12" fill="currentColor" /><Play v-else :size="12" fill="currentColor"
      /></span>
      <strong>{{ label }}</strong><span v-if="badge" class="badge">{{ badge }}</span>
    </button>
    <div class="scrubber">
      <svg v-if="bars" viewBox="0 0 288 40" preserveAspectRatio="none" aria-hidden="true">
        <path :d="bars" stroke="currentColor" stroke-width="1.9" />
      </svg>
      <span v-else class="plain"></span>
      <span
        v-if="elapsed > 0 && elapsed < duration"
        class="position"
        :style="{ left: progress * 100 + '%' }"
      ></span>
      <input
        v-if="duration"
        type="range"
        :aria-label="(lang() === 'zh' ? '定位播放' : 'Seek') + ' · ' + label"
        min="0"
        :max="duration"
        step=".01"
        :value="elapsed"
        :aria-valuetext="time(elapsed)"
        @input="scrub"
      />
    </div>
    <div class="description">
      <span>{{ caption }}</span><span v-if="duration"
        >{{ playing || (elapsed > 0 && elapsed < duration) ? time(elapsed) + ' / ' : ''
        }}{{ time(duration) }}</span
      >
    </div>
    <div v-if="failure" class="error" role="alert">
      {{ tr('This recording could not be played: its file is missing or unreadable') }}
    </div>
  </div>
</template>
<style scoped>
.take-audio {
  background: var(--win);
  min-width: 0;
  border: 1px solid var(--sep);
  border-radius: 10px;
  padding: 11px 12px;
  display: grid;
  gap: 7px;
  color: var(--label);
}
.take-audio.playing {
  background: var(--sel);
}
.toggle,
.description {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  min-width: 0;
}
.toggle {
  border: 0;
  background: none;
  padding: 0;
  text-align: left;
  overflow-wrap: anywhere;
}
.toggle strong {
  font-weight: 600;
}
.round {
  width: 27px;
  height: 27px;
  background: var(--side);
  border-radius: 50%;
  display: grid;
  place-items: center;
  flex: none;
}
.toggle:hover .round,
.playing .round {
  background: var(--accent);
  color: var(--on-accent);
}
.badge {
  margin-left: auto;
  color: var(--accent-text);
  background: var(--sel);
  border-radius: 6px;
  padding: 3px 6px;
  font-size: 11px;
  font-weight: 550;
}
.description {
  font-size: 12px;
  line-height: 1.35;
  color: var(--label2);
  flex-wrap: wrap;
  justify-content: space-between;
  overflow-wrap: anywhere;
}
.description span + span {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.scrubber {
  position: relative;
  height: 36px;
  color: var(--label2);
}
.accent .scrubber,
.playing .scrubber {
  color: var(--accent-text);
}
.scrubber:focus-within {
  box-shadow: var(--ring);
  border-radius: 4px;
}
.scrubber input,
.scrubber svg {
  width: 100%;
  height: 100%;
  position: absolute;
  inset: 0;
}
.scrubber input {
  margin: 0;
  opacity: 0;
  cursor: ew-resize;
}
.plain {
  position: absolute;
  inset: 50% 0 auto;
  height: 2px;
  background: var(--sep);
}
.position {
  position: absolute;
  inset-block: 0;
  width: 2px;
  background: var(--label);
  box-shadow: 0 0 0 1px var(--win);
}
.error {
  font-size: 12px;
  color: var(--red);
}
@media (pointer: coarse) {
  .toggle,
  .scrubber {
    min-height: 44px;
  }
}
</style>
