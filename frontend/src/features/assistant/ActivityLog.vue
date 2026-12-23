<script setup lang="ts">
// The live activity of a working turn: its steps and any commentary the model wrote between them,
// in the order they happened. Only real events appear here.
import ActivityRow from './ActivityRow.vue'
import StreamingMarkdown from './StreamingMarkdown.vue'
import type { Lang, TimelineItem } from './liveStatus'

defineProps<{ items: TimelineItem[]; lang: Lang; now: number; ui: (en: string, zh: string) => string }>()
</script>

<template>
  <ol class="activity-log activity-live" :aria-label="ui('Activity', '活动')" aria-live="off">
    <template v-for="item in items" :key="item.key">
      <ActivityRow
        v-if="item.type === 'step'"
        :row="item.row"
        :lang="lang"
        :ui="ui"
        :now="item.row.status === 'running' ? now : undefined"
      />
      <li v-else class="activity-commentary">
        <StreamingMarkdown :text="item.text" :streaming="item.streaming" />
      </li>
    </template>
  </ol>
</template>
