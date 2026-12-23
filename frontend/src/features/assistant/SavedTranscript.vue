<script setup lang="ts">
import type { Saved } from './sessions'
import ActivitySummary from './ActivitySummary.vue'
import StreamingMarkdown from './StreamingMarkdown.vue'
import { MarkdownInline } from './markdown'
import type { Lang } from './liveStatus'
const props = defineProps<{ chat: Saved; ui: (en: string, zh: string) => string }>()
const lang = () => props.ui('en', 'zh') as Lang
const valid = (activity: unknown) =>
  !!activity && typeof activity === 'object' && Array.isArray((activity as { steps?: unknown }).steps)
</script>

<template>
  <article v-for="(entry, i) in chat.entries" :key="i" class="assistant-message">
    <p class="assistant-user">{{ entry.user }}</p>
    <ActivitySummary
      v-if="entry.activity && valid(entry.activity)"
      :summary="entry.activity"
      :lang="lang()"
      :ui="ui"
    />
    <div class="assistant-byline">
      <span>{{ entry.model || 'AI Kakapo' }}</span>
      <span v-if="entry.preview" class="assistant-discussion">{{ ui('Past proposal', '历史方案') }}</span>
    </div>
    <StreamingMarkdown v-if="entry.intro" class="assistant-prose" :text="entry.intro" />
    <h3 v-if="entry.title && entry.detail && !entry.model">{{ entry.title }}</h3>
    <!-- Every reply's prose is Markdown, as it was shown live. -->
    <StreamingMarkdown class="assistant-prose" :text="entry.detail || entry.title || ''" />
    <details v-if="entry.details?.length">
      <summary>{{ ui('Details', '详情') }}</summary>
      <p v-for="(line, index) in entry.details" :key="index" class="assistant-prose">
        <MarkdownInline :text="line" />
      </p>
    </details>
    <p v-if="entry.warning" class="assistant-note">{{ entry.warning }}</p>
  </article>
  <p class="archive-boundary">
    {{
      ui(
        'Saved chat · Old previews have expired. New edits use the current selection.',
        '已保存的对话 · 之前的预览已失效，新编辑将使用当前选区。',
      )
    }}
  </p>
</template>
<style scoped>
.archive-boundary {
  border-top: 1px solid var(--sep);
  color: var(--label2);
  font-size: 12px;
  padding: 12px 0;
}
</style>
