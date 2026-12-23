<script setup lang="ts">
import { computed } from 'vue'
import { Play, Square } from '@lucide/vue'
import { useStudio } from '../../stores/studio'
import { clock, type Approach } from './outputReview'

const props = defineProps<{ proof: Approach; start: number; active: string }>()
defineEmits<{ play: [id: string, at: number] }>()
const studio = useStudio()
const L = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
const gap = computed(() => Math.round(props.proof.gap_s * 1000))
const ends = computed(() => props.proof.gap_range_s.map((s) => Math.round(s * 1000)).join('–'))
const direction = (pan: number) => {
  const n = Math.round(Math.abs(pan) * 100)
  return n < 3 ? L('Center', '中央') : (pan < 0 ? L('L', '左') : L('R', '右')) + n
}
const trajectory = computed(() => {
  const { contacts, speech_s } = props.proof
  const peak = Math.max(...contacts.map((c) => c.peak_rms_db))
  // Scale to just the movement and the first sound on the dialogue stem.
  const from = Math.min(contacts[0].start_s, speech_s)
  const to = Math.max(contacts[contacts.length - 1].end_s, speech_s)
  const x = (s: number) => 3 + 94 * ((s - from) / Math.max(0.01, to - from)) + '%'
  return {
    speech: x(speech_s),
    points: contacts.map((c) => ({
      x: x((c.start_s + c.end_s) / 2),
      y: 50 + 39 * c.pan + '%',
      r: 2 + 4 * 10 ** ((c.peak_rms_db - peak) / 20),
    })),
  }
})
const auditions = computed(() => [
  { id: 'walk-start', name: L('Approach', '脚步靠近'), at: props.proof.contacts[0].start_s },
  { id: 'walk-reply', name: L('Into speech', '衔接对白'), at: props.proof.speech_s },
])
</script>
<template>
  <section class="score-samples step-review" :aria-label="L('Approaching footsteps', '脚步声靠近')">
    <h3>
      {{ proof.contacts.length }} {{ L('steps', '步') }} · {{ direction(proof.initial_pan) }} →
      {{ direction(proof.final_pan) }} · {{ proof.rise_db > 0 ? '+' : '' }}{{ proof.rise_db.toFixed(1) }} dB
    </h3>
    <div class="path" aria-hidden="true">
      <span>{{ L('L', '左') }}<br />{{ L('C', '中') }}<br />{{ L('R', '右') }}</span>
      <svg width="100%" height="64">
        <line
          v-for="y of ['11%', '50%', '89%']"
          :key="y"
          x1="0"
          :y1="y"
          x2="100%"
          :y2="y"
          stroke="var(--sep)"
        />
        <line
          :x1="trajectory.speech"
          y1="0"
          :x2="trajectory.speech"
          y2="100%"
          stroke="currentColor"
          stroke-dasharray="3 3"
        />
        <circle
          v-for="(dot, i) of trajectory.points"
          :key="i"
          :cx="dot.x"
          :cy="dot.y"
          :r="dot.r"
          fill="var(--accent-text)"
        />
      </svg>
    </div>
    <p>
      {{ Math.abs(gap) }} ms {{ gap < 0 ? L('overlap', '重叠') : L('before speech', '对白前空隙') }} ·
      {{ L('Target', '目标') }} {{ ends }} ms
    </p>
    <p>
      {{
        L(
          'The dashed line marks the first sound on the dialogue stem. Listen in the mix for breaths and timing.',
          '虚线为对白分轨首声。请在混音中复听呼吸与衔接时机。',
        )
      }}
    </p>
    <div class="before-after">
      <button
        v-for="cue of auditions"
        :key="cue.id"
        type="button"
        class="btn"
        :aria-pressed="active === cue.id"
        @click="$emit('play', cue.id, cue.at)"
      >
        <component :is="active === cue.id ? Square : Play" :size="12" fill="currentColor" />
        {{ cue.name }} · {{ clock(start + cue.at) }}
      </button>
    </div>
  </section>
</template>
<style scoped>
.path {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  align-items: center;
  gap: 6px;
  color: var(--label2);
  font-size: 10px;
  line-height: 24px;
}
</style>
