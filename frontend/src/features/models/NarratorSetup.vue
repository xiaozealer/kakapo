<script setup lang="ts">
// The first choice of a narrator: what runs on this computer, what each one asks of it, and an explicit yes to the
// licence before anything is downloaded. The options come from the server (kakapo/narrators.py), never from here.
import { computed, onMounted, ref, shallowRef } from 'vue'
import { lang, local, serverText, tr } from '../../api/shared'
import HardwareBadge from './HardwareBadge.vue'
import { commands as api, type Narrator, type Narrators, type Resume } from './catalog'

const props = defineProps<{ resume?: Resume }>()
const emit = defineEmits<{ close: [] }>()
const zh = lang() === 'zh'
const ui = (en: string, cn: string) => (zh ? cn : en)
const dialog = ref<HTMLDialogElement>()
const view = shallowRef<Narrators>()
const error = ref('')
const picked = ref('')
const accepted = ref(false)
const busy = ref(false)
const choice = computed(() => view.value?.options.find((o) => o.plugin === picked.value))
const downloads = computed(
  () => choice.value?.way === 'download' && !choice.value.ready && !choice.value.setting_up,
)
const size = (mb: number) =>
  mb >= 100 ? `${(mb / 1000).toFixed(1)} GB` : `${Math.max(1, Math.round(mb))} MB`

const computer = computed(() => {
  const m = view.value?.memory
  if (!m) return ''
  if (m.where === 'gpu')
    return ui(
      `${m.name}: ${m.total_gb} GB of graphics memory, about ${m.room_gb} GB for models.`,
      `${m.name}：显存 ${m.total_gb} GB，模型约可用 ${m.room_gb} GB。`,
    )
  if (m.where === 'cpu')
    return ui(
      `No NVIDIA GPU was found. Models run on the processor, which is slower, with about ${m.room_gb} of ${m.total_gb} GB of memory.`,
      `未找到 NVIDIA 显卡。模型将在处理器上运行，速度较慢，内存 ${m.total_gb} GB，约可用 ${m.room_gb} GB。`,
    )
  return ui(
    `This Mac has ${m.total_gb} GB of memory, about ${m.room_gb} GB for models.`,
    `这台 Mac 有 ${m.total_gb} GB 内存，模型约可用 ${m.room_gb} GB。`,
  )
})
function state(o: Narrator) {
  if (o.setting_up) return ui('Setting up…', '正在安装…')
  if (o.way === 'server')
    return o.ready
      ? ui('Local server, connected', '本地服务，已连接')
      : ui('Your own local server', '你的本地服务')
  if (o.ready) return tr('Installed')
  return o.download_mb
    ? ui(`${size(o.download_mb)} download`, `下载 ${size(o.download_mb)}`)
    : ui('Weights already here', '权重已在本机')
}
function detail(o: Narrator) {
  if (o.way === 'server')
    return o.ready
      ? ui('Kakapo cannot see how much memory your server uses.', 'Kakapo 无法得知你的服务占用多少内存。')
      : ui(
          'You install and start it yourself. Kakapo downloads nothing and cannot see how much memory it uses.',
          '由你自行安装并启动。Kakapo 不下载任何内容，也无法得知它占用的内存。',
        )
  const parts = []
  if (o.memory_gb !== null)
    parts.push(
      o.measured
        ? ui(
            `About ${o.memory_gb} GB of memory, measured on a test computer.`,
            `约占内存 ${o.memory_gb} GB（在测试电脑上实测）。`,
          )
        : ui(`About ${o.memory_gb} GB of memory, an estimate.`, `约占内存 ${o.memory_gb} GB（估计值）。`),
    )
  if (!o.ready) parts.push(ui('Its runtime packages are extra.', '运行环境需另行下载。'))
  return parts.join(zh ? '' : ' ')
}
const uses = (o: Narrator) =>
  ({
    yes: tr('commercial use allowed'),
    conditional: tr('commercial use under conditions'),
    no: tr('non-commercial use only'),
  })[o.licence.commercial_use] ?? ''
const licence = (o: Narrator) => o.licence.name || tr('no licence stated')

