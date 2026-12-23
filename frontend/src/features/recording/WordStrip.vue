<script setup lang="ts">
import { tr } from '../../api/shared'
import type { Recording } from './controller'
const props = defineProps<{ v: Recording }>()
function marks(segments: { kind: string }[], selected: boolean) {
  if (!segments.length) return
  const colors = props.v.colors
  return {
    backgroundColor: selected
      ? ''
      : 'color-mix(in srgb, ' + colors[segments[0].kind] + ' 14%, transparent)',
    boxShadow: segments.map((o, i) => 'inset 0 -' + 2 * (i + 1) + 'px 0 ' + colors[o.kind]).join(','),
  }
}
</script>
<template>
  <div
    class="ed-script"
    id="edscript"
    role="group"
    :aria-label="tr('The words: select some, or a place between them')"
  >
    <template v-for="p in v.parts" :key="p.a">
      <button
        v-for="op in p.pills"
        :key="op.k"
        type="button"
        class="pill"
        :class="['k-' + op.kind, { cur: v.form?.idx === op.k, emo: op.say || op.emo }]"
        :data-k="op.k"
        :title="v.operations[op.k].desc"
      >
        {{
          op.kind === 'pause'
            ? (op.act === 'red' ? '⏩ ' : '⏸ ') + v.pauses[(op.level || 1) - 1]
            : (op.kind === 'insert' ? '+ ' : '') + op.text
        }}
      </button>
      <button
        v-if="v.slots.has(p.a) && !p.pills.some((o) => o.kind !== 'replace')"
        type="button"
        class="slot"
        :class="{ sel: v.sel?.p === p.a }"
        :data-p="p.a"
        :aria-label="tr('Between “{a}” and “{b}”', { a: p.before, b: p.after })"
        :title="tr('A pause or new words here')"
      />
      <button
        v-for="op in p.badges"
        :key="'b' + op.k"
        type="button"
        class="tagn"
        :class="{ cur: v.form?.idx === op.k }"
        :data-k="op.k"
        :style="{ background: v.colors[op.kind] }"
        :aria-label="tr('Edit {n}: {kind}', { n: op.k + 1, kind: v.names[op.kind] })"
        :title="v.operations[op.k].desc"
      >
        {{ op.k + 1 }}
      </button>
      <span
        v-if="p.text"
        class="pc"
        :class="{ sel: p.selected, mk: p.covers.length, strike: p.strike }"
        :data-a="p.a"
        :data-b="p.b"
        :style="marks(p.covers, p.selected)"
        >{{ p.text }}</span
      >
    </template>
  </div>
</template>
