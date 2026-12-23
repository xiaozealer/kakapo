<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { BookOpen, Undo2 } from '@lucide/vue'
import { tr } from '../../api/shared'
import { comparisonReasons } from './comparison'
import { revisions, type Kind, type MemorySource, type Note } from './memory'
import { ui } from './review'

const props = defineProps<{ source: MemorySource }>()
const emit = defineEmits<{ close: [] }>()
const { source } = props
const { cast, chapter, comparisons, undo } = source.data
const kinds: Record<Kind, string> = {
  performance: tr('Performance'),
  character: ui('Character', '人物性格'),
  arc: tr('Emotional arc'),
  relationship: tr('Relationship'),
  pronunciation: tr('Pronunciation'),
  transition: tr('Scene transition'),
}
const reasons = comparisonReasons(ui)
const role = (name: string) => (name === 'NARRATOR' ? tr('Narrator') : name)
const chapterName = (n: number) => ui('Chapter ' + n, '第 ' + n + ' 章')
const dialog = ref<HTMLDialogElement>()
const field = ref<HTMLTextAreaElement>()
const busy = ref(false)
const error = ref('')
const speaker = ref(source.speaker)
const term = ref<HTMLInputElement>()
const kind = ref<Kind>(source.pronunciation == null ? 'performance' : 'pronunciation')
const subject = ref(source.pronunciation ?? '')
const draft = ref('')
const specific = computed(() => kind.value === 'relationship' || kind.value === 'pronunciation')
const voices = computed(() => cast[speaker.value])
const notes = computed(() => source.data.notes.filter((r) => r.speaker === speaker.value))
const lastVoice = computed(() => notes.value.find((r) => r.voice))
const visibleNotes = ref(12)
watch(speaker, () => (visibleNotes.value = 12))
const subjects = computed(() =>
  Array.from(new Set(notes.value.filter((r) => r.kind === kind.value && r.subject).map((r) => r.subject))),
)
const rows = computed(() => revisions(notes.value, kind.value, subject.value))
const mine = computed(() => rows.value.find((r) => r.chapter === chapter))
const inherited = computed(() => rows.value.find((r) => r.chapter !== chapter))
const original = computed(() => mine.value?.note || '')
const dirty = computed(() => draft.value !== original.value)
const canStop = computed(() => !dirty.value && inherited.value?.note && (!mine.value || mine.value.note))
const reset = () => (draft.value = original.value)
watch(mine, reset, { immediate: true })
watch([speaker, kind], () => (subject.value = ''), { flush: 'sync' })

