<script setup lang="ts">
import { BookOpen, ChevronRight, Files, AudioLines, Plus, Check, FileText } from '@lucide/vue'
import { reactive, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useStudio } from '../../stores/studio'
import { editor, action, get } from '../../api/editor'
import { attention } from '../production/inbox'
const studio = useStudio()
const { t } = useI18n()
const failedCovers = reactive(new Set<string>())
const badge = (count: number) => (studio.lang === 'zh' ? `${count} 条需要复听` : `${count} to review`)
let current: Element | null
watch(
  () => studio.library,
  () => {
    const active = get('projlist').querySelector('[aria-current=page]')
    if (active && active !== current) active.scrollIntoView({ block: 'nearest' })
    current = active
  },
  { flush: 'post' },
)
</script>
<template>
  <p v-if="studio.library.error" role="alert">{{ studio.library.error }}</p>
  <template v-for="item in studio.library.items" :key="item.kind + item.key">
    <button
      v-if="item.kind === 'project'"
      class="sitem pj-item entry"
      :data-pid="item.key"
      :aria-current="item.active ? 'page' : undefined"
      :title="item.title"
      @click.stop="editor.project(item.key)"
    >
      <AudioLines :size="16" /><span class="t">{{ item.title }}</span
      ><span class="count">{{ item.duration }}</span>
      <span
        v-if="attention(item.key)"
        class="review-badge"
        :aria-label="badge(attention(item.key))"
        :title="badge(attention(item.key))"
        >{{ attention(item.key) }}</span
      >
    </button>
    <template v-else>
      <button
        class="sitem entry"
        :class="{
          illustrated:
            item.kind === 'book' &&
            item.cover &&
            !failedCovers.has(item.key) &&
            item.chapters.some((chapter) => chapter.active),
        }"
        :title="item.kind === 'own' ? t('own') : item.title"
        :aria-expanded="item.open"
        :data-bid="item.kind === 'book' ? item.key : undefined"
        @click="item.kind === 'own' ? editor.foldOwn() : editor.foldBook(item.key)"
      >
        <span v-if="item.kind === 'book' && item.cover && !failedCovers.has(item.key)" class="jacket">
          <img v-if="item.open" class="backdrop" :src="item.cover" loading="lazy" alt="" />
          <img :src="item.cover" loading="lazy" alt="" @error="failedCovers.add(item.key)" />
        </span>
        <component v-else :is="item.kind === 'own' ? Files : BookOpen" :size="16" />
        <span class="crop">{{ item.kind === 'own' ? t('own') : item.title }}</span>
        <span class="count">{{ item.kind === 'own' ? item.count : item.done + ' / ' + item.count }}</span>
        <ChevronRight class="arrow" :size="13" />
      </button>
      <div v-if="item.open" class="children">
        <button
          v-for="ch in item.chapters"
          :key="ch.n"
          class="sitem child"
          :class="{ ownrow: item.kind === 'own' }"
          :data-n="ch.n"
          :title="ch.title"
          :aria-current="ch.active ? 'page' : undefined"
          @click.stop="item.kind === 'own' ? editor.own(ch.n) : editor.read(item.key, ch.n)"
        >
          <Check v-if="ch.done" :size="14" /><FileText v-else :size="14" />
          <span class="crop">{{ ch.title }}</span><span class="count">{{ ch.count || '' }}</span>
          <span
            v-if="attention(item.key, ch.n)"
            class="review-badge"
            :aria-label="badge(attention(item.key, ch.n))"
            :title="badge(attention(item.key, ch.n))"
            >{{ attention(item.key, ch.n) }}</span
          >
        </button>
      </div>
      <button
        v-if="item.open"
        class="sitem create"
        @click="item.kind === 'own' ? action('new-own') : editor.manage(item.key)"
      >
        <component :is="item.kind === 'own' ? Plus : BookOpen" :size="14" />{{
          item.kind === 'own' ? t('newChapter') : t('chapters')
        }}
      </button>
    </template>
  </template>
</template>
<style scoped>
/* Keep the bank and first cast members in reach as more projects are added.
   Shorter windows can scroll the whole sidebar independently of the library. */
:global(.studio-vue #projlist) {
  max-height: min(60vh, max(198px, 100vh - 512px));
}
.entry {
  font-weight: 550;
  height: 35px;
}
.entry svg {
  color: var(--accent-text);
  flex: none;
}
.review-badge {
  flex: none;
  min-width: 17px;
  padding: 1px 4px;
  border-radius: 6px;
  font-size: 11px;
  font-weight: 600;
  line-height: 15px;
  text-align: center;
  font-variant-numeric: tabular-nums;
  color: var(--accent-text);
  background: color-mix(in srgb, var(--accent) 11%, transparent);
}
.jacket,
.entry img {
  width: 16px;
  height: 22px;
  border-radius: 3px;
  object-fit: cover;
}
.jacket {
  flex: none;
}
.entry .backdrop {
  display: none;
}
@media (min-height: 760px) and (min-width: 1100px) {
  .sitem.entry.illustrated {
    height: auto;
    padding-block: 8px;
    flex-wrap: wrap;
    row-gap: 10px;
  }
  .illustrated .jacket {
    position: relative;
    display: flex;
    flex: 0 0 100%;
    align-items: center;
    justify-content: center;
    height: clamp(86px, 12vh, 126px);
    background: var(--fill);
    border-radius: 9px;
    overflow: hidden;
  }
  .illustrated .jacket img {
    position: relative;
    height: 100%;
    width: 100%;
    object-fit: contain;
  }
  .illustrated .jacket .backdrop {
    position: absolute;
    display: block;
    inset: 0;
    filter: blur(16px);
    transform: scale(1.3);
    object-fit: cover;
    opacity: 0.78;
  }
  .illustrated .crop {
    flex: 1;
    min-width: 0;
  }
}
.crop {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.entry .arrow {
  color: var(--label2);
}
[aria-expanded='true'] .arrow {
  transform: rotate(90deg);
}
.children {
  max-height: 32vh;
  overflow: auto;
  margin-left: 14px;
  border-left: 1px solid var(--sep);
  padding-left: 6px;
}
.child {
  height: 31px;
  font-size: 12.5px;
}
.child svg {
  flex: none;
  color: var(--label2);
}
.child[aria-current] svg {
  color: inherit;
}
.create {
  font-size: 12px;
  color: var(--accent-text);
  padding-left: 28px;
  margin-block: 2px 5px;
}
</style>
