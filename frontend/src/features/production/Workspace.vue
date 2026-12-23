<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import {
  AlignLeft,
  Headphones,
  SlidersHorizontal,
  Sparkles,
  X,
  Inbox,
  PanelsTopLeft,
  Pause,
  Play,
  SkipBack,
  SkipForward,
} from '@lucide/vue'
import { useStudio } from '../../stores/studio'
import { editor, get } from '../../api/editor'
import ChapterTools from '../chapters/ChapterTools.vue'
import RecordingReview from '../recording/RecordingReview.vue'
import OutputReview from '../reviewer/OutputReview.vue'
import ReviewInbox from './ReviewInbox.vue'
import TimelineDivider from './TimelineDivider.vue'
import MixDesk from './MixDesk.vue'
import SceneScore from './SceneScore.vue'
import SceneCopy from './SceneCopy.vue'
import { page, reviewClip, reviewOutput as output } from '../assistant/scope'
import { production, strip } from './workspace'
import {
  activeReview,
  recordProject,
  reconcile,
  reports,
  unresolved,
  recordings,
  type ClipIssue,
} from './inbox'
import './production.css'
const studio = useStudio()
const ui = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
type Page = typeof page.value
const clip = ref('')
const inline = ref(false)
const mixer = ref(false)
const project = computed(() => studio.project)
const scene = ref<{ open: () => void }>()
const newScene = ref('')
const active = computed(() => (project.value ? 'project-' + project.value.id : studio.chapter.key))
const source = computed(() => {
  // Either snapshot can change the active chapter, including a return from a project.
  if (project.value || !studio.chapter.ready) return
  return production.source()
})
const rows = computed(() => studio.chapter.rows)
const index = computed(() => studio.selected)
const visible = computed(() => !!project.value || rows.value.length > 0 || !!unresolved.value)
const tabs = computed(
  () =>
    [
      { key: 'script', icon: AlignLeft, label: ui('Script', '台词') },
      { key: 'timeline', icon: PanelsTopLeft, label: ui('Timeline', '时间线') },
      { key: 'review', icon: Inbox, label: ui('Review', '复听') },
    ] as const,
)
const count = computed(() =>
  project.value ? recordings.value.get(project.value.id)?.issues.length : unresolved.value,
)
watch(
  source,
  (s) => {
    activeReview.value = s?.url || ''
    if (s) reconcile(s)
  },
  { immediate: true },
)
watch(active, () => {
  production.clearMonitor()
  mixer.value = false
  page.value = project.value ? 'timeline' : 'script'
  clip.value = ''
  output.value = false
})
watch(visible, (yes) => {
  if (!yes) page.value = 'script'
})
function change(next: Page) {
  if (page.value === next) return
  if (next === 'review') {
    production.clearMonitor()
    production.stop()
    if (project.value) clip.value = production.selection()
  }
  page.value = next
  if (!project.value) get('main').scrollTop = 0
}
watch(
  [page, active],
  async () => {
    document.body.dataset.workspace = page.value
    await nextTick()
    production.refresh()
  },
  { flush: 'post' },
)
watch(
  () => strip.value.open,
  (open) => {
    if (!open) mixer.value = false
  },
)
async function toggleMixer() {
  const row = document.getElementById('ln' + index.value)
  const before = row?.getBoundingClientRect()
  const pane = get('main')
  const wasVisible =
    before &&
    before.top >= get('chapter-tools').getBoundingClientRect().bottom &&
    before.bottom <= pane.getBoundingClientRect().bottom
  mixer.value = !mixer.value
  await nextTick()
  if (
    wasVisible &&
    mixer.value &&
    row &&
    row.getBoundingClientRect().bottom > pane.getBoundingClientRect().bottom
  ) {
    row.scrollIntoView({ block: 'nearest' })
  }
}
function showLine(i: number) {
  change('script')
  nextTick(() => editor.jump(i))
}
async function scoreCopy(id: string) {
  const address = source.value?.url
  if (!address) return
  if (await production.openScene(address, id)) newScene.value = id
}
watch(
  [scene, newScene],
  ([panel, id]) => {
    if (!panel || !id) return
    newScene.value = ''
    if (project.value?.id === id && page.value === 'timeline') panel.open()
  },
  { flush: 'post' },
)
async function showProject(id: string, key: string) {
  if (await production.openRecording(id)) {
    // pjLoad publishes its snapshot at the next paint.
    requestAnimationFrame(() => {
      if (project.value?.id !== id) return
      change('review')
      output.value = false
      clip.value = key
    })
  }
}
function showClip(id: string, at?: number) {
  change('timeline')
  nextTick(() => production.showClip(id, at))
}
function report(issues: ClipIssue[]) {
  const p = project.value
  if (p) recordProject(p.id, p.title, issues)
}
watch(
  () => studio.library,
  (library) => {
    // Deleted projects and books must no longer appear in the in-memory history.
    if (!studio.chapter.ready || library.error) return
    const ids = new Set(library.items.map((i) => i.key))
    if (library.projects) recordings.value = new Map([...recordings.value].filter(([id]) => ids.has(id)))
    const own = library.items.find((i) => i.kind === 'own')
    reports.value = new Map(
      [...reports.value].filter(([url]) => {
        const address = url.split('/')
        return address[3] === '000000000000'
          ? own?.chapters.some((c) => c.n === +address[5])
          : ids.has(address[3])
      }),
    )
  },
)
onUnmounted(() => {
  activeReview.value = ''
  output.value = false
  delete document.body.dataset.workspace
})
</script>
<template>
  <Teleport :to="project ? '#project-workspace' : '#chapter-tools'">
    <div v-if="visible" class="workspace-bar">
      <nav class="workspace-switch" :aria-label="ui('Workspace', '工作区')">
        <template v-for="tab in tabs" :key="tab.key">
          <button
            v-if="tab.key === 'review' || tab.key === (project ? 'timeline' : 'script')"
            :data-workspace="tab.key"
            :aria-pressed="page === tab.key"
            @click="change(tab.key)"
            :disabled="!!project && !project.ready && tab.key === 'review'"
          >
            <component :is="tab.icon" :size="14" />{{ tab.label
            }}<span v-if="tab.key === 'review' && count">{{ count }}</span>
          </button>
        </template>
      </nav>
      <button
        v-if="source && page === 'script' && rows.length"
        class="btn primary enhance-chapter"
        :title="
          ui(
            'Preview cinematic music, ambience and synchronized effects',
            '预览电影感配乐、环境声和同步音效',
          )
        "
        @click="production.enhance"
      >
        <Sparkles :size="14" aria-hidden="true" />{{ ui('Enhance with AI', 'AI 增强') }}
      </button>
      <ChapterTools v-if="page === 'script' && !project" v-model:inline="inline" />
      <nav
        v-else-if="page === 'review' && project"
        class="workspace-switch"
        :aria-label="ui('Review mode', '检查模式')"
      >
        <button :aria-pressed="!output" data-studio-command="review_issues" @click="output = false">
          {{ ui('Recording fixes', '录音修复') }}
        </button>
        <button :aria-pressed="output" data-studio-command="review_output" @click="output = true">
          {{ ui('Check an output', '检查输出') }}
        </button>
      </nav>
      <span v-else-if="page === 'review'" class="workspace-scope">{{
        ui('On this device', '仅限本机')
      }}</span>
      <span v-else-if="project" class="workspace-scope">{{ project.title }}</span>
      <SceneScore
        v-if="project?.ready && page === 'timeline'"
        ref="scene"
        :key="project.id"
        :project-id="project.id"
        :revision="project.revision"
      />
    </div>
  </Teleport>
  <Teleport to="#chapter-workbench">
    <ReviewInbox
      v-if="!project && page === 'review'"
      :source="source"
      @recording="showProject"
      @script="showLine"
    />
  </Teleport>
  <Teleport to="#strip-divider">
    <TimelineDivider v-if="strip.open && !project && rows.length" />
  </Teleport>
  <Teleport to="#strip-actions">
    <div v-if="!project && page === 'script' && rows.length" class="chapter-actions">
      <button
        v-if="strip.open"
        class="btn"
        id="mix-toggle"
        data-studio-command="toggle_mixer"
        aria-controls="chapter-mixer"
        :aria-expanded="mixer"
        :aria-label="ui('Mix controls', '混音控制')"
        :title="ui('Show levels, cues and voice preview', '显示音量、提示点和人声试听')"
        @click="toggleMixer"
      >
        <SlidersHorizontal :size="14" aria-hidden="true" /><span>{{ ui('Mix controls', '混音控制') }}</span>
      </button>
    </div>
  </Teleport>
  <Teleport to="#chapter-mixer">
    <MixDesk
      v-if="mixer && strip.open && !project && page === 'script'"
      :source="source"
      @script="showLine"
    >
      <SceneCopy
        v-if="source && rows.length"
        :key="source.url"
        :address="source.url"
        @created="scoreCopy"
      />
    </MixDesk>
  </Teleport>
  <Teleport to="#project-review">
    <OutputReview
      v-if="project?.ready && page === 'review' && output"
      :key="'output-' + project.id"
      :project-id="project.id"
      :kind="project.kind"
      :revision="project.revision"
      :clip-id="clip"
      @timeline="showClip"
      @selection="reviewClip = $event"
      @recording="
        (id) => {
          clip = id
          output = false
        }
      "
    />
    <RecordingReview
      v-else-if="project?.ready && page === 'review'"
      :key="project.id"
      :project-id="project.id"
      :revision="project.revision"
      :clip-id="clip"
      @report="report"
      @selection="reviewClip = $event"
      @timeline="showClip"
    />
  </Teleport>
  <Teleport to="#strip-transport">
    <div class="strip-controls" v-if="strip.open && rows.length && !project">
      <div class="strip-buttons">
        <button
          class="ib"
          :aria-label="ui('Previous line', '上一句')"
          :disabled="index === 0"
          data-studio-command="previous_line"
          @click="production.step(index - 1)"
        >
          <SkipBack :size="14" fill="currentColor" />
        </button>
        <button
          class="ib listen"
          :aria-label="strip.playing ? ui('Pause', '暂停') : ui('Audition selected line', '试听选中台词')"
          :disabled="!rows[index]?.ready && !strip.playing"
          data-studio-command="play_pause_workspace"
          @click="production.toggle(index)"
        >
          <Pause v-if="strip.playing" :size="13" fill="currentColor" /><Play
            v-else
            :size="13"
            fill="currentColor"
          />
        </button>
        <button
          class="ib"
          :aria-label="ui('Next line', '下一句')"
          :disabled="index >= rows.length - 1"
          data-studio-command="next_line"
          @click="production.step(index + 1)"
        >
          <SkipForward :size="14" fill="currentColor" />
        </button>
      </div>
      <div
        v-if="source && strip.backing"
        class="strip-monitor"
        role="group"
        :aria-label="ui('Playback only', '仅试听')"
      >
        <button
          class="btn"
          :aria-pressed="strip.narration"
          :aria-label="ui('Solo narration', '独听旁白')"
          :title="
            ui(
              'Hear just the narration. Click again to restore the mix. Export stays unchanged.',
              '仅听旁白。再次点击恢复混音，不影响导出。',
            )
          "
          data-studio-command="toggle_solo_narration"
          @click="production.soloNarration"
        >
          <Headphones :size="14" aria-hidden="true" /><span>{{ ui('Solo narration', '独听旁白') }}</span>
        </button>
        <button
          v-if="strip.solo"
          class="btn monitor-layer"
          :aria-label="ui('Stop soloing ', '停止独听') + strip.layer"
          data-studio-command="stop_solo"
          @click="production.clearMonitor"
        >
          <span>{{ ui('Solo · ', '独听 · ') + strip.layer }}</span><X :size="12" aria-hidden="true" />
        </button>
      </div>
    </div>
  </Teleport>
</template>