const action = computed(() => {
  const o = choice.value
  if (!o) return ui('Choose a narrator', '选择旁白模型')
  if (o.setting_up) return ui('Show progress', '查看进度')
  if (o.ready) return tr('Use for narration')
  if (o.way === 'server') return ui('Connect…', '连接…')
  return o.download_mb ? ui('Download and use', '下载并使用') : ui('Set up and use', '安装并使用')
})
async function load() {
  error.value = ''
  try {
    view.value = await api.narrators()
  } catch (e) {
    error.value = serverText((e as Error).message)
  }
}
function skip() {
  try {
    localStorage.setItem('studio.narratorskip', '1') // asked once: Generate All and Add model still offer it
  } catch {
    // Private windows may refuse storage. The question then comes back.
  }
  dialog.value?.close()
}
async function go() {
  const o = choice.value
  if (!o || busy.value || (downloads.value && !accepted.value)) return
  if (o.ready) {
    busy.value = true
    error.value = ''
    try {
      await api.narrate(o.speech)
    } catch (e) {
      error.value = `${ui('Your narrator was not changed.', '旁白模型未更改。')} ${serverText((e as Error).message)}`
      return
    } finally {
      busy.value = false
    }
    dialog.value?.close()
    if (props.resume?.still()) props.resume.run()
    return
  }
  dialog.value?.close()
  if (o.way === 'server' || o.setting_up) await api.showPlugin(o.plugin)
  else await api.setupNarrator(o.plugin, props.resume)
}
function localFiles() {
  dialog.value?.close()
  void api.showLocalFiles()
}
function more() {
  dialog.value?.close()
  api.moreNarrators(props.resume)
}
onMounted(() => {
  dialog.value?.showModal()
  void load()
})
</script>
<template>
  <dialog
    ref="dialog"
    class="narrator-setup"
    aria-labelledby="narrator-title"
    @cancel.prevent="busy || skip()"
    @close="emit('close')"
  >
    <div class="sh-head">
      <h2 id="narrator-title">{{ ui('Choose a narrator', '选择旁白模型') }}</h2>
      <p>
        {{
          ui(
            'The model that speaks your lines. It runs on this computer. You can change it later in Models.',
            '朗读台词的模型，在本机运行。以后可在“模型”中更换。',
          )
        }}
        {{ computer }}
      </p>
    </div>
    <div class="sh-body" :inert="busy">
      <p v-if="!view && !error" class="small" role="status">
        {{ ui('Checking this computer…', '正在检查这台电脑…') }}
      </p>
      <p v-if="view && !view.options.length" class="small">
        {{
          ui(
            'None of the listed narrators runs on this computer.',
            '列表中没有可在这台电脑上运行的旁白模型。',
          )
        }}
      </p>
      <div
        v-if="view?.options.length"
        class="group"
        role="radiogroup"
        :aria-label="ui('Narrators', '旁白模型')"
      >
        <label v-for="o in view.options" :key="o.plugin" class="gr" :data-narrator="o.plugin">
          <input
            v-model="picked"
            type="radio"
            name="narrator"
            :value="o.plugin"
            @change="accepted = false"
          />
          <span class="glabel">
            <b>{{ o.name }}</b>
            <span class="state">{{ state(o) }}</span>
            <span v-if="o.experimental" class="hint" data-experimental>{{
              ui('Experimental: not fully tested on this system yet.', '实验性：尚未在此系统上完整测试。')
            }}</span>
            <span class="hint"
              ><HardwareBadge :hardware="o" :server="o.way === 'server'" plain /> {{ detail(o) }}</span
            >
            <span class="hint">{{ local(o.about) }}</span>
            <span v-if="o.makes_voices" class="hint">{{
              ui('Can also make starter voices from a description.', '还能按描述生成入门声音。')
            }}</span>
            <span class="hint">{{ [licence(o), uses(o)].filter(Boolean).join(' · ') }}</span>
          </span>
        </label>
      </div>
      <button type="button" class="linkbtn more" :disabled="busy" @click="localFiles">
        {{ ui('Already downloaded a model? Use local files…', '已有模型？使用本地文件…') }}
      </button>
      <button type="button" class="linkbtn more" @click="more">
        {{ ui('Find other compatible speech models…', '查找其他兼容的语音模型…') }}
      </button>
      <p class="small">
        {{
          ui(
            'Searches Hugging Face, which has many smaller models.',
            '在 Hugging Face 上搜索，有许多更小的模型。',
          )
        }}
      </p>
      <div v-if="downloads && choice" class="agree">
        <p v-if="choice.licence.note" class="small">{{ choice.licence.note }}</p>
        <label>
          <input v-model="accepted" type="checkbox" />
          <span>
            {{ ui('I accept the licence:', '我接受许可：') }}
            <a v-if="choice.licence.url" :href="choice.licence.url" target="_blank" rel="noopener">{{
              licence(choice)
            }}</a>
            <template v-else>{{ licence(choice) }}</template>
          </span>
        </label>
      </div>
      <p v-if="error" role="alert" class="small warn">
        {{ error }}
        <button v-if="!view" type="button" class="linkbtn" @click="load">{{ ui('Retry', '重试') }}</button>
      </p>
    </div>
    <div class="sh-foot">
      <button type="button" class="btn" :disabled="busy" @click="skip">{{ ui('Not now', '暂不') }}</button>
      <button
        type="button"
        class="btn primary"
        :disabled="!choice || busy || (downloads && !accepted)"
        @click="go"
      >
        {{ action }}
      </button>
    </div>
  </dialog>
</template>
<style scoped>
dialog {
  width: min(600px, calc(100vw - 24px));
}
.group > .gr {
  align-items: flex-start;
  cursor: pointer;
  padding: 10px 0;
}
.gr input {
  margin-top: 3px;
}
.state {
  float: right;
  margin-left: 12px;
  font-size: 12px;
  color: var(--label2);
}
.gr .hint {
  margin-top: 3px;
  line-height: 1.45;
}
.small {
  margin: 0;
  line-height: 1.45;
}
.more {
  align-self: flex-start;
}
.agree {
  display: grid;
  gap: 6px;
}
.agree label {
  display: flex;
  gap: 8px;
  align-items: baseline;
  font-size: 13px;
  cursor: pointer;
}
</style>
