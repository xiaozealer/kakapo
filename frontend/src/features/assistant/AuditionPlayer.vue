<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ChevronLeft, ChevronRight } from '@lucide/vue'
import TakeAudio from '../../components/TakeAudio.vue'
import ResultList from './ResultList.vue'
import { useStudio } from '../../stores/studio'
import { seconds } from '../../components/audioTime'
import { localAudio, type AudioTake, type Reply } from './protocol'

const props = defineProps<{
  reply: Reply
  active: boolean
  load: (index: number, signal: AbortSignal) => Promise<AudioTake[]>
}>()
const emit = defineEmits<{ play: [audio: HTMLAudioElement]; playing: [url: string] }>()
const studio = useStudio()
const ui = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
const chapter = (n: number) => ui('Chapter ' + n, '第 ' + n + ' 章')
const menu = computed(() => props.reply.auditions)
const selected = ref(menu.value?.selected ?? 0)
const cue = ref(-1)
const players = ref<InstanceType<typeof TakeAudio>[]>([])
const loaded = shallowRef<AudioTake[]>()
// A long list of saved recordings (e.g. chapter review) only needs one
// player. Keep all comparison slots together for approvals and A/B.
const recordings = computed(() => {
  const items = props.reply.audio
  return !menu.value && !props.reply.token && items && items.length > 3 ? items : undefined
})
const audio = computed(() =>
  recordings.value ? [recordings.value[selected.value]] : (loaded.value ?? props.reply.audio),
)
const loading = ref(false)
const failure = ref('')
const mix = computed(() => (menu.value?.kind === 'mix' ? menu.value.items[selected.value] : undefined))
const markers = computed(
  () =>
    mix.value?.cues.flatMap((item, index) =>
      item.change ? [{ index, at: item.at, label: item.change, group: item.group }] : [],
    ) ?? [],
)
const highlighted = computed(() => {
  const group = mix.value?.cues[cue.value]?.group
  return markers.value.findIndex((m) => (group === undefined ? m.index === cue.value : m.group === group))
})
const sample = computed(() => {
  const item = mix.value
  if (!item?.sample || loaded.value) return
  if (item.sample.start > 0 || item.sample.end < item.duration - 0.001) return item.sample
})
const changes = computed(() =>
  menu.value?.kind === 'mix' ? menu.value.items.reduce((total, item) => total + item.changes, 0) : 0,
)
const count = computed(() => menu.value?.items.length ?? 0)
const line = computed(() => menu.value?.kind === 'line')
const summary = computed(() => {
  if (line.value)
    return ui(
      'Recorded line ' + (selected.value + 1) + ' of ' + count.value,
      '录音 ' + (selected.value + 1) + ' / ' + count.value,
    )
  const n = changes.value
  const scope =
    count.value === 1 && mix.value
      ? chapter(mix.value.chapter)
      : ui(count.value + ' chapters', count.value + ' 章')
  return scope + ' · ' + ui(n === 1 ? '1 change' : n + ' changes', n + ' 处改动')
})
const current = computed(() => (mix.value ? cue.value : selected.value))
const last = computed(
  () => (recordings.value?.length ?? (line.value ? count.value : (mix.value?.cues.length ?? 0))) - 1,
)
const unavailable = computed(() => ui('Preview unavailable', '无法试听'))
let controller: AbortController | undefined

// Browsing the proposal never changes the editor selection, turn or approval token.
async function load(index: number) {
  if (loading.value || !props.active) return false
  controller = new AbortController()
  const { signal } = controller
  loading.value = true
  failure.value = ''
  for (const player of players.value) player.pause()
  try {
    const next = await props.load(index, signal)
    if (signal.aborted || !props.active) return false
    if (!next.length || next.some((take) => !localAudio(take.url))) throw new Error(unavailable.value)
    selected.value = index
    loaded.value = next
    cue.value = -1
    await nextTick()
    return !signal.aborted && props.active
  } catch (error) {
    if (!signal.aborted) failure.value = error instanceof Error ? error.message : unavailable.value
    return false
  } finally {
    loading.value = false
    controller = undefined
  }
}
function option(event: Event, previous: number) {
  const el = event.target as HTMLSelectElement
  const index = Number(el.value)
  // Restore the original choice until the server has prepared the new audio.
  el.value = String(previous)
  return index
}
async function choose(index: number) {
  if (recordings.value) {
    selected.value = index
    return
  }
  if (line.value) return load(index)
  if (!mix.value || loading.value || !props.active) return
  if (sample.value && !(await load(selected.value))) return
  cue.value = index
  const at = mix.value.cues[index]?.at ?? 0
  for (const player of players.value) player.position(at - 0.6)
}
function played(i: number, take: AudioTake) {
  // A full template mix occupies the same comparison slot as its short excerpt.
  const original = props.reply.audio?.[i]
  emit('playing', mix.value && loaded.value && original?.label === take.label ? original.url : take.url)
}
watch(
  () => props.active,
  (active) => {
    if (!active) controller?.abort()
  },
)
onBeforeUnmount(() => controller?.abort())
</script>

