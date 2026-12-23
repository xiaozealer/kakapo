<script setup lang="ts">
import { ref, watch } from 'vue'
import { AudioLines, Music2, Volume2 } from '@lucide/vue'
import { displayedSpan, waveRange, rangeLabel } from '../assistant/waveRange'
import { lang, tr } from '../../api/shared'
import Icon from '../../components/Icon.vue'
import TrackLevel from './TrackLevel.vue'
import { narrationWaves } from './chapterWaves'
import { control as api, type TimelineView } from './controller'
const props = defineProps<{ view: TimelineView }>()
const inner = ref<HTMLElement>()
const guide = ref<HTMLElement>()
const time = ref<HTMLElement>()
// Update only the guide. Hovering must never seek, select or redraw the clips.
watch(
  inner,
  (surface, _, cleanup) => {
    if (!surface) return
    const box = surface.parentElement!
    let pointer: number | undefined
    function place() {
      const view = props.view
      if (pointer === undefined || view.kind !== 'tracks') return
      const x = pointer - box.getBoundingClientRect().left - view.header
      const offset = box.scrollLeft + x
      const width = box.clientWidth - view.header
      if (x < 0 || x >= width || offset >= view.width) return hide()
      const line = guide.value!
      const label = time.value!
      line.style.left = view.header + offset + 'px'
      label.textContent = api.time(offset / view.pps)
      label.style.left = box.scrollLeft + Math.min(x + 7, Math.max(0, width - 70)) + 'px'
      line.hidden = label.hidden = false
    }
    function hide() {
      pointer = undefined
      if (guide.value) guide.value.hidden = true
      if (time.value) time.value.hidden = true
    }
    function hover(e: PointerEvent) {
      if (e.pointerType === 'touch' || e.buttons || (e.target as Element).closest('.pj-addrow'))
        return hide()
      pointer = e.clientX
      place()
    }
    surface.addEventListener('pointermove', hover)
    surface.addEventListener('pointerleave', hide)
    surface.addEventListener('pointerdown', hide)
    box.addEventListener('scroll', place)
    cleanup(() => {
      surface.removeEventListener('pointermove', hover)
      surface.removeEventListener('pointerleave', hide)
      surface.removeEventListener('pointerdown', hide)
      box.removeEventListener('scroll', place)
    })
  },
  { flush: 'post' },
)

