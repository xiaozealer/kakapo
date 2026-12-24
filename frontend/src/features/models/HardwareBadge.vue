<script setup lang="ts">
// Whether a model should fit this computer's memory, in words. The border colour only repeats them.
import { computed } from 'vue'
import { lang as language } from '../../api/shared'
import type { Hardware } from './catalog'

const props = defineProps<{
  hardware?: Partial<Hardware> | null // none: there is no estimate
  server?: boolean // runs from the user's own server, whose memory is out of sight
  loading?: boolean
  plain?: boolean // the label alone, where the numbers are said beside it
}>()
const ui = (en: string, zh: string) => (language() === 'zh' ? zh : en)
const label = computed(() => {
  const said = props.hardware?.fit_label
  if (said) return ui(said.en, said.zh)
  return props.server ? ui('Depends on server', '取决于服务') : ui('Memory unknown', '内存需求未知')
})
const gb = (n: number) => `${Math.round(n * 10) / 10} GB`
const numbers = computed(() => {
  const h = props.hardware
  if (props.plain || h?.memory_gb == null) return ''
  const need = gb(h.memory_gb)
  if (h.room_gb == null) return ui(`Estimate: needs about ${need}.`, `估计：约需 ${need}。`)
  return ui(
    `Estimate: needs about ${need}. This computer has about ${gb(h.room_gb)} for models.`,
    `估计：约需 ${need}，这台电脑的模型约可用 ${gb(h.room_gb)}。`,
  )
})
</script>
<template>
  <span v-if="loading" class="hardware">{{ ui('Checking memory…', '正在检查内存…') }}</span>
  <span v-else class="hardware"
    ><span class="fit" :data-fit="hardware?.fit ?? (server ? 'server' : 'unknown')">{{ label }}</span
    ><template v-if="numbers"> {{ numbers }}</template></span
  >
</template>
<style scoped>
.hardware {
  font-size: 12px;
  line-height: 1.6;
  color: var(--label2);
}
.fit {
  display: inline-block;
  margin-right: 4px;
  padding: 0 6px;
  border: 1px solid var(--sep);
  border-radius: 5px;
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
  color: var(--label);
}
.fit[data-fit='tight'] {
  border-color: var(--orange);
}
.fit[data-fit='too_large'] {
  border-color: var(--red);
}
</style>
