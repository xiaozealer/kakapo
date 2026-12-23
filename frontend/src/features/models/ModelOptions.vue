<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { ChevronDown, RotateCcw, SlidersHorizontal } from '@lucide/vue'
import { local } from '../../api/shared'
import {
  applicable,
  profileKey,
  reasoningLabel,
  type ModelOptionsState,
  type Recommendation,
  type Value,
} from './modelOptions'
import { messages } from '../../locales/messages'

const props = defineProps<{ lang: 'en' | 'zh'; busy: boolean; options: ModelOptionsState }>()
const t = computed(() => messages[props.lang])
const sources = computed(() => ({
  runtime: t.value.sourceRuntime,
  plugin: t.value.sourcePlugin,
  template: t.value.sourceTemplate,
}))
const states = computed(() => ({
  expected: [t.value.stateExpected, t.value.stateExpectedHint],
  verified: [t.value.stateVerified, t.value.stateVerifiedHint],
  suggested: [t.value.stateSuggested, t.value.modelCardHint],
}))
const panel = ref<HTMLElement>()
const open = ref(true)
const {
  project,
  profiles,
  profile,
  selected,
  scope,
  preset,
  draft,
  dirty,
  saving,
  error,
  success,
  choose,
  inherit,
  change,
  reset,
  save,
  load,
  loadPreset,
  modelAdvice,
  cardAdvice,
  card,
  inspecting,
  cardError,
  applyRecommendations,
  inspect,
} = props.options
const locked = computed(() => props.busy || saving.value)
const fields = computed(() => Object.entries(profile.value?.schema.properties ?? {}))
const presetName = ref('')
const trimmed = computed(() => presetName.value.trim())
const invalidName = computed(
  () =>
    !trimmed.value ||
    /[\u0000-\u001f\u007f]/.test(trimmed.value) ||
    Object.hasOwn(profile.value?.presets ?? {}, trimmed.value),
)
const toApply = computed(() => applicable(modelAdvice.value, draft.value, inherit))
const shown = (key: string) => (Object.hasOwn(draft.value, key) ? draft.value[key] : inherit(key))
const differs = (key: string, rec: Recommendation) => shown(key) !== rec.value
const labelOf = (key: string) => local(profile.value?.schema.properties[key]?.label) || key
const revisionText = (revision: string) =>
  t.value.modelCardRevision.replace('{revision}', revision.slice(0, 7))
const savedPresets = computed(() => Object.keys(profile.value?.presets ?? {}))
const removing = ref(false)
const making = ref(false)
watch(preset, () => (removing.value = false))

