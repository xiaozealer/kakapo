<script setup lang="ts">
import { computed, ref } from 'vue'
import { serverText } from '../../api/shared'
import { commands } from './catalog'

const props = defineProps<{
  id: string
  name: string
  lang: 'en' | 'zh'
  server: { set_up: boolean; host: string }
  busy: boolean
  active: boolean
}>()
const emit = defineEmits<{ connected: [id: string]; disconnected: [id: string] }>()
const ui = (en: string, zh: string) => (props.lang === 'zh' ? zh : en)
const port = ref<number | ''>(8000)
const pending = ref(false)
const failed = ref<{ port: number | null; detail: string }>()
const valid = computed(
  () =>
    typeof port.value === 'number' &&
    Number.isInteger(port.value) &&
    port.value >= 1024 &&
    port.value <= 65535,
)
async function save(value: number | null) {
  if (props.busy || pending.value) return
  pending.value = true
  failed.value = undefined
  try {
    await commands.localServer(props.id, value)
    // The refresh moves this row between Add model and My models and unmounts this form. Tell the parent first.
    if (value === null) emit('disconnected', props.id)
    else emit('connected', props.id)
    await commands.refreshPluginModels()
  } catch (err) {
    failed.value = { port: value, detail: err instanceof Error ? serverText(err.message) : '' }
  } finally {
    pending.value = false
  }
}
function connect() {
  if (valid.value) void save(port.value as number)
}
</script>
<template>
  <div v-if="server.set_up" class="connection">
    <span class="hint">{{ ui('Local server', '本地服务') }} · {{ server.host }}</span>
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
          :aria-label="ui('Local server port', '本地服务端口') + ' · ' + name"
          :disabled="pending"
          @keydown.enter.prevent="connect"
      /></label>
      <button type="button" class="btn" :disabled="busy || pending || !valid" @click="connect">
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
  <span v-if="failed" class="err" role="alert"
    >{{
      failed.port === null
        ? ui('Could not disconnect.', '无法断开连接。')
        : ui(`Could not connect on port ${failed.port}.`, `无法连接端口 ${failed.port}。`)
    }}
    {{ failed.detail }}</span
  >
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
.connection .hint {
  margin: 0;
}
a {
  color: var(--accent);
}
input.field {
  width: 7em;
  margin-left: 3px;
}
.err {
  display: block;
  margin-top: 4px;
  color: var(--red);
  overflow-wrap: anywhere;
}
</style>
