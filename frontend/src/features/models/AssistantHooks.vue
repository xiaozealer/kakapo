<script setup lang="ts">
// The user's own hook commands on assistant events. Workspace hooks run only after the user trusts that exact file.
import { computed, onMounted, ref } from 'vue'
import { request } from '../assistant/protocol'

interface Source {
  source: 'user' | 'workspace'
  path: string
  exists: boolean
  sha256?: string
  valid?: boolean
  trusted?: boolean
  events?: Record<string, number>
}
const props = defineProps<{ lang: 'en' | 'zh' }>()
const ui = (en: string, zh: string) => (props.lang === 'zh' ? zh : en)
const sources = ref<Source[]>([])
const error = ref('')
const busy = ref(false)
const present = computed(() => sources.value.filter((s) => s.exists))

async function load() {
  try {
    sources.value = (await request<{ sources: Source[] }>('/hooks')).sources
    error.value = ''
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : String(reason)
  }
}
async function trust(source: Source) {
  if (!source.sha256 || busy.value) return
  busy.value = true
  try {
    sources.value = (await request<{ sources: Source[] }>('/hooks/trust', { sha256: source.sha256 })).sources
    error.value = ''
  } catch {
    error.value = ui('The file changed. Review it again.', '文件已更改，请重新查看。')
    await load()
  } finally {
    busy.value = false
  }
}
function summary(source: Source) {
  const events = Object.entries(source.events ?? {})
  return events.length ? events.map(([name, count]) => `${name} · ${count}`).join(', ') : ui('No hooks', '没有钩子')
}
onMounted(load)
</script>
<template>
  <section v-if="present.length || error" class="setgroup hooks" :aria-label="ui('Hooks', '钩子')">
    <div class="lbl-top">{{ ui('Hooks', '钩子') }}</div>
    <div class="group">
      <div v-for="source in present" :key="source.path" class="hook-row">
        <div class="hook-text">
          <strong>{{ source.source === 'user' ? ui('Your hooks', '你的钩子') : ui('This workspace', '此工作区') }}</strong>
          <span class="small">{{ source.path }}</span>
          <span v-if="source.valid === false" class="small warn">{{ ui('Not valid JSON', '不是有效的 JSON') }}</span>
          <span v-else class="small">{{ summary(source) }}</span>
        </div>
        <span v-if="source.trusted" class="small">{{ ui('Active', '已启用') }}</span>
        <button v-else-if="source.valid !== false" class="btn" :disabled="busy" @click="trust(source)">
          {{ ui('Trust', '信任') }}
        </button>
      </div>
      <p class="small">
        {{
          ui(
            'Hooks run your own commands on this computer. Trust a workspace file only after reading it.',
            '钩子会在本机运行你自己的命令。请先阅读工作区文件再信任它。',
          )
        }}
      </p>
      <p v-if="error" class="small warn" role="alert">{{ error }}</p>
    </div>
  </section>
</template>
<style scoped>
.hook-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 0;
}
.hook-text {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-width: 0;
}
.hook-text .small {
  overflow-wrap: anywhere;
}
</style>
