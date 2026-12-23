<script setup lang="ts">
import { Pause, Play, X } from '@lucide/vue'
import { ref, computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useStudio } from '../../stores/studio'
import { editor } from '../../api/editor'
const studio = useStudio(),
  query = ref('')
const { t } = useI18n()
const voices = computed(() =>
  studio.cast.filter((v) =>
    (v.name + ' ' + v.title).toLowerCase().includes(query.value.trim().toLowerCase()),
  ),
)
</script>
<template>
  <li v-if="studio.cast.length > 5 || query" class="filter">
    <input
      type="search"
      class="field"
      v-model="query"
      :placeholder="t('voiceFilter')"
      :aria-label="t('voiceFilter')"
    />
  </li>
  <li v-for="v in voices" :key="v.name" class="voice">
    <button
      class="vopen"
      :title="[v.title, v.meta].join(' · ')"
      :aria-label="t('clips', { name: v.title })"
      @click="editor.refs(v.name)"
    >
      <span class="av" :style="{ background: v.tint }">{{ Array.from(v.title)[0]?.toUpperCase() }}</span>
      <span class="vmeta"
        ><span class="vn">{{ v.title }}</span
        ><span class="vs">{{ v.meta }}</span></span
      >
    </button>
    <button
      class="ib sm hov"
      :title="t('remove', { name: v.title })"
      :aria-label="t('remove', { name: v.title })"
      @click="editor.remove(v.name)"
    >
      <X :size="14" />
    </button>
    <button
      class="ib preview"
      :disabled="!v.sample"
      :aria-label="v.sample && studio.audio === v.sample ? t('pause') : t('sample', { name: v.title })"
      @click="v.sample && editor.sample(v.sample)"
    >
      <Pause v-if="v.sample && studio.audio === v.sample" :size="13" /><Play v-else :size="13" />
    </button>
  </li>
  <li v-if="!voices.length" class="side-empty">{{ t(query ? 'noResults' : 'emptyCast') }}</li>
</template>
<style scoped>
.voice {
  gap: 4px;
  padding-block: 8px;
}
.preview {
  border: 1px solid var(--sep);
  border-radius: 50%;
  width: 25px;
  height: 25px;
  color: var(--accent-text);
}
.filter {
  padding: 4px 7px;
}
.field {
  width: 100%;
}
.av {
  width: 30px;
  height: 30px;
}
.vs {
  font-size: 11px;
}
</style>
