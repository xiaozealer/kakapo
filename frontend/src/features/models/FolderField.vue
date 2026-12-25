<script setup lang="ts">
import { ref } from 'vue'
import { canPickModelFolder, pickModelFolder } from '../../native/modelFolder'
import { FolderOpen } from '@lucide/vue'
const path = defineModel<string>({ required: true })
const props = defineProps<{ lang: 'en' | 'zh'; disabled: boolean }>()
const emit = defineEmits<{ submit: []; error: [reason: unknown] }>()
const picking = ref(false)
const ui = (en: string, zh: string) => (props.lang === 'zh' ? zh : en)
async function browse() {
  picking.value = true
  try {
    const folder = await pickModelFolder()
    if (folder && !props.disabled) path.value = folder
  } catch (reason) {
    emit('error', reason)
  } finally {
    picking.value = false
  }
}
</script>
<template>
  <div class="folder">
    <label class="small"
      >{{ ui('Model folder', '模型目录') }}
      <input
        v-model="path"
        class="field"
        :disabled="disabled || picking"
        :placeholder="ui('Paste an absolute path', '粘贴绝对路径')"
        @keydown.enter.prevent="emit('submit')"
      />
    </label>
    <button
      v-if="canPickModelFolder()"
      type="button"
      class="btn"
      :disabled="disabled || picking"
      @click="browse"
    >
      <FolderOpen :size="14" />{{ ui('Browse…', '浏览…') }}
    </button>
  </div>
</template>
<style scoped>
.folder {
  display: flex;
  gap: 8px;
  align-items: end;
}
label {
  min-width: 0;
  flex: 1;
}
input {
  display: block;
  width: 100%;
  margin-top: 4px;
}
</style>
