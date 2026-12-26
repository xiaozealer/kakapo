<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { updateHandler, type UpdateRequest, type UpdateStatus } from '../../native/updates'

const props = defineProps<{ lang: 'en' | 'zh' }>()
const ui = (en: string, zh: string) => (props.lang === 'zh' ? zh : en)
const host = updateHandler()
const status = ref<UpdateStatus | null>(null)
const busy = ref(false)
const failed = ref(false)

async function send(request: UpdateRequest) {
  if (!host || busy.value) return
  busy.value = true
  failed.value = false
  try {
    status.value = await host(request)
  } catch {
    failed.value = true
  } finally {
    busy.value = false
  }
}
function toggle(key: 'automatic' | 'preview', event: Event) {
  if (!status.value) return
  const input = event.target as HTMLInputElement
  input.checked = status.value[key]
  const { automatic, preview } = status.value
  void send({ action: 'preferences', automatic, preview, [key]: !status.value[key] })
}
onMounted(() => send({ action: 'status' }))
</script>
<template>
  <section v-if="status" class="app-updates" aria-labelledby="app-version">
    <div>
      <strong id="app-version">Kakapo {{ status.version }}</strong>
      <button type="button" class="btn" :disabled="busy" @click="send({ action: 'check' })">
        {{ ui('Check for updates…', '检查更新…') }}
      </button>
    </div>
    <label
      ><input type="checkbox" :checked="status.automatic" :disabled="busy" @change="toggle('automatic', $event)" />
      {{ ui('Check for app updates daily', '每天检查应用更新') }}</label
    >
    <label
      ><input type="checkbox" :checked="status.preview" :disabled="busy" @change="toggle('preview', $event)" />
      {{ ui('Include preview releases', '包括预览版') }}</label
    >
    <p class="small">
      {{
        ui(
          'Checks contact GitHub. You choose when to download and restart.',
          '检查更新会连接 GitHub。下载和重启时间由你决定。',
        )
      }}
    </p>
    <p v-if="failed" role="alert">
      {{ ui('Couldn’t reach the updater. Try again.', '无法连接更新程序，请重试。') }}
    </p>
  </section>
</template>
<style scoped>
.app-updates {
  display: grid;
  gap: 10px;
  border-top: 1px solid var(--sep);
  padding: 16px 0;
}
div,
label {
  display: flex;
  align-items: center;
  gap: 8px;
}
div {
  justify-content: space-between;
}
p {
  margin: 0;
}
</style>
