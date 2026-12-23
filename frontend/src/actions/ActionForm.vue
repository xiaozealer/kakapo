<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { ChevronLeft, Plus, X } from '@lucide/vue'
import { maxMessageChars } from '../features/assistant/protocol'
import { useStudio } from '../stores/studio'
import {
  additions,
  choices,
  scalar,
  defaults,
  valid,
  type Action,
  type Catalogue,
  type Field,
  type Pending,
  type Proposal,
  type Step,
} from './registry'

const props = defineProps<{
  item: Action | Pending
  catalogue: Catalogue
  scope: string
  blocked: boolean
}>()
const emit = defineEmits<{
  back: []
  decline: [id: string]
  preview: [title: string, request: Proposal['request']]
}>()
const studio = useStudio()
const ui = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
const pending = 'steps' in props.item ? props.item : undefined
const steps = ref<Step[]>('steps' in props.item ? props.item.steps : [defaults(props.item)])
const message = ref(pending?.message || '')
const scroller = ref<HTMLElement>()
const byId = new Map(props.catalogue.actions.map((a) => [a.id, a]))
const selected = computed(() => steps.value.map((s) => byId.get(s.op)!))
const missingInput = computed(() => selected.value[0]?.requires_previous)
const more = computed(() =>
  pending || !canRead.value || missingInput.value ? [] : additions(props.catalogue, selected.value),
)
const canRead = computed(() => selected.value.every(Boolean))
const writing = computed(() => selected.value.some((s) => s?.needs_message))
const ready = computed(
  () =>
    !props.blocked &&
    canRead.value &&
    !missingInput.value &&
    (pending ||
      ((!writing.value || message.value.trim()) &&
        steps.value.every((s, i) => valid(selected.value[i], s)))),
)
function append(event: Event) {
  const select = event.target as HTMLSelectElement
  const option = more.value.find((s) => s.id === select.value)
  if (!option) return
  steps.value.push(defaults(option))
  select.value = ''
  nextTick(() => scroller.value?.lastElementChild?.scrollIntoView({ block: 'nearest' }))
}
// Keep unfinished text (such as the newline before the next item) while
// validating the parsed list on each keystroke.
const listDrafts = new WeakMap<Step, Record<string, string>>()
function listText(step: Step, name: string) {
  const value = step[name]
  return listDrafts.get(step)?.[name] ?? (Array.isArray(value) ? value.join('\n') : '')
}
function set(step: Step, name: string, field: Field, event: Event) {
  const el = event.target as HTMLInputElement
  if (field.type === 'array' && field.items) {
    const current = step[name]
    if (choices(field.items)) {
      const values = new Set(Array.isArray(current) ? current : [])
      const value = scalar(field.items, el.value)
      if (el.checked) values.add(value)
      else values.delete(value)
      if (values.size) step[name] = [...values]
      else delete step[name]
    } else {
      listDrafts.set(step, { ...listDrafts.get(step), [name]: el.value })
      if (!el.value.trim()) {
        delete step[name]
        return
      }
      step[name] = el.value
        .split(/\r?\n/)
        .filter((line) => line.trim())
        .map((v) => scalar(field.items!, v))
    }
  } else if (el.value === '') delete step[name]
  else step[name] = scalar(field, el.value)
}
function displayChoice(choice: string | number | boolean) {
  if (typeof choice === 'boolean') return choice ? ui('On', '开启') : ui('Off', '关闭')
  return choice
}
// Keep the last description on blur. Dropping it between pointerdown and
// click would move the submit button and lose the user's first click.
const guidance = ref('')
function hint(field: Field) {
  if (field.type === 'string' && field.description && field.description.length <= 25)
    return field.description
  if (field.minimum != null && field.maximum != null && field.maximum <= 100)
    return field.minimum + ' … ' + field.maximum
  return ''
}
function label(a: Action, field: Field, name: string) {
  return title(field, name) + (a.parameters.required?.includes(name) ? ' *' : '')
}
function title(field: Field, name: string) {
  return (field.title || name)
    .replace(/_/g, ' ')
    .replace(/\bDb\b/, 'dB')
    .replace(/\bS$/, '(s)')
}
function submit() {
  if (!ready.value) return
  emit(
    'preview',
    selected.value.map((a) => a.label).join(' → '),
    pending
      ? { pending: pending.id }
      : {
          revision: props.catalogue.revision,
          steps: steps.value,
          ...(writing.value && { message: message.value.trim() }),
        },
  )
}
</script>
<template>
  <form @submit.prevent="submit" class="plan">
    <header>
      <button
        type="button"
        class="ib"
        @click="emit('back')"
        :aria-label="ui('Back to actions', '返回操作列表')"
      >
        <ChevronLeft :size="18" />
      </button>
      <strong>{{
        pending ? ui('External proposal', '外部提议') : ui('Prepare a preview', '准备预览')
      }}</strong>
      <span :title="scope">{{ scope }}</span>
    </header>
    <div ref="scroller" class="scroll">
      <p v-if="pending" class="request">{{ message }}</p>
      <p v-if="!canRead">
        {{ ui('This action is no longer available for the selection.', '此选区已无法使用该操作。') }}
      </p>
      <template v-else>
        <section v-for="(action, i) of selected" :key="i + '-' + action.id">
          <div class="heading">
            <strong
              ><span v-if="steps.length > 1">{{ i + 1 }} · </span>{{ action.label }}</strong
            >
            <button
              v-if="!pending && i"
              type="button"
              class="ib sm"
              :aria-label="ui('Remove step', '移除步骤')"
              @click="steps.splice(i, 1)"
            >
              <X :size="13" />
            </button>
          </div>
          <p>{{ action.description }}</p>
          <p v-if="i === 0 && missingInput" role="status">
            {{
              ui(
                'Start with a compatible action, then add this step to its output.',
                '请先选择兼容的操作，再将此步骤应用到其输出。',
              )
            }}
          </p>
          <dl v-if="pending">
            <template v-for="(value, key) in steps[i]" :key="key">
              <template v-if="key !== 'op'"
                ><dt>
                  {{
                    action.parameters.properties[key]
                      ? title(action.parameters.properties[key], String(key))
                      : key
                  }}
                </dt>
                <dd>{{ Array.isArray(value) ? value.join(' · ') : value }}</dd></template
              >
            </template>
          </dl>
          <div v-else class="fields">
            <div
              v-for="(field, name) of action.parameters.properties"
              :key="name"
              @focusin="guidance = field.description || ''"
              :class="{ wide: field.type === 'array' || (field.maxLength || 0) >= 300 }"
            >
              <template v-if="field.type === 'array'">
                <span
                  >{{ title(field, name)
                  }}{{ action.parameters.required?.includes(name) ? ' *' : '' }}</span
                >
                <div v-if="field.items && choices(field.items)" class="chips">
                  <label v-for="choice in choices(field.items)" :key="String(choice)">
                    <input
                      type="checkbox"
                      :value="choice"
                      :checked="
                        Array.isArray(steps[i][name]) &&
                        (steps[i][name] as (number | string | boolean)[]).includes(choice)
                      "
                      @change="set(steps[i], name, field, $event)"
                    />{{ displayChoice(choice) }}
                  </label>
                </div>
                <textarea
                  v-else
                  rows="3"
                  :aria-label="title(field, name)"
                  :placeholder="ui('One item per line', '每行一项')"
                  :value="listText(steps[i], name)"
                  @input="set(steps[i], name, field, $event)"
                />
              </template>
              <label v-else :title="field.description">
                <span
                  >{{ title(field, name)
                  }}{{ action.parameters.required?.includes(name) ? ' *' : '' }}</span
                >
                <select
                  v-if="choices(field)"
                  :aria-label="label(action, field, name)"
                  :value="steps[i][name] == null ? '' : String(steps[i][name])"
                  @change="set(steps[i], name, field, $event)"
                >
                  <option v-if="field.const === undefined" value="">
                    {{
                      action.parameters.required?.includes(name)
                        ? ui('Choose…', '请选择…')
                        : ui('Unchanged', '不更改')
                    }}
                  </option>
                  <option v-for="choice in choices(field)" :key="String(choice)" :value="String(choice)">
                    {{ displayChoice(choice) }}
                  </option>
                </select>
                <textarea
                  v-else-if="(field.maxLength || 0) >= 300"
                  rows="2"
                  :value="String(steps[i][name] ?? '')"
                  :maxlength="field.maxLength"
                  :placeholder="field.description"
                  @input="set(steps[i], name, field, $event)"
                />
                <input
                  v-else
                  :type="field.type === 'string' ? 'text' : 'number'"
                  :value="steps[i][name]"
                  :min="field.minimum"
                  :max="field.maximum"
                  :step="field.type === 'integer' ? 1 : 'any'"
                  :maxlength="field.maxLength"
                  :placeholder="hint(field)"
                  :aria-description="field.description"
                  @input="set(steps[i], name, field, $event)"
                />
              </label>
            </div>
          </div>
        </section>
        <label v-if="writing && !pending" class="brief">
          <span>{{ ui('Instructions *', '具体要求 *') }}</span>
          <textarea v-model="message" :maxlength="maxMessageChars" rows="3" required />
        </label>
      </template>
    </div>
    <div
      v-if="!pending && (guidance || selected.some((a) => a?.changes?.length))"
      class="guidance"
      aria-live="polite"
    >
      {{ guidance || ui('Fill in only the settings you want to change.', '只填写需要更改的设置。') }}
    </div>
    <footer>
      <button v-if="pending" type="button" class="btn" @click="emit('decline', pending.id)">
        {{ ui('Dismiss', '忽略') }}
      </button>
      <label v-else-if="more.length" class="extend">
        <Plus :size="14" />{{ ui('Add step', '添加步骤') }}
        <select @change="append" :aria-label="ui('Add step', '添加步骤')">
          <option value="">{{ ui('Choose compatible action…', '选择可组合的操作…') }}</option>
          <option v-for="a in more" :value="a.id" :key="a.id">{{ a.label }}</option>
        </select>
      </label>
      <button type="submit" class="btn primary" :disabled="!ready">
        {{ ui('Preview in Studio', '在工作室中预览') }}
      </button>
    </footer>
  </form>