declare function OP_WORDS(): Record<string, string>
function operationName(op: string) {
  if (op === 'load/1') return t.value.modelLoad
  return OP_WORDS()[op.split('/')[0]] || op
}
function format(v: Value | undefined, key: string) {
  if (key === 'reasoning_effort' && typeof v === 'string') return reasoningLabel(v, props.lang)
  if (v === undefined) return t.value.modelAutomatic
  return typeof v === 'boolean' ? (v ? t.value.modelOn : t.value.modelOff) : String(v)
}
function selectValue(key: string, options: Value[], event: Event) {
  const index = Number((event.target as HTMLSelectElement).value)
  change(key, options[index])
}
function modelKey(id: string, folder?: string) {
  const found = profiles.value.find((p) => p.model === id || p.model === folder)
  return found && profileKey(found)
}
function select(id: string, target: 'defaults' | 'project' = 'defaults') {
  if (locked.value || dirty.value) return
  making.value = removing.value = false
  presetName.value = ''
  choose(id, target)
}
async function reveal(id: string, folder?: string) {
  const key = modelKey(id, folder)
  if (!key) return
  open.value = true
  select(key)
  await nextTick()
  panel.value?.scrollIntoView({ block: 'start' })
  panel.value?.querySelector('select')?.focus({ preventScroll: true })
}
async function storePreset() {
  if (invalidName.value || !Object.keys(draft.value).length) return
  if (!panel.value?.querySelector('form')?.reportValidity()) return
  await save(trimmed.value)
  if (success.value) {
    making.value = false
    presetName.value = ''
  }
}
async function deletePreset() {
  await save(preset.value, true)
  removing.value = false
}
defineExpose({ modelKey, reveal })
</script>
<template>
  <section class="model-options" ref="panel">
    <button type="button" class="header" @click="open = !open" :aria-expanded="open">
      <SlidersHorizontal :size="16" aria-hidden="true" />
      <strong>{{ t.modelSettings }}</strong>
      <span class="small">{{ dirty ? t.modelUnsaved : profiles.length || '' }}</span>
      <ChevronDown :size="16" :class="{ up: open }" aria-hidden="true" />
    </button>
    <div v-if="open" class="body">
      <template v-if="profile">
        <div class="options-row">
          <select
            class="field"
            :aria-label="t.modelOperation"
            :disabled="locked || dirty"
            :value="selected"
            @change="select(($event.target as HTMLSelectElement).value)"
          >
            <option v-for="p in profiles" :key="profileKey(p)" :value="profileKey(p)">
              {{ p.name }} · {{ operationName(p.op)
              }}{{
                profiles.some((o) => o.name === p.name && o.op === p.op && o.model !== p.model)
                  ? ' · ' + p.model
                  : ''
              }}
            </option>
          </select>
          <select
            v-if="project && !['chat/1', 'load/1'].includes(profile.op)"
            class="field"
            :disabled="locked || dirty"
            :aria-label="t.modelScope"
            :value="scope"
            @change="
              select(
                selected,
                ($event.target as HTMLSelectElement).value === 'project' ? 'project' : 'defaults',
              )
            "
          >
            <option value="defaults">{{ t.modelDefaults }}</option>
            <option value="project">{{ t.modelTimeline }} · {{ project.name }}</option>
          </select>
        </div>
        <p class="small">
          {{
            profile.op === 'load/1'
              ? t.modelLoadHint
              : scope === 'project'
                ? t.modelTimelineHint
                : t.modelSettingsHint
          }}
        </p>
        <form @submit.prevent="save()">
          <fieldset :disabled="locked || removing" :key="selected + scope">
            <div class="options-row presets">
              <select
                v-if="savedPresets.length"
                class="field"
                :aria-label="t.modelPreset"
                :value="preset"
                :disabled="dirty && !preset"
                @change="loadPreset(($event.target as HTMLSelectElement).value)"
              >
                <option value="">{{ t.modelPreset }}</option>
                <option v-for="name in savedPresets" :key="name" :value="name">{{ name }}</option>
              </select>
              <button v-if="preset" type="button" class="linkbtn" @click="removing = true">
                {{ t.modelRemovePreset }}
              </button>
              <button
                v-if="!making"
                type="button"
                class="linkbtn"
                :disabled="!Object.keys(draft).length"
                @click="making = true"
              >
                {{ t.modelMakePreset }}
              </button>
            </div>
            <div class="options-row" v-if="making">
              <input
                class="field"
                v-model="presetName"
                :placeholder="t.modelPresetName"
                :aria-label="t.modelPresetName"
                maxlength="64"
                @keydown.enter.stop.prevent="storePreset"
              />
              <button type="button" class="btn" @click="making = false">{{ t.modelCancel }}</button>
              <button
                class="btn"
                type="button"
                :disabled="invalidName || !Object.keys(draft).length"
                @click="storePreset"
              >
                {{ t.modelSavePreset }}
              </button>
            </div>
            <template v-for="advanced in [false, true]" :key="String(advanced)">
              <component
                :is="advanced ? 'details' : 'div'"
                v-if="fields.some(([, s]) => !!s.advanced === advanced)"
              >
                <summary v-if="advanced">{{ t.modelAdvanced }}</summary>
                <div
                  v-for="[key, s] in fields.filter(([, s]) => !!s.advanced === advanced)"
                  :key="key"
                  class="option"
                >
                  <div>
                    <label :for="'opt-' + key">{{ local(s.label) || key }}</label>
                    <span
                      v-if="profile.states?.[key]"
                      class="state"
                      :class="profile.states[key]"
                      :title="states[profile.states[key]][1]"
                      >{{ states[profile.states[key]][0] }}</span
                    >
                    <div class="small" v-if="s.about">{{ local(s.about) }}</div>
                    <div class="small">
                      {{ scope === 'project' ? t.modelInherited : t.modelDefault }} ·
                      {{ format(inherit(key), key) }}
                      <span v-if="profile.sources?.[key]"> · {{ sources[profile.sources[key]] }}</span>
                    </div>
                    <div class="small recommendation" v-if="modelAdvice[key]">
                      {{ t.modelRecommended }} · {{ format(modelAdvice[key].value, key) }} ·
                      <span :title="states[modelAdvice[key].state][1]"
                        >{{ modelAdvice[key].source }} · {{ states[modelAdvice[key].state][0] }}</span
                      >
                      <button
                        v-if="differs(key, modelAdvice[key])"
                        type="button"
                        class="linkbtn"
                        :aria-label="t.modelUseValue + ' · ' + (local(s.label) || key)"
                        @click="change(key, modelAdvice[key].value)"
                      >
                        {{ t.modelUseValue }}
                      </button>
                    </div>
                  </div>
                  <select
                    v-if="s.enum || s.type === 'boolean'"
                    :id="'opt-' + key"
                    class="field"
                    :value="(s.enum ?? [true, false]).indexOf(draft[key] ?? inherit(key)!)"
                    @change="selectValue(key, s.enum ?? [true, false], $event)"
                  >
                    <option v-if="inherit(key) === undefined" :value="-1">{{ t.modelAutomatic }}</option>
                    <option v-for="(v, i) in s.enum ?? [true, false]" :key="i" :value="i">
                      {{ format(v, key) }}
                    </option>
                  </select>
                  <input
                    v-else-if="s.type === 'number' || s.type === 'integer'"
                    type="number"
                    class="field"
                    :id="'opt-' + key"
                    :min="s.minimum"
                    :max="s.maximum"
                    :step="s.step ?? (s.type === 'integer' ? 1 : 'any')"
                    :placeholder="format(inherit(key), key)"
                    :value="draft[key]"
                    @input="
                      change(
                        key,
                        ($event.target as HTMLInputElement).value === ''
                          ? undefined
                          : ($event.target as HTMLInputElement).valueAsNumber,
                      )
                    "
                  />
                  <input
                    v-else
                    class="field"
                    type="text"
                    :id="'opt-' + key"
                    :placeholder="format(inherit(key), key)"
                    :value="draft[key]"
                    @input="change(key, ($event.target as HTMLInputElement).value)"
                  />
                  <button
                    type="button"
                    :aria-label="t.modelReset + ' ' + (local(s.label) || key)"
                    :title="t.modelReset"
                    class="ib sm"
                    :disabled="!Object.hasOwn(draft, key)"
                    @click="change(key)"
                  >
                    <RotateCcw :size="13" aria-hidden="true" />
                  </button>
                </div>
              </component>
            </template>
            <div
              v-if="profile.repo || Object.keys(cardAdvice).length"
              class="card-advice"
              aria-live="polite"
            >
              <div class="options-row">
                <strong class="small">{{ t.modelCard }}</strong>
                <span v-if="card" class="small" :title="card.revision">{{
                  revisionText(card.revision)
                }}</span>
                <button
                  v-if="profile.repo"
                  type="button"
                  class="linkbtn"
                  :disabled="!!inspecting"
                  @click="inspect"
                >
                  {{ inspecting === selected ? t.modelCardInspecting : t.modelCardInspect }}
                </button>
              </div>
              <p v-if="profile.repo && !card" class="small">{{ t.modelCardHint }}</p>
              <template v-if="Object.keys(cardAdvice).length">
                <div class="small">{{ t.modelCardSuggested }}</div>
                <div v-for="(rec, key) in cardAdvice" :key="key" class="suggestion small">
                  <span>{{ labelOf(key) }} · {{ format(rec.value, key) }} ({{ rec.source }})</span>
                  <button
                    type="button"
                    class="linkbtn"
                    :aria-label="t.modelUseValue + ' · ' + labelOf(key)"
                    :disabled="!differs(key, rec)"
                    @click="change(key, rec.value)"
                  >
                    {{ t.modelUseValue }}
                  </button>
                </div>
              </template>
              <p v-else-if="card" class="small">{{ t.modelCardNone }}</p>
              <div v-if="cardError" class="warn" role="alert">{{ cardError }}</div>
            </div>
            <div class="options-row foot">
              <button
                type="button"
                class="linkbtn"
                :class="{ lead: !Object.keys(modelAdvice).length }"
                @click="reset({})"
                :disabled="!Object.keys(draft).length"
              >
                {{ scope === 'project' ? t.modelClearOverrides : t.modelRestore }}
              </button>
              <button
                v-if="Object.keys(modelAdvice).length"
                type="button"
                class="linkbtn lead"
                :disabled="!toApply.length"
                @click="applyRecommendations"
              >
                {{ t.modelApplyRecommended }}
              </button>
              <span class="small" role="status">{{
                saving ? t.modelSaving : success ? t.modelSaved : dirty ? t.modelUnsaved : ''
              }}</span>
              <button v-if="dirty" type="button" class="btn" @click="reset()">{{ t.modelCancel }}</button>
              <button type="submit" class="btn primary" :disabled="!dirty">{{ t.modelSave }}</button>
            </div>
          </fieldset>
        </form>
        <div v-if="removing && preset" class="options-row">
          <span>{{ t.modelRemovePreset }} “{{ preset }}”?</span>
          <button type="button" class="btn" :disabled="saving" @click="removing = false">
            {{ t.modelCancel }}
          </button>
          <button type="button" class="btn" :disabled="saving" @click="deletePreset">
            {{ t.modelRemovePreset }}
          </button>
        </div>
      </template>
      <p v-else-if="!error" class="small">{{ t.modelNoControls }}</p>
      <div v-if="error" class="warn" role="alert">
        {{ error }} <button v-if="!profile" class="linkbtn" @click="load">{{ t.again }}</button>
      </div>
    </div>
  </section>
