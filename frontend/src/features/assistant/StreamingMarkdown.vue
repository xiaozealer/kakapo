<script setup lang="ts">
// A reply's prose as Markdown (./markdown). While text streams, finished blocks keep their objects and keys,
// so only the blocks being written re-render and nothing above them shifts.
import { computed } from 'vue'
import { MarkdownBlock, markdownView } from './markdown'

const props = withDefaults(defineProps<{ text: string; streaming?: boolean; tag?: string }>(), {
  streaming: false,
  tag: 'div',
})
const view = markdownView()
const shown = computed(() => view(props.text ?? '', props.streaming))
</script>

<template>
  <component :is="tag" class="md" :class="{ 'md-streaming': streaming }">
    <MarkdownBlock
      v-for="block in shown.blocks"
      :key="block.key"
      :node="block.node"
      :definitions="shown.definitions"
    />
  </component>
</template>
