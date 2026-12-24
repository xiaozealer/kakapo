<script setup lang="ts">
import { ref } from 'vue'
import { lang, serverText } from '../../api/shared'
import { commands } from './catalog'

const props = defineProps<{
  id: string
  server: { set_up: boolean; host: string }
  busy: boolean
  active: boolean
}>()
const ui = (en: string, zh: string) => (lang() === 'zh' ? zh : en)
const port = ref<number | ''>(8000)
const pending = ref(false)
const error = ref('')
async function save(value: number | null) {
  if (props.busy || pending.value) return
  pending.value = true
  error.value = ''
  try {
    await commands.localServer(props.id, value)
  } catch (err) {
    error.value =
      err instanceof Error
        ? serverText(err.message)
        : ui('Could not save the connection.', '无法保存连接。')
  } finally {
    pending.value = false
  }
}
</script>
<template>
  <div v-if="server.set_up" class="connection">
    <span class="hint">{{ server.host }}</span>
    <button v-if="!active" type="button" class="linkbtn" :disabled="busy || pending" @click="save(null)">
      {{ ui('Disconnect', '断开连接') }}
    </button>
    <span v-else class="hint">{{
      ui('Switch narrators before disconnecting.', '请先切换旁白模型再断开连接。')
    }}</span>
  </div>
  <template v-else>
    <div class="connection">
      <label
        >127.0.0.1:<input
          v-model.number="port"
          class="field"
          type="number"
          min="1024"
          max="65535"
          :aria-label="ui('Local server port', '本地服务端口')"
          :disabled="pending"
      /></label>
      <button
        type="button"
        class="btn"
        :disabled="busy || pending || !port || !Number.isInteger(port) || port < 1024 || port > 65535"
        @click="port && save(port)"
      >
        {{ pending ? ui('Checking…', '正在检查…') : ui('Connect local server', '连接本地服务') }}
      </button>
      <a
        href="https://github.com/xiaozealer/kakapo/blob/main/docs/MODELS.md#local-speech-server"
        target="_blank"
        rel="noopener"
        >{{ ui('Setup guide', '配置指南') }}</a
      >
    </div>
    <span class="hint">{{
      ui(
        'Connect only to a server you trust. It receives the text and voice samples when you generate speech.',
        '仅连接受信任的服务。生成语音时，文本和声音样本会发送到该本地服务。',
      )
    }}</span>
  </template>
  <span v-if="error" class="err" role="alert">{{ error }}</span>
</template>
<style scoped>
.connection {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin: 6px 0;
  font-size: 13px;
}
input.field {
  width: 7em;
  margin-left: 3px;
}
</style>
