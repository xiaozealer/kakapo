<script setup lang="ts">
import { ref } from 'vue'
import FolderField from './FolderField.vue'
import { commands } from './catalog'
import { chooseTranscription, checkExternal, detach, useLocalJob, type ExternalState } from './localModels'
import { local } from '../../api/shared'

const props = defineProps<{ id: string; state: ExternalState; busy: boolean; lang: 'en' | 'zh' }>()
const ui = (en: string, zh: string) => (props.lang === 'zh' ? zh : en)
const { current, fraction, error, fail, follow, cancel } = useLocalJob()
const working = ref(false)
const folder = ref('')
const form = ref<'locate' | 'detach'>()
const audio = ref('')
const message = ref('')
function openForm(value?: 'locate' | 'detach') {
  clear()
  form.value = value
}
function clear() {
  message.value = ''
  error.value = ''
  audio.value = ''
}
async function run(action: 'test' | 'locate' | 'recheck' | 'detach' | 'refresh' | 'transcription') {
  if (props.busy || working.value) return
  clear()
  working.value = true
  try {
    if (action === 'detach') await detach(props.id)
    else if (action === 'transcription') {
      const result = await chooseTranscription(props.id, !props.state.transcription)
      message.value = result.active
        ? ui('Using this model for transcription.', '已使用此模型进行转录。')
        : ui('Using the default transcription model.', '已恢复默认转录模型。')
    } else if (action !== 'refresh') {
      const job = await checkExternal(
        props.id,
        action,
        action === 'locate' ? folder.value.trim() : undefined,
      )
      const result = await follow(job)
      if (!result) return
      audio.value = result.audio ?? ''
      message.value =
        result.text ||
        (action === 'test' ? ui('Test passed.', '测试通过。') : ui('Files checked.', '文件已核对。'))
    }
    form.value = undefined
    folder.value = ''
  } catch (err) {
    fail(err)
  } finally {
    try {
      await commands.refreshPluginModels()
    } catch (err) {
      fail(err)
    }
    working.value = false
  }
}
</script>
<template>
  <div class="external">
    <span class="hint">{{
      ui('In place · Files managed outside Kakapo', '直接使用 · 文件由 Kakapo 外部管理')
    }}</span>
    <span class="hint warn" v-if="state.problem">{{ local(state.problem) }}</span>
    <div v-if="current" class="actions">
      <progress max="1" :value="fraction" /><button class="linkbtn" type="button" @click="cancel">
        {{ ui('Stop', '停止') }}
      </button>
    </div>
    <template v-else-if="form">
      <FolderField
        v-if="form === 'locate'"
        :lang="lang"
        v-model="folder"
        :disabled="busy || working"
        @error="fail"
        @submit="folder.trim() && run('locate')"
      />
      <span v-else class="hint">{{
        ui(
          'Remove from your library? The original files and existing recordings will stay on disk.',
          '从模型库移除？原始文件和已有录音会保留在磁盘上。',
        )
      }}</span>
      <div class="actions">
        <button
          type="button"
          class="btn"
          :disabled="busy || working || (form === 'locate' && !folder.trim())"
          @click="run(form)"
        >
          {{
            form === 'locate'
              ? ui('Check and reconnect', '核对并重新连接')
              : ui('Remove from Kakapo', '从 Kakapo 移除')
          }}
        </button>
        <button type="button" class="linkbtn" :disabled="working" @click="openForm()">
          {{ ui('Cancel', '取消') }}
        </button>
      </div>
    </template>
    <div v-else class="actions">
      <button
        v-if="
          state.transcription || (state.transcription === false && state.tested && state.state === 'ready')
        "
        class="btn"
        type="button"
        :disabled="working || busy"
        @click="run('transcription')"
      >
        {{
          state.transcription
            ? ui('Restore default transcription', '恢复默认转录模型')
            : ui('Use for transcription', '用于转录')
        }}
      </button>
      <button
        v-if="state.state === 'ready'"
        type="button"
        class="btn"
        :disabled="busy || working"
        @click="run('test')"
      >
        {{ state.tested ? ui('Test again', '再次测试') : ui('Test model', '测试模型') }}
      </button>
      <button
        v-if="state.state === 'missing'"
        type="button"
        class="linkbtn"
        :disabled="busy || working"
        @click="run('refresh')"
      >
        {{ ui('Retry', '重试') }}
      </button>
      <button
        v-if="state.state === 'changed'"
        type="button"
        class="linkbtn"
        :disabled="busy || working"
        @click="run('recheck')"
      >
        {{ ui('Recheck files', '重新核对文件') }}
      </button>
      <button type="button" class="linkbtn" :disabled="busy || working" @click="openForm('locate')">
        {{ ui('Locate folder…', '重新定位目录…') }}
      </button>
      <button type="button" class="linkbtn" :disabled="busy || working" @click="openForm('detach')">
        {{ ui('Remove from Kakapo…', '从 Kakapo 移除…') }}
      </button>
    </div>
    <span class="small ok" role="status" v-if="message">{{ message }}</span>
    <audio v-if="audio" controls :src="audio" />
    <span class="small warn" role="alert" v-if="error">{{ error }}</span>
  </div>
</template>
<style scoped>
.external {
  display: grid;
  gap: 5px;
  min-width: 0;
  overflow-wrap: anywhere;
  margin-top: 5px;
}
.actions {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  align-items: center;
}
audio {
  max-width: 100%;
}
</style>
