<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { Mic, X } from '@lucide/vue'
import type { Translate } from './attachments'
import { isVoiceReferenceResult, type VoiceReferenceOp, type VoiceReferenceResult } from './voiceReference'

const props = defineProps<{ ui: Translate; op: VoiceReferenceOp; project: string | null }>()
const emit = defineEmits<{ use: [result: VoiceReferenceResult]; cancel: [] }>()
const host = ref<HTMLElement>()
const problem = ref('')
const title = computed(() =>
  props.op === 'convert_voice/1'
    ? props.ui('Use your voice', '使用你的声音')
    : props.ui('Speak in your voice', '用你的声音朗读'),
)
let cleanup: (() => void) | undefined
let alive = true

// The picker is the Studio's own, mounted into this panel. Its callbacks after
// this panel is gone, or a result that is not one, are never used.
onMounted(() => {
  const mount = window.mountVoiceReference
  if (!mount || !host.value) {
    problem.value = props.ui('The voice reference picker is not available.', '声音参考选择器不可用。')
    return
  }
  try {
    const done = mount(host.value, {
      project: props.project,
      op: props.op,
      onUse: (result) => {
        if (!alive) return
        if (isVoiceReferenceResult(result)) emit('use', result)
        else
          problem.value = props.ui(
            'Could not use this selection. Choose it again.',
            '无法使用此选区，请重新选择。',
          )
      },
      onCancel: () => {
        if (alive) emit('cancel')
      },
    })
    cleanup = typeof done === 'function' ? done : undefined
  } catch {
    problem.value = props.ui('The voice reference picker is not available.', '声音参考选择器不可用。')
  }
})
onBeforeUnmount(() => {
  alive = false
  const done = cleanup
  cleanup = undefined
  try {
    done?.()
  } catch {
    /* the picker's own cleanup failed: this panel is gone either way */
  }
})
</script>

<template>
  <section class="assistant-voice-reference" :aria-label="title">
    <header>
      <Mic :size="14" aria-hidden="true" />
      <span>
        <strong>{{ title }}</strong>
        <small>{{
          ui(
            'Choose a recording of your voice and the part to use. It is attached to this chat only.',
            '选择你的声音录音和要使用的部分。它只会附加到当前对话。',
          )
        }}</small>
      </span>
      <button
        type="button"
        class="ib sm"
        :aria-label="ui('Dismiss voice reference', '关闭声音参考')"
        :title="ui('Dismiss', '关闭')"
        @click="emit('cancel')"
      >
        <X :size="13" />
      </button>
    </header>
    <small v-if="problem" role="alert">{{ problem }}</small>
    <div ref="host" class="voice-reference-host" />
  </section>
</template>

<style scoped>
.assistant-voice-reference {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px;
  margin-bottom: 6px;
  border: 1px solid var(--sep);
  border-radius: 10px;
  background: var(--fill2);
  font-size: 13px;
}
header {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}
header svg {
  flex: none;
  margin-top: 2px;
  color: var(--accent);
}
header span {
  flex: 1;
  min-width: 0;
}
header small,
.assistant-voice-reference > small {
  display: block;
  font-size: 11px;
  color: var(--label2);
}
.voice-reference-host:empty {
  display: none;
}
</style>
