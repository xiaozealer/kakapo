<script setup lang="ts">
import { computed, ref } from 'vue'
import ModelFiles from './ModelFiles.vue'
import LocalServer from './LocalServer.vue'
import type { Storage } from './modelStorage'
import SpeechPreview from './SpeechPreview.vue'
import { ChevronRight } from '@lucide/vue'
import { tr } from '../../api/shared'
import Icon from '../../components/Icon.vue'
import { commands as api, type ModelRow } from './catalog'
const props = defineProps<{
  row: ModelRow
  showId?: boolean
  busy: boolean
  sourceUrl?: string
  storage?: Storage
  missingRuntime?: string
}>()
const emit = defineEmits<{ setupRuntime: [runtime: string] }>()
const file = computed(() => props.storage?.index.plugins.get(props.row.id))
const open = ref(false)
const selecting = ref(false)
async function narrate(speech: string) {
  selecting.value = true
  try {
    await api.narrate(speech)
  } finally {
    selecting.value = false
  }
}
</script>
<template>
  <div class="gr setrow" :data-plugin="row.id">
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
      <span class="hint" v-if="showId">{{ row.id }}</span>
      <template v-if="!file || open">
        <slot name="badges" />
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
        :server="row.server"
        :busy="busy"
        :active="row.action === 'current'"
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
        v-else-if="row.action === 'narrate' && row.speech"
        class="btn"
        :disabled="selecting"
        @click="narrate(row.speech)"
      >
        {{ tr('Use for narration') }}
      </button>
      <button v-else-if="row.action === 'use'" class="btn" @click="api.use(row.id)">{{ tr('Use') }}</button>
      <button
        v-else-if="row.action === 'setup'"
        class="btn"
        :class="{ primary: row.primary }"
        :disabled="busy"
        @click="api.setup(row.id)"
      >
        {{ tr(row.fetches ? 'Download' : 'Set Up') }}
      </button>
      <span v-else-if="row.action" class="ok"
        ><Icon name="check" />{{
          tr(row.action === 'current' ? 'In use' : row.model ? 'Installed' : 'Ready')
        }}</span
      >
      <button
        v-if="storage?.report && row.added && row.removable && !file"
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
</style>