</template>
<style scoped>
.plan {
  display: flex;
  flex-direction: column;
  max-height: min(72vh, 710px);
  font-size: 13px;
}
header,
footer,
.heading,
.chips,
.chips label,
.extend {
  display: flex;
  align-items: center;
  gap: 8px;
}
header,
footer {
  padding: 13px 16px;
}
header {
  border-bottom: 1px solid var(--sep);
}
header strong,
.extend {
  white-space: nowrap;
}
header span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--label2);
  margin-left: auto;
}
.scroll {
  overflow: auto;
  min-height: 0;
  padding: 0 19px;
}
section,
.brief {
  padding: 16px 0;
  display: block;
}
section + section,
.brief,
footer {
  border-top: 1px solid var(--sep);
}
.heading {
  justify-content: space-between;
  font-size: 15px;
}
p {
  color: var(--label2);
  line-height: 1.45;
  margin: 5px 0 0;
}
.request {
  margin-top: 16px;
  color: var(--label);
  background: var(--fill);
  border-radius: 10px;
  padding: 10px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
dl {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 5px 10px;
}
dt {
  color: var(--label2);
}
dd {
  margin: 0;
  overflow-wrap: anywhere;
}
.fields:not(:empty) {
  margin-top: 16px;
}
.fields {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.wide {
  grid-column: 1/-1;
}
.fields span,
.brief span {
  display: block;
  font-size: 12px;
  margin-bottom: 5px;
  font-weight: 500;
}
input:not([type='checkbox']),
textarea,
.fields select {
  box-sizing: border-box;
  min-width: 0;
  width: 100%;
  padding: 7px 9px;
  border-radius: 7px;
  border: 1px solid var(--sep);
  color: var(--label);
  background: var(--fill);
  font: inherit;
}
textarea {
  resize: vertical;
}
.guidance {
  padding: 9px 18px;
  border-top: 1px solid var(--sep);
  font-size: 12px;
  color: var(--label2);
  line-height: 1.4;
}
.chips {
  flex-wrap: wrap;
}
.chips label,
.extend {
  border-radius: 7px;
  background: var(--fill);
  padding: 6px 10px;
  cursor: pointer;
}
.chips label:has(:checked) {
  color: var(--accent-text);
  background: var(--sel);
}
.extend {
  position: relative;
  color: var(--accent-text);
  background: transparent;
}
.extend:focus-within {
  outline: 2px solid var(--accent);
}
.extend select {
  position: absolute;
  inset: 0;
  width: 100%;
  opacity: 0;
  cursor: pointer;
}
footer .primary {
  margin-left: auto;
}
@media (max-width: 450px) {
  .fields {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
