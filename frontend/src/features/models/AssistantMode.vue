<script setup lang="ts">
// Settings › AI: how a new assistant conversation starts. Each chat can still switch in the panel.
import { useDraftsWithoutClick } from './preferences'
const props = defineProps<{ lang: 'en' | 'zh' }>()
const ui = (en: string, zh: string) => (props.lang === 'zh' ? zh : en)
const drafts = useDraftsWithoutClick()
</script>
<template>
  <section class="setgroup" :aria-label="ui('Assistant approvals', '助手确认')">
    <div class="lbl-top">{{ ui('Assistant approvals', '助手确认') }}</div>
    <div class="group">
      <label class="mode-row">
        <input v-model="drafts" type="checkbox" />
        <span>{{ ui('Draft renders without a click', '无需点击即可生成草稿试听') }}</span>
      </label>
      <p class="small">
        {{
          ui(
            'New chats start in Autonomous: private previews render on their own, within limits, so the assistant can listen and revise. Applying, exporting and deleting always ask. Off: each preview asks first.',
            '新对话以自动草稿模式开始：私有试听会在限额内自动生成，助手可以试听并修改。应用、导出和删除始终需要确认。关闭时：每次试听前都会询问。',
          )
        }}
      </p>
    </div>
  </section>
</template>
<style scoped>
.mode-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 0;
}
</style>