const vWave = { mounted: api.paint }
const vNarration = narrationWaves()
function nameKey(event: KeyboardEvent, name: string) {
  const input = event.target as HTMLInputElement
  if (event.key === 'Escape') input.value = name
  if (!event.isComposing && ['Enter', 'Escape'].includes(event.key)) input.blur()
}
function gainKey(e: KeyboardEvent, id: string, value: number) {
  const delta =
    e.key === 'ArrowUp' || e.key === 'ArrowRight'
      ? 0.5
      : e.key === 'ArrowDown' || e.key === 'ArrowLeft'
        ? -0.5
        : 0
  if (!delta && e.key !== 'Home' && e.key !== 'Enter') return
  e.preventDefault()
  e.stopPropagation()
  api.clipGain(id, delta ? Math.max(-60, Math.min(24, value + delta)) : 0)
}
</script>
<template>
  <div v-if="view.kind === 'message'" class="small ab-msg">
    {{ view.message }}<span v-if="!view.message" class="spin" />
  </div>
  <div v-else-if="view.kind === 'error'" class="empty">
    <template v-if="view.message"
      ><Icon name="warn" />
      <h3>{{ tr('Could not open the project') }}</h3>
      <p>{{ view.message }}</p>
      <button class="btn" @click="api.reload">{{ tr('Try Again') }}</button></template
    >
    <span v-else class="spin" />
  </div>
  <label v-else-if="view.kind === 'import'" class="ev-empty">
    <Icon name="wave" /><b>{{ tr('Import audio or video to begin') }}</b>
    <span>{{
      view.message ||
      tr(
        'Drop files here, or choose them. Each file becomes a clip on a track of its own; a video is shown above the timeline and kept in step with it.',
      )
    }}</span>
    <span v-if="view.error" class="warn">{{ view.error }}</span>
    <span class="btn primary"><Icon name="plus" />{{ tr('Import…') }}</span>
    <input type="file" class="vh" multiple :accept="api.accept()" @change="api.importFiles" />
  </label>
  <div
    v-else
    ref="inner"
    class="pj-inner"
    :class="{ chapter: view.prefix === 'ab' }"
    :style="{ width: view.header + view.width + 'px' }"
  >
    <div class="pj-ruler">
      <div class="pj-corner">
        <span v-if="view.prefix === 'ab'">{{ lang() === 'zh' ? '时间' : 'Time' }}</span>
      </div>
      <div
        class="pj-ticks"
        :style="{ width: view.width + 'px' }"
        :title="tr('Click or drag to move the playhead')"
      >
        <span v-for="tick in view.ticks" :key="tick.x" class="pj-tick" :style="{ left: tick.x + 'px' }">
          {{ tick.label }}
        </span>
        <span ref="time" class="cursor-time" hidden aria-hidden="true" />
        <span class="pj-knob" :id="view.prefix + 'knob'" />
      </div>
    </div>
    <div
      v-if="view.narration.length"
      class="pj-row pk-dialogue ab-narr"
      :class="{ quiet: view.voiceQuiet }"
    >
      <div class="pj-th">
        <div class="pj-thtop">
          <Volume2 :size="15" />
          <span class="ab-tn">{{ tr('Narration') }}</span>
          <span class="count">{{ view.count }}</span>
        </div>
      </div>
      <div class="pj-lane" :style="{ width: view.width + 'px' }">
        <div
          v-for="(line, i) in view.narration"
          :key="i"
          class="pj-clip ab-ln"
          :class="{ est: line.estimated, on: line.selected, wide: line.width >= 125 }"
          :data-line="i"
          role="button"
          :tabindex="line.selected ? 0 : -1"
          :aria-pressed="line.selected"
          :style="{ left: line.left + 'px', width: line.width + 'px', '--k': line.color }"
          :title="line.title"
          :aria-label="line.label"
        >
          <svg
            v-if="line.wave && line.width >= 8"
            v-narration="{ id: line.wave, width: line.width }"
            class="line-wave"
            aria-hidden="true"
            preserveAspectRatio="none"
          >
            <path stroke="currentColor" stroke-width="1.5" />
          </svg>
          <span class="lb"
            ><b v-if="line.voice && line.width >= 125">{{ line.voice }}</b
            >{{ line.words }}</span
          >
        </div>
      </div>
    </div>
    <div
      v-for="r in view.rows"
      :key="r.id"
      class="pj-row"
      :class="['pk-' + (r.kind || 'dialogue'), { locked: r.locked, quiet: r.quiet }]"
      :data-tid="r.id"
      :style="{ '--lanes': r.lanes }"
    >
      <div class="pj-th" :title="r.description">
        <div class="pj-thtop">
          <span v-if="r.locked" class="pj-lock" :aria-label="tr('Locked')"><Icon name="lock" /></span>
          <button
            v-else-if="view.movable"
            class="pj-grip"
            :title="tr('Drag to move the track up or down (or ↑ ↓)')"
            :aria-label="tr('Move the track “{name}”', { name: r.name })"
          >
            <Icon name="grip" />
          </button>
          <small v-if="r.prefix" class="pj-number">{{ r.prefix }}</small>
          <label class="pj-track-label" :title="r.prefix + r.name">
            <span aria-hidden="true">{{ r.name }}</span>
            <input
              class="pj-tname"
              :title="r.prefix + r.name"
              :readonly="!!r.locked"
              :tabindex="r.locked ? -1 : 0"
              :value="r.name"
              :aria-label="tr('Name of the track')"
              spellcheck="false"
              maxlength="60"
              @change="
                api.update(view.prefix, r.id, {
                  name: ($event.target as HTMLInputElement).value.trim() || r.name,
                })
              "
              @keydown="nameKey($event, r.name)"
            />
          </label>
          <template v-if="!r.locked">
            <button
              class="pj-ms"
              :class="{ on: r.mute }"
              :aria-pressed="!!r.mute"
              :aria-label="tr('Mute')"
              :title="tr('Mute')"
              @click="api.update(view.prefix, r.id, { mute: !r.mute })"
            >
              {{ tr('mute|M') }}
            </button>
            <button
              class="pj-ms solo"
              :class="{ on: r.solo }"
              :aria-pressed="!!r.solo"
              :disabled="!r.canSolo"
              :aria-label="
                view.prefix === 'ab' ? (lang() === 'zh' ? '独听' : 'Solo ') + r.name : tr('Solo')
              "
              :title="
                view.prefix === 'ab'
                  ? lang() === 'zh'
                    ? '仅试听此音轨，不影响导出'
                    : 'Hear this layer alone during playback. Export stays unchanged.'
                  : tr('Solo: hear only the soloed tracks')
              "
              @click="api.update(view.prefix, r.id, { solo: !r.solo })"
            >
              {{ tr('solo|S') }}
            </button>
            <button
              class="ib sm pj-tdel"
              :title="tr('Delete the track')"
              :aria-label="tr('Delete the track')"
              @click="api.remove(r.id)"
            >
              <Icon name="trash" />
            </button>
          </template>
        </div>
        <div v-if="r.locked" class="pj-locknote">{{ r.description }}</div>
        <TrackLevel
          v-else
          :db="r.gain"
          :label="tr('Level of the track')"
          @change="api.update(view.prefix, r.id, { gain_db: $event })"
        />
        <button
          v-if="
            r.lanes > 1 &&
            !r.locked &&
            !r.hidden &&
            r.layout === 'anchored' &&
            r.clips.every((c) => c.editableAudio)
          "
          class="btn pj-unstack"
          :title="tr('Move overlapping clips onto independent tracks')"
          @click="api.unstack(r.id)"
        >
          <Icon name="tracks" />{{ tr('Unstack all') }}
        </button>
      </div>
      <div class="pj-lane" :style="{ width: view.width + 'px' }">
        <div
          v-for="c in r.clips"
          :key="c.id"
          class="pj-clip"
          :class="[c.state, { on: c.selected, 'clip-muted': c.muted }]"
          :data-cid="c.id"
          tabindex="0"
          role="button"
          :aria-pressed="c.selected"
          :style="{ left: c.left + 'px', width: c.width + 'px', '--lane': c.lane }"
          :title="
            [
              c.title,
              c.editableAudio && tr('Right-click to edit with AI'),
              c.editableAudio && tr('Shift-drag to select time on this clip'),
              displayedSpan(c.id) && waveRange && rangeLabel(waveRange),
            ]
              .filter(Boolean)
              .join(' · ')
          "
        >
          <span v-if="!r.locked" class="pj-edge l" data-edge="l" :title="tr('Drag to trim the start')" />
          <canvas
            v-wave
            :key="[c.key, c.from, c.duration, c.width].join(':')"
            :data-key="c.key"
            :data-from="c.from"
            :data-len="c.duration"
          />
          <span v-if="c.fade" class="pj-fade" :style="{ width: c.fade + 'px' }" :title="c.fadeTitle" />
          <span
            v-if="c.editableAudio && r.layout === 'anchored' && !r.hidden"
            class="pj-handle"
            :title="c.name + ' · ' + tr('Drag to move the clip')"
          >
            <Icon name="grip" /><span v-if="c.isMuted">{{ tr('Muted') }} · </span
            ><span class="lb">{{ c.name }}</span>
          </span>
          <span v-else class="lb">{{ c.name }}</span>
          <span
            v-if="c.editableAudio && r.layout === 'anchored' && !r.hidden"
            class="pj-gain"
            role="slider"
            tabindex="0"
            aria-orientation="vertical"
            :title="tr('Drag up or down to change clip level. Double-click to reset.')"
            :aria-label="tr('Clip level') + ' · ' + c.name"
            aria-valuemin="-60"
            aria-valuemax="24"
            :aria-valuenow="c.gain"
            :aria-valuetext="api.level(c.gain)"
            :style="{ '--db': c.gain }"
            @keydown="gainKey($event, c.id, c.gain)"
            @dblclick.stop.prevent="api.clipGain(c.id, 0)"
          >
            <span>{{ api.level(c.gain) }}</span>
          </span>
          <div v-if="c.captions.length" class="pj-cap" aria-hidden="true">
            <span
              v-for="(s, j) in c.captions"
              :key="j"
              :class="{ on: s.active }"
              :data-s="s.start"
              :data-e="s.end"
              :style="{ left: s.left + 'px', width: s.width + 'px' }"
              :title="s.text"
              >{{ s.text }}</span
            >
          </div>
          <span
            v-if="displayedSpan(c.id) && waveRange"
            class="wave-span"
            :style="displayedSpan(c.id)"
            aria-hidden="true"
          >
            <small v-if="!c.captions.length">{{ rangeLabel(waveRange) }}</small>
          </span>
          <span v-if="!r.locked" class="pj-edge r" data-edge="r" :title="tr('Drag to trim the end')" />
        </div>
        <span v-if="view.empty && !r.locked" class="pj-hint">{{ tr('Drop audio here') }}</span>
      </div>
    </div>
    <div
      v-for="row in view.placeholders"
      :key="row.kind"
      class="pj-row"
      :class="'pk-' + row.kind"
      :data-kind="row.kind"
    >
      <div class="pj-th">
        <div class="pj-thtop">
          <Music2 v-if="row.kind === 'music'" :size="15" />
          <AudioLines v-else :size="15" />
          <span class="ab-tn">{{ row.name }}</span>
        </div>
      </div>
      <div class="pj-lane" :style="{ width: view.width + 'px' }">
        <span class="pj-hint">{{ tr('Add Audio… or drop a file here') }}</span>
      </div>
    </div>
    <div class="pj-addrow" v-if="view.add">
      <button class="linkbtn" :id="view.prefix + 'addtrack'" @click="api.add">
        <Icon name="plus" />{{ tr('Add Track') }}
      </button>
      <span class="pj-drop-label">{{ tr('Drop clip here for a new track') }}</span>
    </div>
    <div ref="guide" class="cursor-guide" hidden aria-hidden="true" />
    <div class="pj-playhead" :id="view.prefix + 'head'" />
  </div>
