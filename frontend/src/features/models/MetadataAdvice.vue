<script setup lang="ts">
import { ref } from 'vue'
import { lang, serverText } from '../../api/shared'

const props = defineProps<{ repo: string }>()
const ui = (en: string, zh: string) => (lang() === 'zh' ? zh : en)
const labels = {
  architecture: ui('Architecture', '架构'),
  languages: ui('Languages', '语言'),
  stems: ui('Output tracks', '输出音轨'),
  sample_rate: ui('Sample rate (Hz)', '采样率 (Hz)'),
  context_length: ui('Context (tokens)', '上下文 (tokens)'),
}
type Fact = { value: string[]; source: string; state: 'suggested' }
type Advice = { repo: string; revision: string; suggestions: Partial<Record<keyof typeof labels, Fact>> }
declare function api(url: '/api/hub/suggest', body: { repo: string }): Promise<Advice>
const result = ref<Advice>()
const busy = ref(false)
const error = ref('')
async function inspect() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    result.value = await api('/api/hub/suggest', { repo: props.repo })
  } catch (e) {
    error.value = e instanceof Error ? serverText(e.message) : ui('Inspection failed.', '检查失败。')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="advice small" aria-live="polite">
    <template v-if="result">
      <template v-if="Object.keys(result.suggestions).length">
        <strong>{{ ui('Unverified AI suggestions', '未经验证的 AI 建议') }}</strong>
        <div v-for="(fact, key) in result.suggestions" :key="key">
          {{ labels[key] }} · {{ fact?.value.join(', ') }}
          <span class="meta" :title="result.revision">({{ fact?.source }})</span>
        </div>
      </template>
      <div v-else>
        {{ ui('No clear properties found in the metadata.', '未在元数据中找到明确的属性。') }}
      </div>
      {{ ui('Runtime support is unchanged.', '运行时支持状态保持不变。') }}
    </template>
    <template v-else>
      <button type="button" class="linkbtn" :disabled="busy" @click="inspect">
        {{ busy ? ui('Inspecting…', '正在检查…') : ui('Inspect with local AI', '使用本地 AI 检查') }}
      </button>
      {{
        ui(
          'Reads public metadata and may load your local agent.',
          '读取公开元数据，可能需要加载本地智能体。',
        )
      }}
      <div v-if="error" class="warn">{{ error }}</div>
    </template>
  </div>
</template>

<style scoped>
.advice {
  margin-top: 6px;
  overflow-wrap: anywhere;
  color: var(--muted);
}
</style>
