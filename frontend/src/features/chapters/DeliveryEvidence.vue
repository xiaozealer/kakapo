<script setup lang="ts">
import { computed } from 'vue'
import { rateLabel } from '../production/pace'
import { ui, type ReviewedTake } from './review'
import { tr } from '../../api/shared'

const props = defineProps<{ take: ReviewedTake; full?: boolean; paired?: boolean }>()
const cast = computed(() => props.take.castEvidence)
const pace = computed(() => props.take.relativePace)
const link = computed(() => props.take.continuity)
const hasJump = computed(() => props.take.issues.some((issue) => issue.code === 'level_jump'))
</script>

<template>
  <div v-if="full && cast" class="evidence" data-cast-comparison>
    <strong
      >{{ ui('Voice comparison', '音色对比') }} · {{ cast.voices }} {{ ui('voices', '个音色') }}</strong
    >
    <span>
      {{ ui('Assigned', '指定音色') }} {{ cast.primary.toFixed(2) }} ·
      {{ ui('Closest other voice', '最接近的其他音色') }} {{ cast.alternative.toFixed(2) }}
    </span>
    <span>{{
      cast.state === 'uncertain'
        ? ui('The comparison is inconclusive.', '音色匹配结果不明确。')
        : cast.state === 'rival'
          ? ui('Another voice is closer. Listen in context.', '更接近其他音色，请结合前后文复听。')
          : ui('The assigned voice is closer.', '更接近指定音色。')
    }}</span>
  </div>
  <div v-if="!full && pace" class="evidence" data-delivery-pace>
    <strong>{{
      pace.target === 'fast'
        ? ui('Listen for a quicker delivery', '请留意语速是否加快')
        : ui('Listen for a slower delivery', '请留意语速是否放慢')
    }}</strong>
    <span
      >{{ ui('This line', '本句') }} {{ Math.round(pace.rate) }} · {{ ui('Reference', '参考') }}
      {{ Math.round(pace.reference) }} {{ rateLabel(pace.unit, ui) }}</span
    >
  </div>
  <div
    v-if="link && (full ? !link.changed && !hasJump : link.changed || hasJump)"
    class="evidence"
    data-delivery-continuity
  >
    <strong>{{ ui('Compared with', '对比') }} {{ tr('Line {n}', { n: link.line }) }}</strong>
    <span v-if="link.changed">{{ ui('Previous voice', '前次音色') }} · {{ link.previous_voice }}</span>
    <span v-else-if="link.delta_db != null"
      >{{ ui('Level change', '音量变化') }} · {{ link.delta_db > 0 ? '+' : ''
      }}{{ link.delta_db.toFixed(1) }} dB</span
    >
  </div>
  <p v-if="!full && !paired && cast?.state === 'uncertain'" class="uncertain" data-cast-uncertain>
    {{ ui('Voice match uncertain. Compare with nearby lines.', '音色匹配不明确，请与前后句对比。') }}
  </p>
</template>

<style scoped>
.evidence {
  display: grid;
  gap: 3px;
  padding: 8px 10px;
  color: var(--label2);
  background: var(--fill);
  border-radius: 9px;
  font-size: 12px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.evidence strong {
  color: var(--label);
}
.uncertain {
  margin: 0;
  color: var(--label2);
  font-size: 12px;
}
</style>
