<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import LocalServer from './LocalServer.vue'
import { commands, type LocalModels, type ModelRow, type Role } from './catalog'
import type { ModelRoles } from './modelRoles'
import { serverText } from '../../api/shared'

const props = defineProps<{
  lang: 'en' | 'zh'
  busy: boolean
  selection: ModelRoles
  servers: ModelRow[] // models this computer runs from the user's own server
}>()
const emit = defineEmits<{ connected: [id: string]; show: [id: string] }>()
const ui = (en: string, zh: string) => (props.lang === 'zh' ? zh : en)
const local = ref<LocalModels>()
const target = ref('assistant')
const path = ref('')
const checking = ref(false)
const error = ref('')
const applied = ref(false)
const audio = computed(() => local.value?.audio.find((m) => m.id === target.value))
const cached = computed(() =>
  audio.value
    ? audio.value.paths.map((folder) => ({ label: audio.value!.repo, folder }))
    : (local.value?.chat ?? []).map((m) => ({ label: m.repo + ' · ' + m.runtime, folder: m.folder })),
)
const disabled = computed(() => props.busy || props.selection.saving || checking.value)
const offline = computed(() => !!audio.value && !!local.value?.offline)
let disposed = false
function fail(err: unknown) {
  error.value =
    err instanceof Error ? serverText(err.message) : ui('Cannot read model files.', '无法读取模型文件。')
}
async function scan() {
  try {
    local.value = await commands.localModels()
    if (!Object.hasOwn(props.selection.names, target.value) && !audio.value) target.value = 'assistant'
  } catch (err) {
    fail(err)
  }
}
onMounted(scan)
onUnmounted(() => {
  disposed = true
})
watch(
  () => props.busy,
  (busy) => {
    if (!busy) void scan()
  },
)
watch(target, () => {
  path.value = ''
})
watch([target, path], () => {
  error.value = ''
  applied.value = false
})
async function submit() {
  const folder = path.value.trim()
  if (!folder || disabled.value || offline.value) return
  error.value = ''
  applied.value = false
  checking.value = true
  try {
    if (audio.value) {
      await commands.localAudio(audio.value.id, folder)
    } else {
      const role = target.value as Role
      const result = await commands.localChat(folder)
      if (disposed || props.busy || role !== target.value) return
      await props.selection.apply(role, result.folder)
      applied.value = !props.selection.error
    }
  } catch (err) {
    fail(err)
  } finally {
    checking.value = false
  }
}
</script>

<template>
  <div class="discover-panel import-local">
    <section v-for="s in servers" :key="s.id" class="from-server" :data-server="s.id" :aria-label="s.name">
      <b>{{ s.name }}</b>
      <template v-if="s.server?.set_up">
        <span class="hint">{{ ui('Connected', '已连接') }} · {{ s.server.host }}</span>
        <button type="button" class="linkbtn" @click="emit('show', s.id)">
          {{ ui('Show in My models', '在我的模型中查看') }}
        </button>
      </template>
      <template v-else-if="s.server">
        <span class="hint">{{
          ui(
            'Already downloaded or running? Kakapo uses it through your own server, with no second download. Start the server with your model folder, then connect.',
            '已下载或正在运行？Kakapo 会通过你自己的服务使用它，无需重复下载。请先用模型目录启动服务，再连接。',
          )
        }}</span>
        <LocalServer
          :id="s.id"
          :name="s.name"
          :lang="lang"
          :server="s.server"
          :busy="busy"
          :active="false"
          @connected="emit('connected', $event)"
        />
      </template>
    </section>
    <label class="small"
      >{{ ui('Use files for', '用于') }}
      <select v-model="target" class="field" :disabled="disabled">
        <option v-for="(name, id) in selection.names" :key="id" :value="id">{{ name }}</option>
        <optgroup v-if="local?.audio.length" :label="ui('Audio models', '音频模型')">
          <option v-for="m in local.audio" :key="m.id" :value="m.id">{{ m.name }} · {{ m.repo }}</option>
        </optgroup>
      </select>
    </label>
    <span class="hint" v-if="offline">
      {{
        ui(
          'Offline mode is on. New audio folders need one online file check. Existing models remain available.',
          '当前为离线模式。首次导入音频模型需要联网验证文件，已安装的模型仍可使用。',
        )
      }}
    </span>
    <span class="hint" v-else-if="audio">
      {{ ui('Choose the complete folder for', '选择以下模型的完整目录') }} <b>{{ audio.repo }}</b>.
      {{
        ui(
          'Kakapo contacts Hugging Face to check file hashes, then keeps a local copy. Runtime setup may need a download.',
          'Kakapo 会联网从 Hugging Face 核对文件哈希并复制文件。安装运行时可能需要下载。',
        )
      }}
    </span>
    <span class="hint" v-else>
      {{
        ui(
          'Use a chat model in place. Choose a folder with config.json, tokenizer.json and safetensors weights.',
          '直接使用本地对话模型。请选择包含 config.json、tokenizer.json 和 safetensors 权重的目录。',
        )
      }}
    </span>
    <label class="small" v-if="cached.length"
      >{{ ui('Found in Hugging Face cache', '在 Hugging Face 缓存中找到') }}
      <select
        class="field"
        :value="cached.some((m) => m.folder === path) ? path : ''"
        :disabled="disabled"
        @change="path = ($event.target as HTMLSelectElement).value"
      >
        <option value="">{{ ui('Select a folder…', '选择目录…') }}</option>
        <option v-for="m in cached" :key="m.folder" :value="m.folder">
          {{ m.label }} · {{ m.folder }}
        </option>
      </select>
    </label>
    <label class="small"
      >{{ ui('Model folder', '模型目录') }}
      <input
        v-model="path"
        class="field"
        :disabled="disabled"
        placeholder="/path/to/model"
        @keydown.enter.prevent="submit"
      />
    </label>
    <span class="hint">{{
      ui(
        'On Windows, use a WSL path such as /mnt/c/Models/my-model.',
        'Windows 上请使用 WSL 路径，例如 /mnt/c/Models/my-model。',
      )
    }}</span>
    <button type="button" class="btn" :disabled="disabled || offline || !path.trim()" @click="submit">
      {{
        checking
          ? ui('Checking…', '正在检查…')
          : audio
            ? ui('Verify and copy', '验证并复制')
            : ui('Use this folder', '使用此目录')
      }}
    </button>
    <span v-if="error" class="small warn" role="alert">{{ error }}</span>
    <span v-else-if="applied" class="small ok" role="status">{{
      ui('Using this folder.', '已使用此目录。')
    }}</span>
  </div>
</template>

<style scoped>
.import-local {
  display: grid;
  gap: 8px;
  grid-template-columns: minmax(0, 1fr);
}
.import-local > label .field {
  display: block;
  width: 100%;
  margin-top: 4px;
}
.import-local button {
  justify-self: start;
}
.from-server {
  min-width: 0;
  padding-bottom: 12px;
  border-bottom: 0.5px solid var(--sep);
}
.from-server .hint {
  display: block;
  margin-top: 2px;
}
</style>
