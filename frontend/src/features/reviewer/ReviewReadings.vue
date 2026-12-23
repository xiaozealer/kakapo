<script setup lang="ts">
import { computed } from 'vue'
import { useStudio } from '../../stores/studio'
import type { Report } from './outputReview'

const props = defineProps<{ report: Report }>()
const studio = useStudio()
const L = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)

interface Reading {
  heading: string
  source?: string
  output: string
}

const readings = computed(() => {
  const evidence = props.report.evidence
  const items: Reading[] = []
  function append(data: unknown, heading: string) {
    if (!data || typeof data !== 'object' || !('heard' in data) || typeof data.heard !== 'string') return
    const source = 'source' in data && typeof data.source === 'string' ? data.source : undefined
    items.push({ heading, source, output: data.heard })
  }
  append(
    evidence.preservation || evidence.transcript || evidence.recognition,
    L('Heard by speech recognition', '语音识别结果'),
  )
  append(evidence.confirmation, L('Second reading', '第二次识别'))
  return items
})
</script>

<template>
  <div v-if="readings.length" class="heard">
    <div v-for="row in readings" :key="row.heading" class="reading">
      <small>{{ row.heading }}</small>
      <template v-if="row.source !== undefined">
        <div v-if="row.source === row.output" class="pair">
          <b>{{ L('Both', '两者') }}</b>
          <p>{{ row.output }}</p>
        </div>
        <template v-else>
          <div class="pair">
            <b>{{ L('Source', '原音') }}</b>
            <p>{{ row.source }}</p>
          </div>
          <div class="pair">
            <b>{{ L('Output', '输出') }}</b>
            <p>{{ row.output || L('No words heard', '未识别到台词') }}</p>
          </div>
        </template>
      </template>
      <p v-else>{{ row.output || L('No words heard', '未识别到台词') }}</p>
    </div>
  </div>
</template>

<style scoped>
.reading + .reading {
  border-top: 1px solid var(--sep);
  margin-top: 8px;
  padding-top: 8px;
}
.pair {
  display: grid;
  grid-template-columns: 4.4em minmax(0, 1fr);
  align-items: baseline;
  gap: 5px;
}
.pair b {
  font-weight: 500;
  font-size: 12px;
}
.reading p {
  margin: 0;
  overflow-wrap: anywhere;
  max-height: 8em;
  overflow-y: auto;
}
</style>