</template>
<style scoped>
.cursor-guide,
.cursor-time {
  position: absolute;
  pointer-events: none;
}
.cursor-guide {
  top: 0;
  bottom: 0;
  width: 1px;
  z-index: 4;
  background: var(--label2);
  box-shadow: 0 0 0 0.5px var(--win);
}
.cursor-time {
  top: 50%;
  transform: translateY(-50%);
  border-radius: 4px;
  padding: 2px 6px;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  line-height: 1.2;
  color: var(--win);
  background: var(--label);
}
.chapter .pj-corner,
.chapter .pj-thtop {
  display: flex;
  align-items: center;
  color: var(--label2);
  font-size: 12px;
  font-weight: 550;
}
.chapter .pj-corner {
  padding-left: 14px;
}
.chapter .count {
  margin-inline-start: auto;
  font-size: 11px;
  font-weight: 400;
  font-variant-numeric: tabular-nums;
}
.chapter .pj-ruler,
.chapter .pj-corner,
.chapter .pj-th {
  background: var(--solid-bar);
}
.chapter .pj-tick {
  color: var(--label2);
  padding-left: 5px;
  border-color: var(--sep);
}
.chapter .pj-knob,
.chapter .pj-playhead {
  background: var(--accent);
}
.chapter .pj-knob {
  height: 9px;
  bottom: 0;
  border-radius: 3px;
  clip-path: polygon(0 0, 100% 0, 100% 52%, 50% 100%, 0 52%);
}
.chapter .pj-playhead {
  width: 1.5px;
  box-shadow: 0 0 0 0.5px var(--win);
}
.chapter .pj-lane::before {
  content: '';
  pointer-events: none;
  position: absolute;
  inset: 5px 0;
  background: color-mix(in srgb, var(--fill) 65%, transparent);
  border-radius: 5px;
}
.chapter .pk-music {
  --k: #9460da;
}
.chapter .pk-effects {
  --k: #0a9489;
}
.chapter .pj-clip {
  border-radius: 4px;
}
.chapter .ab-ln {
  top: 5px;
  bottom: 5px;
  box-shadow: inset 0 0 0 0.5px color-mix(in srgb, var(--k) 24%, transparent);
}
.chapter .ab-ln:not(.est) {
  background: color-mix(in srgb, var(--k) 15%, var(--win));
}
.chapter .ab-ln.est {
  box-shadow: none;
  border-width: 1px;
}
.chapter .ab-ln.on,
.chapter .ab-ln:focus-visible {
  z-index: 1;
  box-shadow:
    inset 0 0 0 1.5px var(--k),
    0 0 0 1px var(--win);
}
.chapter .ab-ln:hover {
  background: color-mix(in srgb, var(--k) 21%, var(--win));
}
.chapter .ab-ln .lb {
  font-size: 11px;
  opacity: 1;
}
.chapter .ab-ln .lb b {
  font-weight: 600;
  margin-right: 6px;
}
.line-wave {
  position: absolute;
  width: calc(100% - 4px);
  height: calc(100% - 7px);
  left: 2px;
  bottom: 3.5px;
  color: color-mix(in srgb, var(--k) 85%, var(--label));
  pointer-events: none;
}
.wide .line-wave {
  height: calc(100% - 21px);
}
.chapter .ab-ln .line-wave[data-drawn] + .lb {
  display: none;
}
.chapter .ab-ln.wide .line-wave[data-drawn] + .lb {
  display: block;
  top: 2px;
  transform: none;
}
.wave-span {
  container: wave-selection / inline-size;
  position: absolute;
  inset-block: 0;
  pointer-events: none;
  background: color-mix(in srgb, var(--accent) 23%, transparent);
  border-inline: 2px solid var(--accent);
  box-sizing: border-box;
  overflow: hidden;
}
.wave-span small {
  position: absolute;
  bottom: 0;
  display: block;
  margin-inline: 1px;
  width: fit-content;
  max-width: 100%;
  white-space: nowrap;
  font-size: 10px;
  font-weight: 600;
  padding: 2px 4px;
  font-variant-numeric: tabular-nums;
  background: var(--accent);
  color: var(--on-accent);
  border-radius: 4px 4px 0 0;
}
@container wave-selection (max-width: 116px) {
  .wave-span small {
    display: none;
  }
}
</style>
