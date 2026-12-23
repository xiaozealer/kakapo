<script setup lang="ts">
import { watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { openPreferences } from './features/models/preferences'
import { Cpu, Keyboard, Settings } from '@lucide/vue'
import mark from '../../src/kakapo/studio/icon.svg'
import Library from './features/library/Library.vue'
import Cast from './features/voices/Cast.vue'
import Assistant from './features/assistant/Assistant.vue'
import RepairQueue from './features/production/RepairQueue.vue'
import { selection } from './features/production/repairs'
import Workspace from './features/production/Workspace.vue'
import StartChapter from './features/chapters/StartChapter.vue'
import Exports from './features/exports/Exports.vue'
import { useStudio } from './stores/studio'
import { editor } from './api/editor'
const studio = useStudio(),
  { t, locale } = useI18n()
watch(
  () => studio.lang,
  (lang) => (locale.value = lang),
)
</script>
<template>
  <Teleport to=".side-top"
    ><div class="brand"><img :src="mark" width="26" height="26" alt="" /> Kakapo</div></Teleport
  >
  <Teleport to="#projlist"><Library /></Teleport>
  <Teleport to="#cast"><Cast /></Teleport>
  <Workspace />
  <Assistant />
  <Teleport to="body">
    <RepairQueue v-if="selection" :request="selection" @close="selection = undefined" />
  </Teleport>
  <Teleport to="#studio-start"><StartChapter /></Teleport>
  <Teleport to="#exbody"><Exports /></Teleport>
  <Teleport to="#studio-shortcuts">
    <button @click="editor.models()"><Cpu :size="15" />{{ t('models') }}</button>
    <button
      id="studio-settings"
      :title="studio.lang === 'zh' ? '设置' : 'Settings'"
      @click="openPreferences()"
    >
      <Settings :size="15" />{{ studio.lang === 'zh' ? '设置' : 'Settings' }}
    </button>
    <button :title="t('shortcuts')" :aria-label="t('shortcuts')" @click="editor.keys">
      <Keyboard :size="16" />
    </button>
  </Teleport>
</template>
