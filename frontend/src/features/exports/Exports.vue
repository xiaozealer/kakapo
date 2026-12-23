<script setup lang="ts">
import { ChevronRight, Download, Ellipsis, FolderOpen, Pause, Play, Music2 } from '@lucide/vue'
import { computed, ref, watch, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { editor } from '../../api/editor'
import { recordings as api, type Group } from '../../api/exports'
import { useStudio } from '../../stores/studio'
import { filterGroups } from './catalog'
const { t } = useI18n()
const studio = useStudio()
const state = computed(() => studio.exports),
  stale = ref(false),
  sort = ref('folder')
const groups = computed(() => filterGroups(state.value.groups, state.value.query, stale.value, sort.value))
const open = (g: Group) =>
  !!state.value.query.trim() ||
  stale.value ||
  !state.value.folded.has(g.key) ||
  g.items.some((i) => i.id === state.value.active)
watch(state, api.sync, { flush: 'post' })
onMounted(api.sync)
const vFocus = {
  mounted(el: HTMLInputElement) {
    el.focus()
    el.select()
  },
}
</script>
<template>
  <div v-if="state.loading" class="empty"><span class="spin"></span></div>
  <div v-else-if="!state.groups.length" class="empty">
    <Music2 :size="36" />
    <h3>{{ t('empty') }}</h3>
    <p>{{ t('exportHelp') }}</p>
  </div>
  <div v-else class="ex-list">
    <div class="filters">
      <label><input type="checkbox" v-model="stale" /> {{ t('filter') }}</label>
      <select class="field" v-model="sort" :aria-label="t('sort')">
        <option value="folder">{{ t('folder') }}</option>
        <option value="recent">{{ t('recent') }}</option>
        <option value="name">{{ t('name') }}</option>
      </select>
    </div>
    <p v-if="!groups.length" class="empty">{{ t('noResults') }}</p>
    <section v-for="group in groups" :key="group.key">
      <div class="ex-book">
        <button class="heading" :aria-expanded="open(group)" @click="api.fold(group.key)">
          <ChevronRight :size="15" /><b>{{ group.title || t('other') }}</b
          ><span>{{ group.items.length }}</span>
        </button>
        <template v-if="group.book">
          <a class="btn" :href="'/api/exports/book/' + encodeURIComponent(group.book) + '/zip'" download
            ><Download :size="14" />{{ t('zip') }}</a
          >
          <button v-if="group.folder" class="btn" @click="api.reveal(group.book, group.folder)">
            <FolderOpen :size="14" />{{ state.folder }}
          </button>
        </template>
        <button v-if="group.project" class="btn" @click="editor.project(group.project)">
          {{ t('openProject') }}
        </button>
      </div>
      <template v-if="open(group)">
        <div
          v-for="item in group.items"
          :key="item.id"
          class="ex-row"
          :class="{ on: state.active === item.id }"
        >
          <div class="top">
            <button
              class="ib play"
              :aria-label="t(state.playing && state.active === item.id ? 'pause' : 'play')"
              @click="api.play(item.id)"
            >
              <Pause v-if="state.playing && state.active === item.id" :size="16" /><Play
                v-else
                :size="16"
              />
            </button>
            <div class="nm">
              <div class="tt">
                <input
                  v-if="state.renaming === item.id"
                  class="field ex-name"
                  v-focus
                  id="ex-name"
                  :aria-label="t('title')"
                  :value="item.title"
                  @keydown="api.key"
                  @blur="api.rename(item.id, $event)"
                />
                <span v-else class="t">{{
                  item.kind === 'book' ? item.name.replace(/\.mp3$/i, '') : item.title
                }}</span>
                <span v-if="item.stale" class="ex-stale">{{ t('stale') }}</span>
              </div>
              <div class="meta">
                {{ api.size(item.bytes) }} · {{ api.date(item.made) }} {{ state.kind[item.kind] }}
              </div>
            </div>
            <button
              v-if="item.kind === 'book'"
              class="btn"
              :disabled="item.stale && !!state.busy"
              @click="item.stale ? api.again(item.id) : api.open(item.id)"
            >
              {{ t(item.stale ? 'again' : 'open') }}
            </button>
            <a class="ib" :href="item.url" :download="item.name" :aria-label="t('download')"
              ><Download :size="16"
            /></a>
            <button
              class="ib"
              aria-haspopup="menu"
              :aria-label="t('more')"
              @click="api.menu(item.id, $event)"
            >
              <Ellipsis :size="17" />
            </button>
          </div>
          <template v-if="state.active === item.id">
            <div class="ex-seek">
              <span id="ex-t">0:00</span
              ><input
                type="range"
                id="ex-pos"
                min="0"
                max="1"
                step="0.1"
                :aria-label="t('position')"
                @input="api.seek"
              /><span id="ex-d">0:00</span>
            </div>
            <div id="ex-line" class="ex-line" hidden></div>
          </template>
        </div>
      </template>
    </section>
  </div>
</template>
<style scoped>
.filters,
.heading {
  display: flex;
  gap: 10px;
  align-items: center;
}
.filters {
  justify-content: flex-end;
  font-size: 12px;
  color: var(--label2);
}
.heading {
  flex: 1;
  min-width: 0;
  border: none;
  background: none;
  text-align: left;
  padding: 6px 0;
}
.heading b {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.heading span {
  color: var(--label2);
  font-weight: 400;
}
.heading[aria-expanded='true'] svg {
  transform: rotate(90deg);
}
.heading svg {
  flex: none;
}
.ex-book {
  flex-wrap: wrap;
}
.top .play {
  color: var(--accent-text);
  background: var(--sel);
  border-radius: 50%;
}
</style>
