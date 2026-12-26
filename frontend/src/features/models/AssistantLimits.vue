<script setup lang="ts">
// The assistant's resource budgets per conversation. Work the user approves is charged but never refused by these;
// the free-disk floor and the machine's memory stay in force for everything the assistant starts.
import { computed, onMounted, ref } from 'vue'
import { request } from '../assistant/protocol'
import { budgetLabel, formatBudget, type Budget } from '../assistant/budgets'
import { fromUnit, toUnit, unitOf } from './assistantLimits'

interface Described {
  limits: Record<Budget, number>
  defaults: Record<Budget, number>
  overrides: Partial<Record<Budget, number>>
  editable: Budget[]
}
const props = defineProps<{ lang: 'en' | 'zh' }>()
const ui = (en: string, zh: string) => (props.lang === 'zh' ? zh : en)
const described = ref<Described | null>(null)
const draft = ref<Partial<Record<Budget, string>>>({})
const error = ref('')
const busy = ref(false)
const changed = computed(() =>
  Object.entries(draft.value).some(([key, value]) => value !== shown(key as Budget)),
)

function shown(budget: Budget) {
  const value = described.value?.overrides[budget]
  return value === undefined ? '' : String(toUnit(budget, value))
}
function fill(data: Described) {
  described.value = data
  draft.value = Object.fromEntries(data.editable.map((budget) => [budget, shown(budget)]))
}
async function load() {
  try {
    fill(await request<Described>('/limits'))
    error.value = ''
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : String(reason)
  }
}
async function save(reset = false) {
  if (!described.value || busy.value) return
  const limits: Record<string, number | null> = {}
  for (const budget of described.value.editable) {
    const text = reset ? '' : (draft.value[budget] ?? '').trim()
    if (!text) {
      limits[budget] = null
      continue
    }
    const value = Number(text)
    if (!Number.isFinite(value) || value <= 0) {
      error.value = ui('Enter a positive number, or leave it empty for the default.', '请输入正数，或留空以使用默认值。')
      return
    }
    limits[budget] = fromUnit(budget, value)
  }
  busy.value = true
  try {
    fill(await request<Described>('/limits', { limits }))
    error.value = ''
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : String(reason)
  } finally {
    busy.value = false
  }
}
defineExpose({ changed, busy })
onMounted(load)
</script>
<template>
  <section v-if="described || error" class="setgroup limits" :aria-label="ui('Assistant limits', '助手限额')">
    <div class="lbl-top">{{ ui('Assistant limits', '助手限额') }}</div>
    <div v-if="described" class="group">
      <label v-for="budget in described.editable" :key="budget" class="limit-row">
        <span>{{ budgetLabel(budget, lang) }}</span>
        <input
          v-model="draft[budget]"
          :disabled="busy"
          class="field"
          inputmode="decimal"
          :placeholder="String(toUnit(budget, described.defaults[budget]))"
          :aria-label="budgetLabel(budget, lang) + ' (' + unitOf(budget, lang) + ')'"
        />
        <span class="small">{{ unitOf(budget, lang) }}</span>
      </label>
      <p class="small">
        {{
          ui(
            'Per conversation. When one runs out, the assistant stops starting that kind of work and tells you. Work you approve is counted but not stopped. Empty uses the default shown.',
            '按每次对话计算。用完后，助手不再开始这类工作并告诉你。你批准的工作会计入，但不会被停止。留空则使用显示的默认值。',
          )
        }}
        {{ ui('Free disk kept:', '保留磁盘空间：') }}
        {{ formatBudget('min_free_bytes', described.limits.min_free_bytes, lang) }}
      </p>
      <div class="limit-actions">
        <button class="btn" :disabled="busy || !changed" @click="save()">{{ ui('Save', '保存') }}</button>
        <button
          class="linkbtn"
          :disabled="busy || !Object.keys(described.overrides).length"
          @click="save(true)"
        >
          {{ ui('Use defaults', '恢复默认') }}
        </button>
      </div>
    </div>
    <p v-if="error" class="small warn" role="alert">{{ error }}</p>
  </section>
</template>
<style scoped>
.limit-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 7em auto;
  align-items: center;
  gap: 8px;
  padding: 4px 0;
}
.limit-actions {
  display: flex;
  gap: 10px;
  align-items: center;
}
</style>
