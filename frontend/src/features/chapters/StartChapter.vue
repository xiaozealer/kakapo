<script setup lang="ts">
import { BookOpen, Mic, FolderOpen, AudioLines, FileText, LayoutTemplate } from '@lucide/vue'
import { useI18n } from 'vue-i18n'
import { useStudio } from '../../stores/studio'
import { action, editor } from '../../api/editor'
const { t } = useI18n()
const studio = useStudio()
</script>
<template>
  <div
    v-if="studio.chapter.ready && (studio.chapter.emptyBank || !studio.chapter.rows.length)"
    class="start"
  >
    <template v-if="studio.chapter.emptyBank">
      <div class="lead">
        <AudioLines />
        <h2>{{ t('start') }}</h2>
      </div>
      <p>{{ t(studio.chapter.rows.length ? 'restoreBank' : 'startBody') }}</p>
      <div class="options">
        <button class="btn primary" v-if="studio.chapter.starter" @click="editor.starters">
          {{ t('starter') }}
        </button>
        <button class="btn" @click="action('recvoice2')"><Mic :size="15" />{{ t('record') }}</button>
        <button class="btn" @click="action('addvoice2')"><FolderOpen :size="15" />{{ t('add') }}</button>
        <button class="btn" @click="action('bank-file')">{{ t('bank') }}</button>
      </div>
    </template>
    <template v-else-if="studio.chapter.mode === 'own'">
      <div class="lead">
        <FileText />
        <h2>{{ t('draft') }}</h2>
      </div>
      <p>{{ t('draftBody') }}</p>
      <div class="options">
        <button class="btn" @click="action('new-book')"><BookOpen :size="15" />{{ t('import') }}</button>
        <button class="btn" v-if="studio.library.projects" @click="action('new-tpl')">
          <LayoutTemplate :size="15" />{{ t('templates') }}
        </button>
      </div>
    </template>
    <template v-else-if="studio.chapter.mode === 'book'">
      <div class="lead">
        <BookOpen />
        <h2>{{ t('book') }}</h2>
      </div>
      <p>{{ t('bookBody') }}</p>
      <button class="btn primary" @click="editor.split">{{ t('split') }}</button>
    </template>
  </div>
</template>
<style scoped>
.start {
  padding: 24px 0 15px;
}
.lead,
.options {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.lead svg {
  color: var(--accent);
}
h2 {
  font-size: 23px;
  letter-spacing: -0.6px;
  font-weight: 650;
  margin: 0;
}
p {
  color: var(--label2);
  font-size: 14px;
  margin: 7px 0 17px;
}
.options button {
  min-height: 32px;
  padding-inline: 13px;
}
</style>
