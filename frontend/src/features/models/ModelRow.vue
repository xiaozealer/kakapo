<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import ExternalModel from './ExternalModel.vue'
import ModelFiles from './ModelFiles.vue'
import LocalServer from './LocalServer.vue'
import type { Storage } from './modelStorage'
import SpeechPreview from './SpeechPreview.vue'
import HardwareBadge from './HardwareBadge.vue'
import { ChevronRight } from '@lucide/vue'
import { lang as language, serverText, tr } from '../../api/shared'
import Icon from '../../components/Icon.vue'
import { focusRow } from './reveal'
import { commands as api, type Hardware, type ModelRow } from './catalog'
const props = defineProps<{
  row: ModelRow
  showId?: boolean
  busy: boolean
  sourceUrl?: string
  storage?: Storage
  missingRuntime?: string
  hardware?: Hardware | null // given in search results: how it fits this computer, null when that is not known
  connected?: boolean // its local server was connected just now: say so and offer the next step
}>()
const emit = defineEmits<{
  setupRuntime: [runtime: string]
  connected: [id: string]
  disconnected: [id: string]
}>()
const lang = () => props.storage?.lang ?? language()
const ui = (en: string, zh: string) => (lang() === 'zh' ? zh : en)
const file = computed(() =>
  props.row.external ? undefined : props.storage?.index.plugins.get(props.row.id),
)
const open = ref(false)
const el = ref<HTMLElement>()
const selecting = ref(false)
const switched = ref(false)
const refused = ref<string>()
async function narrate(speech: string) {
  if (selecting.value) return
  selecting.value = true
  switched.value = false
  refused.value = undefined
  try {
    await api.narrate(speech)
    switched.value = true
    await nextTick()
    focusRow(el.value) // the button that had it is gone
  } catch (err) {
    refused.value = err instanceof Error ? serverText(err.message) : ''
  } finally {
    selecting.value = false
  }
}
</script>
<template>
  <div ref="el" class="gr setrow" :data-plugin="row.id">
    <div class="glabel">
      <button v-if="file" class="expand" :aria-expanded="open" @click="open = !open">
        {{ row.name }}<ChevronRight :size="14" />
      </button>
      <span v-if="file" class="hint">{{
        [row.runtime, ...(storage?.roles(file).split(' · ') ?? [])].filter(Boolean).join(' · ') ||
        tr('Installed')
      }}</span>
      <template v-else>
        <b
          ><a v-if="sourceUrl" :href="sourceUrl" target="_blank" rel="noopener">{{ row.name }}</a
          ><template v-else>{{ row.name }}</template></b
        ><span v-if="row.primary" class="tag">{{ tr('Start here') }}</span
        ><span v-if="row.added" class="tag">{{ tr('added by you') }}</span>
      </template>
      <span
        v-if="row.experimental"
        class="tag"
        data-experimental
        :title="tr('Not fully tested on this system yet. It may be slow or fail.')"
        >{{ tr('Experimental') }}</span
      >
      <span class="hint" v-if="showId">{{ row.id }}</span>
      <template v-if="!file || open">
        <slot name="badges" />
        <span v-if="hardware !== undefined && row.runsHere" class="hint"
          ><HardwareBadge :hardware="hardware" :server="!!row.server"
        /></span>
        <span class="hint">{{ row.about }}</span>
        <span class="hint meta">
          <span v-if="row.details && !file" :class="{ warn: row.restricted }">{{ row.details }} · </span>
          <a
            v-if="row.hasText"
            href="#"
            @click.prevent="api.licence(row.id)"
            :title="tr('Read the Licence…')"
            >{{ row.licence }}</a
          >
          <a v-else-if="row.url" :href="row.url" target="_blank" rel="noopener">{{ row.licence }}</a>
          <template v-else>{{ row.licence }}</template>
          <template v-if="!row.model && !row.added && !row.server">
            · {{ tr('bundled with the studio') }}</template
          >
          <template v-if="row.runtime && !$slots.badges">
            · {{ tr('Runs with {runtime}', { runtime: row.runtime }) }}</template
          >
        </span>
        <span v-if="row.adds" class="hint meta">{{ row.adds }}</span><span
          v-if="row.disk"
          class="hint meta"
          >{{ row.disk }}</span
        >
      </template>
      <!-- no value while the stage cannot be measured: the bar is indeterminate, never a guessed share -->
      <progress
        v-if="row.running"
        class="setup-progress"
        max="1"
        :value="row.progress"
        :aria-label="tr('Setting up {name}', { name: row.name })"
        :aria-valuetext="row.note || undefined"
      />
      <span v-if="row.note" :class="row.failed ? 'err' : 'hint'">{{ row.note }}</span>
      <LocalServer
        v-if="row.server"
        :key="row.id"
        :id="row.id"
        :name="row.name"
        :lang="lang()"
        :server="row.server"
        :busy="busy || selecting"
        :active="row.action === 'current'"
        @connected="emit('connected', $event)"
        @disconnected="emit('disconnected', $event)"
      />
      <span v-if="refused !== undefined" class="err" role="alert"
        >{{ ui('Your narrator was not changed.', '旁白模型未更改。') }} {{ refused }}</span
      >
      <span v-else-if="switched && row.action === 'current'" class="outcome" role="status">{{
        ui(`Now narrating with ${row.name}.`, `已改用 ${row.name} 朗读旁白。`)
      }}</span>
      <span v-else-if="connected && row.action === 'narrate'" class="outcome" role="status">{{
        ui(
          'Connected. Choose Use for narration when you want to switch to it.',
          '已连接。需要切换时，请点击“用于旁白”。',
        )
      }}</span>
      <ExternalModel
        v-if="row.external"
        :key="row.id"
        :id="row.id"
        :state="row.external"
        :lang="lang()"
        :busy="busy || !!storage?.locked || row.running"
      />
      <SpeechPreview
        v-if="(!file || open) && row.speech && row.action === 'current'"
        :plugin="row.id"
        :voices="row.voices"
      />
      <slot v-if="!file || open" />
    </div>
    <button
      class="btn"
      v-if="missingRuntime && !row.running"
      :disabled="busy || storage?.locked"
      @click="emit('setupRuntime', missingRuntime)"
    >
      {{ storage?.lang === 'zh' ? '配置' : 'Set up' }} {{ missingRuntime.toUpperCase() }}
    </button>
    <div v-else-if="!file || open || row.running || row.action === 'setup'" class="act">
      <button v-if="row.action === 'stop'" class="btn" @click="api.stop(row.id)">{{ tr('Stop') }}</button>
      <button
        v-else-if="
          row.action === 'narrate' &&
          row.speech &&
          (!row.external || (row.external.tested && row.external.state === 'ready'))
        "
        class="btn"
        :class="{ primary: connected }"
        :disabled="selecting"
        @click="narrate(row.speech)"
      >
        {{ selecting ? ui('Switching…', '正在切换…') : tr('Use for narration') }}
      </button>
      <button v-else-if="row.action === 'use'" class="btn" @click="api.use(row.id)">{{ tr('Use') }}</button>
      <button
        v-else-if="row.action === 'setup' && (!row.external || row.external.state === 'needs_runtime')"
        class="btn"
        :class="{ primary: row.primary }"
        :disabled="busy"
        @click="api.setup(row.id)"
      >
        {{ row.external ? ui('Install runtime', '安装运行环境') : tr(row.fetches ? 'Download' : 'Set Up') }}
      </button>
      <span
        v-else-if="row.action && (!row.external || (row.external.tested && row.external.state === 'ready'))"
        class="ok"
        ><Icon name="check" />{{
          tr(row.action === 'current' ? 'In use' : row.model ? 'Installed' : 'Ready')
        }}</span
      >
      <button
        v-if="!row.external && storage?.report && row.added && row.removable && !file"
        class="ib sm"
        :aria-label="tr('Remove {name}', { name: row.name })"
        :title="tr('Remove this plugin')"
        :disabled="storage.locked"
        @click="api.remove(row.id)"
      >
        <Icon name="trash" />
      </button>
    </div>
    <ModelFiles
      v-if="storage && file && !row.running"
      :file="file"
      :storage="storage"
      :lang="storage.lang"
    />
  </div>
</template>
<style scoped>
.setup-progress {
  display: block;
  width: 100%;
  max-width: 360px;
  height: 6px;
  margin: 6px 0 2px;
  accent-color: var(--accent);
}
.outcome {
  display: block;
  margin-top: 4px;
  font-size: 12px;
}
</style>
