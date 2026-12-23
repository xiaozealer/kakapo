<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { ArrowUpRight, AudioLines, Download, Headphones, Music2, Volume2, VolumeX } from '@lucide/vue'
import TrackLevel from '../timeline/TrackLevel.vue'
import { useStudio } from '../../stores/studio'
import type { ChapterReview } from '../chapters/chapterReview'
import { production, strip } from './workspace'
import { finding } from './inbox'
import { rateLabel } from './pace'
const studio = useStudio()
const ui = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
const props = defineProps<{ source?: ChapterReview }>()
defineEmits<{ script: [index: number] }>()
const line = computed(() => studio.chapter.rows[studio.selected])
const audio = ref<HTMLAudioElement>(),
  rate = ref(1)
const tracks = computed(() => (strip.value.scored ? production.tracks() : []))
const cues = computed(() => (strip.value.scored ? production.cues() : []))
const src = computed(() => props.source?.lines[studio.selected]?.url)
const pace = computed(() => {
  const s = props.source,
    l = s?.lines[studio.selected]
  return s && l ? finding(s.url, studio.selected, l.key, l.path)?.pace : undefined
})
const clock = (s: number) => Math.floor(s / 60) + ':' + (s % 60).toFixed(1).padStart(4, '0')
function startPreview() {
  production.stop()
  speed()
}
function speed() {
  if (audio.value) audio.value.playbackRate = rate.value
}
watch(src, () => {
  audio.value?.pause()
  rate.value = 1
})
watch(
  () => studio.audio,
  (active) => {
    if (active) audio.value?.pause()
  },
)
onUnmounted(() => audio.value?.pause())
</script>
<template>
  <section class="desk">
    <div class="mix-heading">
      <h2>{{ ui('Mix & timing', '混音与节奏') }}</h2>
      <div class="mix-actions" v-if="source">
        <button
          v-if="strip.backing"
          class="btn"
          aria-haspopup="dialog"
          :disabled="studio.chapter.rows.some((r) => !r.ready)"
          @click="production.exportChapter"
        >
          <Download :size="14" />{{ ui('Export MP3…', '导出 MP3…') }}
        </button>
      </div>
    </div>
    <template v-if="line">
      <button class="selected-script" @click="$emit('script', studio.selected)">
        <span
          >{{ line.label || line.voice }} · {{ ui('Line', '行') }} {{ studio.selected + 1 }}
          <ArrowUpRight :size="13"
        /></span>
        <span class="excerpt">{{ line.text }}</span>
      </button>
      <div v-if="src" class="preview-rate">
        <audio
          ref="audio"
          :key="src"
          :src="src"
          controls
          preload="metadata"
          @play="startPreview"
          @loadedmetadata="speed"
        />
        <label
          >{{ ui('Voice preview', '人声试听') }}
          <select v-model="rate" @change="speed">
            <option v-for="v in [0.85, 1, 1.05, 1.1, 1.15, 1.25, 1.5]" :key="v" :value="v">{{ v }}×</option>
          </select>
          <span v-if="pace">≈ {{ Math.round(pace.rate * rate) }} {{ rateLabel(pace.unit, ui) }}</span>
        </label>
      </div>
    </template>
    <p v-if="source && strip.backing" class="hint">
      {{
        ui(
          'Solo and playback speed are for listening only. The current mix uses saved levels and mutes.',
          '独听和播放速度仅用于试听。当前混音采用已保存的音量和静音设置。',
        )
      }}
    </p>
    <div v-for="track in tracks" :key="track.id" class="track">
      <div class="mix-heading">
        <b><component :is="track.kind === 'music' ? Music2 : AudioLines" :size="16" /> {{ track.name }}</b>
        <div class="mix-actions">
          <button
            v-if="track.solo"
            class="linkbtn"
            @click="production.updateTrack(track.id, { solo: false })"
          >
            {{ ui('Clear saved solo', '清除已保存的独听设置') }}
          </button>
          <button
            class="btn"
            :disabled="!production.canSolo(track.id)"
            :aria-label="ui('Solo ', '独听') + track.name"
            :aria-pressed="strip.solo === track.id"
            :title="
              ui(
                'Hear this layer alone during playback. Export stays unchanged.',
                '仅试听此音轨，不影响导出。',
              )
            "
            @click="production.soloLayer(track.id)"
          >
            <Headphones :size="14" aria-hidden="true" />{{ ui('Solo', '独听') }}
          </button>
          <button
            class="ib"
            :aria-label="(track.mute ? ui('Unmute ', '取消静音') : ui('Mute ', '静音')) + track.name"
            :aria-pressed="!!track.mute"
            @click="production.updateTrack(track.id, { mute: !track.mute })"
          >
            <VolumeX v-if="track.mute" :size="16" /><Volume2 v-else :size="16" />
          </button>
        </div>
      </div>
      <TrackLevel
        :db="track.gain_db ?? 0"
        :label="track.name"
        @change="production.updateTrack(track.id, { gain_db: $event })"
      />
      <div class="cues">
        <button
          v-for="c in cues.filter((c) => c.track === track.id)"
          :key="c.id"
          data-cue
          @click="production.cue(c.id, c.start)"
        >
          {{ clock(c.start) }} · {{ c.name || track.name }}
        </button>
      </div>
    </div>
    <div v-if="source && !cues.length" class="no-cues">
      <Music2 :size="18" />{{
        ui(
          'No backing audio yet. Add music or an effect at the selected line.',
          '尚无配乐。在选中台词处添加音乐或音效。',
        )
      }}
    </div>
    <div v-if="$slots.default" class="mix-secondary"><slot /></div>
  </section>
</template>
<style scoped>
.desk {
  min-width: 0;
  padding: 10px 13px 16px;
}
.mix-actions,
.mix-heading,
.mix-heading b,
label,
.preview-rate,
.no-cues,
.cues {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
h2 {
  font-size: 14px;
  margin: 0;
  letter-spacing: -0.12px;
}
.mix-actions {
  flex-wrap: wrap;
}
.mix-secondary {
  margin-top: 18px;
}
.mix-heading {
  justify-content: space-between;
  flex-wrap: wrap;
  overflow-wrap: anywhere;
}
.selected-script {
  display: grid;
  text-align: left;
  gap: 5px;
  border: none;
  padding: 7px 10px;
  width: 100%;
  border-radius: 10px;
  background: var(--sel);
  margin: 8px 0;
  font:
    14px/1.45 Georgia,
    'Songti SC',
    serif;
  overflow-wrap: anywhere;
}
.selected-script span:not(.excerpt) {
  display: flex;
  gap: 5px;
  align-items: center;
  font: 550 12px var(--font);
  color: var(--accent-text);
}
.selected-script .excerpt {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.preview-rate,
.cues {
  flex-wrap: wrap;
}
audio {
  height: 36px;
  min-width: 160px;
  flex: 1;
}
.hint,
label,
.no-cues,
.cues button {
  color: var(--label2);
  font-size: 12px;
  line-height: 1.55;
}
select,
.cues button {
  padding: 3px 9px;
  background: var(--fill);
  border: 1px solid var(--sep);
  border-radius: 8px;
  overflow-wrap: anywhere;
}
.cues button:hover {
  background: var(--sel);
  color: var(--accent-text);
}
.track {
  border-top: 1px solid var(--sep);
  padding: 12px 0;
}
.track button[aria-pressed='true'] {
  background: var(--fill2);
  color: var(--orange);
}
.cues,
.no-cues {
  margin-top: 9px;
}
.no-cues {
  padding: 8px;
  background: var(--fill);
  border-radius: 10px;
}
</style>
