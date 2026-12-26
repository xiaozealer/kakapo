<script setup lang="ts">
import { computed, watch } from 'vue'
import {
  Settings2,
  MessagesSquare,
  AudioLines,
  SlidersHorizontal,
  Library,
  Blocks,
  Boxes,
} from '@lucide/vue'
import { settingsSection as section, type SettingsSection } from './preferences'
import { tr } from '../../api/shared'
const props = defineProps<{ lang: 'en' | 'zh'; dirty: boolean; aiDirty: boolean; adding: boolean }>()
const ui = (en: string, zh: string) => (props.lang === 'zh' ? zh : en)
const sections = computed(
  () =>
    ({
      general: [Settings2, ui('General', '通用')],
      ai: [MessagesSquare, ui('AI models', 'AI 模型')],
      speech: [AudioLines, ui('Speech', '语音合成')],
      defaults: [SlidersHorizontal, ui('Model defaults', '模型默认值')],
      library: [Library, ui('My models', '我的模型')],
      plugins: [Blocks, ui('Plugins', '插件')],
      runtimes: [Boxes, ui('Runtimes', '运行时')],
    }) as const satisfies Record<SettingsSection, readonly [unknown, string]>,
)
watch(
  () => props.adding,
  (adding) => {
    document.getElementById('setupsheet')!.dataset.adding = String(adding)
    document.getElementById('setupbody')!.scrollTop = 0
  },
  { immediate: true },
)
const emit = defineEmits<{ home: [] }>()
// Legacy speech controls remain mounted so editor refreshes never lose their bindings.
watch(
  section,
  (current) => {
    document.getElementById('speech-settings-panel')!.hidden = current !== 'speech'
    document.getElementById('setupsheet')!.dataset.section = current
    document.getElementById('setupbody')!.scrollTop = 0
  },
  { immediate: true },
)
function navigate(id: SettingsSection) {
  if (section.value === id && id === 'library') emit('home')
  section.value = id
}
</script>
<template>
  <Teleport to="#settings-nav">
    <nav :aria-label="tr('Settings')">
      <button
        v-for="([icon, title], id) in sections"
        :key="id"
        :aria-current="section === id ? 'page' : undefined"
        :data-section="id"
        @click="navigate(id)"
      >
        <component :is="icon" :size="16" aria-hidden="true" />{{ title
        }}<span
          v-if="(dirty && id === 'defaults') || (aiDirty && id === 'ai')"
          :title="ui('Unsaved changes', '更改未保存')"
          >•</span
        >
      </button>
    </nav>
  </Teleport>
  <h2 aria-live="polite">
    {{ section === 'library' && adding ? ui('Add model', '添加模型') : sections[section][1] }}
  </h2>
</template>
<style scoped>
nav {
  display: grid;
  gap: 3px;
}
button {
  display: flex;
  align-items: center;
  text-align: left;
  padding: 9px 10px;
  gap: 9px;
  border: 0;
  border-radius: 8px;
  background: none;
  color: var(--label);
  font: inherit;
}
button:hover {
  background: var(--hover);
}
button[aria-current] {
  background: var(--sel);
  color: var(--accent-text);
  font-weight: 600;
}
h2 {
  font-size: 18px;
  margin: 0 0 18px;
}
@media (max-width: 700px) {
  nav {
    display: flex;
    overflow-x: auto;
  }
  button {
    white-space: nowrap;
    flex-shrink: 0;
  }
}
</style>