</template>
<style scoped>
.model-options {
  container-type: inline-size;
  background: var(--fill);
  border-radius: 12px;
  margin-top: 12px;
  padding: 0 14px;
  scroll-margin-top: 10px;
}
.header,
.options-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.header {
  background: none;
  color: var(--label);
  font: inherit;
  border: 0;
  cursor: pointer;
  padding: 12px 0;
  width: 100%;
}
.header svg,
.header .small {
  color: var(--label2);
}
.header strong {
  margin-right: auto;
}
.up {
  transform: rotate(180deg);
}
.body {
  padding-bottom: 12px;
}
.options-row {
  flex-wrap: wrap;
}
.options-row .field {
  flex: 1 1 150px;
  min-width: 0;
}
.options-row .field:first-child {
  flex-grow: 2;
}
fieldset {
  border: 0;
  padding: 0;
  margin: 0;
  min-width: 0;
}
p,
.presets {
  margin: 8px 0;
}
.option {
  display: grid;
  align-items: center;
  grid-template-columns: minmax(100px, 1fr) minmax(70px, 30%) 24px;
  gap: 6px;
  padding: 8px 0;
  border-top: 1px solid var(--sep);
  overflow-wrap: anywhere;
}
.option .field {
  min-width: 0;
  width: 100%;
}
.option .small {
  margin-top: 3px;
}
@container (max-width: 410px) {
  .option {
    grid-template-columns: minmax(0, 1fr) 24px;
  }
  .option > div {
    grid-column: 1 / -1;
  }
}
summary {
  cursor: pointer;
  color: var(--accent-text);
  padding: 6px 0;
}
.foot {
  margin-top: 10px;
  justify-content: flex-end;
}
.foot .lead {
  margin-right: auto;
}
.state {
  margin-left: 6px;
  padding: 0 5px;
  border-radius: 4px;
  font-size: 11px;
  color: var(--label2);
  border: 1px solid var(--sep);
}
.state.verified {
  color: var(--accent-text);
}
.recommendation .linkbtn {
  margin-left: 4px;
}
.card-advice {
  border-top: 1px solid var(--sep);
  padding: 8px 0 0;
  overflow-wrap: anywhere;
}
.card-advice p {
  margin: 4px 0;
}
.suggestion {
  display: flex;
  gap: 8px;
  align-items: baseline;
  justify-content: space-between;
  padding: 3px 0;
}
.warn {
  margin-top: 8px;
  overflow-wrap: anywhere;
}
</style>