<template>
  <div class="assistant-audio">
    <div v-if="(menu && active) || recordings" class="audition-browser" :aria-busy="loading">
      <div v-if="menu" class="audition-heading">
        <strong>{{ summary }}</strong>
        <span v-if="loading" role="status">{{ ui('Preparing audio…', '正在准备音频…') }}</span>
        <span v-else-if="mix && !sample"
          >{{ ui('Full chapter', '全章') }} · {{ seconds(mix.duration) }}</span
        >
      </div>
      <select
        v-if="menu?.kind === 'mix' && count > 1"
        :disabled="loading"
        :aria-label="ui('Preview chapter', '试听章节')"
        :value="selected"
        @change="load(option($event, selected))"
      >
        <option v-for="(item, i) in menu.items" :key="item.chapter" :value="i">
          {{ chapter(item.chapter) }} · {{ seconds(item.duration) }} ·
          {{ ui(item.changes === 1 ? '1 change' : item.changes + ' changes', item.changes + ' 处改动') }}
        </option>
      </select>
      <div v-if="mix && sample" class="audition-heading">
        <span>{{ ui('Sample', '片段') }} · {{ seconds(sample.start) }}–{{ seconds(sample.end) }}</span>
        <button class="link" :disabled="loading" @click="load(selected)">
          {{ ui('Full chapter', '试听全章') }} · {{ seconds(mix.duration) }}
        </button>
      </div>
      <ResultList
        v-if="markers.length > 1"
        :key="selected"
        :items="markers"
        :current="highlighted"
        :size="6"
        v-slot="{ rows }"
      >
        <div class="audition-changes" role="group" :aria-label="ui('Proposed changes', '提议的改动')">
          <button
            v-for="marker in rows"
            :key="marker.index"
            :disabled="loading"
            :aria-current="markers[highlighted] === marker ? 'true' : undefined"
            @click="choose(marker.index)"
          >
            <span>{{ seconds(marker.at, 2) }}</span><strong>{{ marker.label }}</strong>
          </button>
        </div>
      </ResultList>
      <div v-if="last >= 0" class="audition-nav">
        <button
          class="btn"
          :disabled="loading || current <= (mix ? -1 : 0)"
          @click="choose(current - 1)"
          :aria-label="
            recordings
              ? ui('Previous recording', '上一条录音')
              : line
                ? ui('Previous line', '上一行')
                : ui('Previous cue', '上一个提示点')
          "
        >
          <ChevronLeft :size="15" />
        </button>
        <select
          v-if="recordings"
          :aria-label="ui('Choose recording', '选择录音')"
          :value="selected"
          @change="choose(option($event, selected))"
        >
          <option v-for="(item, i) in recordings" :key="i" :value="i">
            {{ i + 1 }}/{{ recordings.length }} · {{ item.label }}
          </option>
        </select>
        <select
          v-else-if="menu?.kind === 'line'"
          :disabled="loading"
          :value="selected"
          @change="choose(option($event, selected))"
          :aria-label="ui('Preview line', '试听台词')"
        >
          <option v-for="(item, i) in menu.items" :key="i" :value="i">
            {{ chapter(item.chapter) }} · {{ ui('Line ' + item.line, '第 ' + item.line + ' 行') }} ·
            {{ item.label }}
          </option>
        </select>
        <select
          v-else-if="mix"
          :disabled="loading"
          :value="cue"
          :aria-label="ui('Jump to cue', '跳转到提示点')"
          @change="choose(option($event, cue))"
        >
          <option :value="-1">
            {{ sample ? ui('Jump to cue', '跳转到提示点') : ui('From start', '从头开始') }} ·
            {{ ui(last ? last + 1 + ' cue points' : '1 cue point', last + 1 + ' 个提示点') }}
          </option>
          <option v-for="(item, i) in mix.cues" :key="i" :value="i">
            {{ i + 1 }}/{{ last + 1 }} · {{ seconds(item.at, 2) }} · {{ item.label }}
          </option>
        </select>
        <button
          class="btn"
          :disabled="loading || current >= last"
          @click="choose(current + 1)"
          :aria-label="
            recordings
              ? ui('Next recording', '下一条录音')
              : line
                ? ui('Next line', '下一行')
                : ui('Next cue', '下一个提示点')
          "
        >
          <ChevronRight :size="15" />
        </button>
      </div>
      <small v-if="menu">{{
        ui('Apply includes all proposed changes.', '应用会包含本次提议的全部改动。')
      }}</small>
      <p v-if="failure" role="alert" class="assistant-error">{{ failure }}</p>
    </div>
    <template v-for="(take, i) in audio" :key="take.url + take.label">
      <TakeAudio
        v-if="localAudio(take.url)"
        ref="players"
        :url="take.url"
        :label="take.label"
        :normalize="false"
        :streaming="!!mix && !!loaded"
        @play="emit('play', $event)"
        @playing="played(i, take)"
      />
      <p v-else class="warn">{{ unavailable }}</p>
    </template>
  </div>
</template>

<style scoped>
.audition-browser {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  min-width: 0;
  gap: 7px;
  padding: 9px 0 4px;
  font-size: 12px;
  color: var(--label2);
  font-variant-numeric: tabular-nums;
}
.audition-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 3px 6px;
}
.audition-heading strong {
  font-weight: 600;
  color: var(--label);
}
.audition-changes {
  overflow: hidden;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  background: var(--win);
  border: 1px solid var(--sep);
  border-radius: 9px;
}
.audition-changes button {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  align-items: baseline;
  gap: 10px;
  color: var(--accent-text);
  background: none;
  padding: 5px 9px;
  font: inherit;
  text-align: start;
  border: 0;
}
.audition-changes button + button {
  border-top: 1px solid var(--sep);
}
.audition-changes button:is(:hover, [aria-current]) {
  background: var(--sel);
}
.audition-changes strong {
  color: var(--label);
  font-weight: 500;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.audition-nav {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  gap: 5px;
}
.audition-nav .btn {
  padding: 5px;
}
.audition-browser select {
  width: 100%;
  min-width: 0;
  text-overflow: ellipsis;
  font: inherit;
  color: var(--label);
}
.audition-browser small {
  font-size: 11.5px;
}
</style>
