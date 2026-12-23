<script setup lang="ts">
import { ref, watch } from 'vue'
import { tr } from '../../api/shared'
import { commands } from './catalog'

const props = defineProps<{ plugin: string; voices: { name: string; label: string }[] }>()
const voice = ref(props.voices[0]?.name ?? '')
const text = ref(tr('Hello. This is how I sound in this chapter.'))
const busy = ref(false)
const error = ref('')
const audio = ref('')
watch([voice, text], () => {
  audio.value = ''
  error.value = ''
})
async function generate() {
  if (busy.value || !text.value.trim() || !voice.value) return
  busy.value = true
  error.value = ''
  audio.value = ''
  try {
    audio.value = (await commands.preview(props.plugin, text.value.trim(), voice.value)).url
  } catch (e) {
    error.value = tr('Could not make it: {err}', { err: e instanceof Error ? e.message : String(e) })
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <details class="speech-preview">
    <summary>{{ tr('Try a line') }}</summary>
    <form v-if="voices.length" @submit.prevent="generate">
      <select v-model="voice" class="field" :aria-label="tr('Voice')" :disabled="busy">
        <option v-for="v in voices" :key="v.name" :value="v.name">{{ v.label }}</option>
      </select>
      <textarea
        v-model="text"
        class="field"
        :aria-label="tr('Text')"
        rows="2"
        maxlength="300"
        :disabled="busy"
      />
      <button type="submit" class="btn" :disabled="busy || !text.trim()">{{ tr('Generate') }}</button>
      <span v-if="busy" role="status">{{ tr('Generating preview…') }}</span>
      <span v-if="error" class="err" role="alert">{{ error }}</span>
      <audio v-if="audio" controls :src="audio" :aria-label="tr('Preview')" />
    </form>
    <p v-else class="hint">{{ tr('Add a voice to your cast to try a line.') }}</p>
  </details>
</template>
<style scoped>
.speech-preview {
  margin-top: 8px;
}
summary {
  cursor: pointer;
  color: var(--accent);
}
form {
  display: grid;
  gap: 8px;
  margin-top: 8px;
}
.field,
audio {
  box-sizing: border-box;
  width: 100%;
  min-width: 0;
}
button {
  justify-self: start;
}
</style>