async function edit(row: Note) {
  kind.value = row.kind
  subject.value = row.subject || ''
  await nextTick()
  if (row.note) draft.value = row.note
  field.value?.focus()
}
function copyEarlier() {
  draft.value = inherited.value?.note ?? ''
  field.value?.focus()
}
async function submit(action: 'save' | 'stop' | 'undo') {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    if (action === 'undo' && undo) await source.save({ undo: undo.ticket })
    else
      await source.save({
        speaker: speaker.value,
        kind: kind.value,
        subject: subject.value,
        note: action === 'stop' ? '' : draft.value,
        stop: action === 'stop',
      })
    dialog.value?.close()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
onMounted(() => {
  dialog.value?.showModal()
  if (kind.value === 'pronunciation' && !subject.value) term.value?.focus()
  else field.value?.focus()
})
</script>

<template>
  <dialog
    ref="dialog"
    aria-labelledby="memory-title"
    @cancel="busy && $event.preventDefault()"
    @close="emit('close')"
  >
    <div class="sh-head">
      <h2 id="memory-title">
        <BookOpen :size="17" aria-hidden="true" />{{ ui('Book memory', '本书记忆') }}
      </h2>
      <p>{{ source.book }} · {{ chapterName(chapter) }}</p>
    </div>
    <div class="sh-body" :inert="busy">
      <div class="selectors">
        <label
          >{{ tr('Cast') }}
          <select class="field" v-model="speaker" :disabled="dirty">
            <option v-for="(_, name) in cast" :key="name" :value="name">{{ role(name) }}</option>
          </select>
        </label>
        <label
          >{{ tr('Direction notes') }}
          <select class="field" v-model="kind" :disabled="dirty">
            <option v-for="(label, key) in kinds" :key="key" :value="key">{{ label }}</option>
          </select>
        </label>
      </div>
      <div class="assignment">
        <span>{{ ui('Voice in this chapter', '本章声音') }}</span>
        <strong v-for="voice in voices" :key="voice">{{ role(voice) }}</strong>
        <strong v-if="!voices.length">{{ ui('Unassigned', '未分配') }}</strong>
      </div>
      <p v-if="voices.length > 1" class="casting-warning" role="status">
        {{
          ui(
            'This character has multiple voices in this chapter. Check the assignments before rendering.',
            '本章为这位角色分配了多个声音。生成前请核对。',
          )
        }}
      </p>
      <p
        v-else-if="lastVoice?.voice && !voices.includes(lastVoice.voice)"
        class="casting-warning"
        role="status"
      >
        {{ ui('Check this voice change. The last note used ', '请核对声音变更。上一条笔记使用的是')
        }}{{ role(lastVoice.voice) }} · {{ chapterName(lastVoice.chapter) }}
      </p>
      <label v-if="specific">
        {{
          kind === 'relationship'
            ? ui('Other character (optional)', '对方角色（可选）')
            : ui('Term (optional)', '词语（可选）')
        }}
        <input
          ref="term"
          class="field"
          v-model="subject"
          maxlength="64"
          :disabled="dirty"
          list="memory-subjects"
        />
        <datalist id="memory-subjects">
          <option v-for="item in subjects" :key="item" :value="item"></option>
        </datalist>
      </label>
      <div v-if="inherited?.note" class="inherited" data-inherited>
        <span
          >{{ ui('From ', '来自') }}{{ chapterName(inherited.chapter)
          }}<template v-if="inherited.voice"> · {{ role(inherited.voice) }}</template></span
        >
        <p>{{ inherited.note }}</p>
        <div class="inline">
          <button class="tb" :disabled="dirty" @click="copyEarlier">
            {{ ui('Copy into this chapter', '复制到本章') }}
          </button>
          <button v-if="canStop" class="tb" @click="submit('stop')">
            {{ ui('Stop from here', '从本章起停用') }}
          </button>
        </div>
      </div>
      <label
        >{{
          mine && !mine.note ? ui('Stopped here', '已从本章起停用') : ui('From this chapter', '从本章起')
        }}
        <textarea
          class="field"
          rows="3"
          maxlength="160"
          v-model="draft"
          ref="field"
          :aria-label="tr('Direction notes')"
        ></textarea>
      </label>
      <div class="hint">
        <button class="tb" v-if="dirty" @click="reset">{{ ui('Reset draft', '重置草稿') }}</button>
        <span v-else-if="specific && kind === 'pronunciation' && subject.trim()">{{
          ui(
            'The Director uses this note when this character says the term.',
            '这位角色说到这个词语时，导演会使用这条笔记。',
          )
        }}</span>
        <span v-else>{{
          ui(
            'Applies the next time you direct. Existing audio stays as it is.',
            '下次生成表演指导时生效。现有音频不变。',
          )
        }}</span>
        <span>{{ draft.length }}/160</span>
      </div>
      <details v-if="notes.length">
        <summary>{{ ui('Character history', '角色历程') }} · {{ notes.length }}</summary>
        <p>{{ ui('Choose a note to edit it for this chapter.', '选择一条笔记，可在本章中编辑。') }}</p>
        <button
          class="event"
          v-for="(row, i) in notes.slice(0, visibleNotes)"
          :key="i"
          :disabled="dirty"
          @click="edit(row)"
        >
          <span
            >{{ row.after ? ui('After ', '结束于') : '' }}{{ chapterName(row.chapter)
            }}<template v-if="row.voice"> · {{ role(row.voice) }}</template></span
          >
          <strong
            >{{ kinds[row.kind] }}<template v-if="row.subject"> · {{ row.subject }}</template></strong
          >
          {{ row.note || ui('Stopped', '已停用') }}
        </button>
        <button v-if="visibleNotes < notes.length" class="tb" @click="visibleNotes += 12">
          {{ ui('Show older notes', '显示更早的笔记') }}
        </button>
      </details>
      <details v-if="source.data.context">
        <summary>{{ ui('Director context for this chapter', '本章导演参考') }}</summary>
        <p class="preview">{{ source.data.context }}</p>
      </details>
      <details>
        <summary>{{ ui('Saved comparisons through this chapter', '截至本章已保存的对比记录') }}</summary>
        <div class="counts" v-if="comparisons">
          <span>{{ ui('Lines compared', '已对比台词') }} · {{ comparisons.lines }}</span>
          <span>{{ ui('Preferred a take', '有偏好') }} · {{ comparisons.decisive }}</span>
          <span>{{ ui('Ties', '平局') }} · {{ comparisons.ties }}</span>
          <span>{{ ui('Neither', '都不选') }} · {{ comparisons.neither }}</span>
          <span v-for="(count, reason) in comparisons.reasons" :key="reason"
            >{{ reasons[reason] }} · {{ count }}</span
          >
        </div>
        <p v-else>{{ ui('Comparison history is unavailable.', '无法读取对比记录。') }}</p>
        <p>
          {{
            ui(
              'Withdraw a comparison in Saved comparisons. Likes and dislikes are logged separately. Neither affects direction or grants permission to train.',
              '可在“已保存的对比记录”中撤回对比选择。单次点赞和点踩另行记录。两者均不影响表演指导，也不授权模型训练。',
            )
          }}
        </p>
      </details>
    </div>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <div class="sh-foot">
      <button v-if="undo" class="tb undo" :disabled="busy || dirty" @click="submit('undo')">
        <Undo2 :size="14" aria-hidden="true" />{{ tr('Undo') }} · {{ role(undo.speaker) }} ·
        {{ kinds[undo.kind] }}<template v-if="undo.subject"> · {{ undo.subject }}</template>
      </button>
      <button class="btn" :disabled="busy" @click="dialog?.close()">{{ tr('Cancel') }}</button>
      <button
        class="btn primary"
        :disabled="busy || (!dirty && (!mine || !!mine.note))"
        @click="submit('save')"
      >
        {{
          !draft.trim() && mine
            ? mine.note
              ? ui('Remove note', '移除笔记')
              : ui('Resume', '恢复使用')
            : tr('Save')
        }}
      </button>
    </div>
  </dialog>
</template>

<style scoped>
dialog {
  width: min(565px, calc(100vw - 28px));
  overflow-wrap: anywhere;
}
h2,
.assignment,
.counts,
.hint {
  display: flex;
  align-items: center;
  gap: 8px;
}
.selectors {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 12px;
}
label {
  display: grid;
  gap: 5px;
  font-size: 12px;
  font-weight: 550;
}
.field {
  min-width: 0;
  width: 100%;
  font-weight: 400;
  font-size: 13px;
}
textarea.field {
  padding: 10px;
  line-height: 1.5;
  resize: vertical;
  min-height: 65px;
  max-height: 180px;
}
.assignment,
.hint,
.inherited span,
details p,
.event span,
.counts {
  color: var(--label2);
  font-size: 12px;
  line-height: 1.5;
}
.assignment,
.counts {
  flex-wrap: wrap;
}
.assignment strong,
.counts span {
  color: var(--label);
  background: var(--fill);
  padding: 3px 8px;
  border-radius: 6px;
}
.inherited {
  padding: 10px 12px;
  background: var(--sel);
  border-radius: 10px;
}
.casting-warning {
  color: var(--label);
  border-left: 3px solid var(--accent-text);
  padding-left: 9px;
  font-size: 12px;
}
p {
  margin: 5px 0;
  line-height: 1.5;
}
.inline {
  flex-wrap: wrap;
}
.tb {
  color: var(--accent-text);
  font-size: 12px;
}
.hint {
  align-items: baseline;
  margin-top: -7px;
}
.hint span:last-child {
  margin-left: auto;
  flex: none;
  font-variant-numeric: tabular-nums;
}
details {
  border-top: 1px solid var(--sep);
  padding-top: 11px;
}
summary {
  cursor: pointer;
  font-size: 13px;
  font-weight: 550;
}
.preview {
  white-space: pre-wrap;
}
.event {
  display: grid;
  background: none;
  width: 100%;
  text-align: left;
  padding: 9px 8px;
  gap: 3px;
  border: none;
  border-radius: 8px;
  font-size: 13px;
  line-height: 1.4;
  color: var(--label);
}
.event:not(:disabled):hover {
  background: var(--hover);
}
.counts {
  margin: 10px 0;
}
.error {
  color: var(--red);
  padding: 0 20px;
}
.undo {
  min-width: 0;
  margin-right: auto;
  text-overflow: ellipsis;
  white-space: nowrap;
  overflow: hidden;
  display: block;
  text-align: left;
}
.undo svg {
  vertical-align: middle;
  margin-right: 4px;
}
@media (max-width: 490px) {
  .sh-foot {
    flex-wrap: wrap;
  }
  .undo {
    width: 100%;
  }
}
</style>
