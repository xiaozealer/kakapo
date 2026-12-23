<script setup lang="ts">
import { fileSize, type Download, type Storage } from './modelStorage'
import { Trash2 } from '@lucide/vue'
import { tr } from '../../api/shared'
defineProps<{ file: Download; storage: Storage; lang: 'en' | 'zh' }>()
</script>
<template>
  <div class="files">
    <details>
      <summary>{{ fileSize(file.bytes) }}</summary>
      <div v-for="path in file.paths" :key="path" dir="ltr">{{ path }}</div>
    </details>
    <span v-if="file.blocked">{{ lang === 'zh' ? '外部文件夹' : 'External folder' }}</span>
    <button
      v-else
      class="btn uninstall"
      :disabled="storage.locked"
      :aria-label="storage.action(file) + ' ' + file.name"
      :title="tr('Delete the downloaded weights')"
      @click="storage.remove(file)"
    >
      <Trash2 :size="14" />{{ storage.action(file) }}
    </button>
  </div>
</template>
<style scoped>
.files {
  display: flex;
  gap: 12px;
  align-items: center;
  font-size: 12px;
  color: var(--label2);
  max-width: 100%;
  flex-wrap: wrap;
}
details {
  min-width: 0;
  max-width: 260px;
  overflow-wrap: anywhere;
  user-select: text;
}
summary {
  cursor: pointer;
  width: fit-content;
}
.uninstall {
  color: var(--label);
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}
.uninstall:hover,
.uninstall:focus-visible {
  color: var(--red);
}
</style>
