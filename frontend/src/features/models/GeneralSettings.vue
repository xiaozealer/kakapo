<script setup lang="ts">
import AppUpdates from './AppUpdates.vue'
import { historyChoices, useHistoryLimit } from './preferences'
const props = defineProps<{ lang: 'en' | 'zh' }>()
const ui = (en: string, zh: string) => (props.lang === 'zh' ? zh : en)
const turns = useHistoryLimit()
declare function setLang(lang: string): void
const host = window as Window & {
  studioLanguage?: string
  webkit?: { messageHandlers?: { app?: { postMessage(body: object): void } } }
}
const mac = host.studioLanguage && host.webkit?.messageHandlers?.app
function language(event: Event) {
  const value = (event.target as HTMLSelectElement).value
  if (mac) mac.postMessage({ do: 'language', value })
  else setLang(value)
}
</script>
<template>
  <div class="preferences">
    <label>
      <span>{{ ui('Language', '语言') }}</span>
      <select class="field" :value="mac ? host.studioLanguage : lang" @change="language">
        <option v-if="mac" value="system">{{ ui('System Default', '跟随系统') }}</option>
        <option value="en">English</option>
        <option value="zh">简体中文</option>
      </select>
      <span v-if="mac" class="small">{{
        ui(
          'File dialogs follow the new language after you reopen Kakapo.',
          '重新打开 Kakapo 后，文件对话框会使用新语言。',
        )
      }}</span>
    </label>
    <label>
      <span>{{ ui('Conversation memory', '对话记忆') }}</span>
      <select
        v-model="turns"
        class="field"
        :aria-label="ui('Previous exchanges', '保留对话轮数')"
        aria-describedby="history-hint"
      >
        <option v-for="n in historyChoices" :key="n" :value="n">
          {{ n === 'full' ? ui('Full', '全部') : ui(n + ' exchanges', n + ' 轮对话') }}
        </option>
      </select>
      <span class="small" id="history-hint">{{
        turns === 'full'
          ? ui(
              'Keep all available exchanges in this chat. Long chats use more memory and can exceed the model’s context. New chats start fresh.',
              '保留本次对话的所有可用记录。长对话占用更多内存，可能超出模型上下文。新对话将重新开始。',
            )
          : ui(
              'Longer conversations use more memory and can slow replies. Long messages may be shortened. New chats start fresh.',
              '保留更多对话会占用更多内存，回复可能变慢。长消息会精简。新对话将重新开始。',
            )
      }}</span>
    </label>
    <AppUpdates :lang="lang" />
  </div>
</template>
<style scoped>
.preferences {
  border: 1px solid var(--sep);
  border-radius: 12px;
  padding: 0 16px;
}
label {
  display: grid;
  grid-template-columns: 1fr minmax(120px, 42%);
  gap: 6px 12px;
  align-items: center;
  padding: 16px 0;
}
label + label {
  border-top: 1px solid var(--sep);
}
.small {
  grid-column: 1/-1;
  line-height: 1.5;
}
select {
  min-width: 0;
}
</style>
