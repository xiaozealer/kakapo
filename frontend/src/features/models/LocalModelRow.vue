<script setup lang="ts">
import { ChevronRight } from '@lucide/vue'
import { computed, ref } from 'vue'
import { messages } from '../../locales/messages'
import { serverText, tr } from '../../api/shared'
import { commands, modelSize, type Models, type Role } from './catalog'
import { roles, type ModelRoles } from './modelRoles'
import { runtimeName } from './runtimes'
import { localOperations } from './capabilities'
import ModelFiles from './ModelFiles.vue'
import type { Storage } from './modelStorage'
import CapabilityBadges from './CapabilityBadges.vue'

const props = defineProps<{
  lang: 'en' | 'zh'
  model: Models['llm']['options'][number]
  selection: ModelRoles
  storage: Storage
  showId?: boolean
  busy: boolean
  settingUp?: boolean
}>()
const emit = defineEmits<{ setup: [runtime: string] }>()
const open = ref(false)
const words = computed(() => messages[props.lang])
const file = computed(() => props.storage.index.folders.get(props.model.id))
const size = computed(() => {
  const bytes = props.model.weight_bytes
  if (file.value || bytes == null) return ''
  return words.value.modelWeights.replace('{size}', modelSize(bytes))
})
const runtime = computed(() =>
  props.model.runtime
    ? words.value.modelRuntime.replace('{runtime}', runtimeName(props.model.runtime))
    : '',
)
const audio = computed(
  () => props.selection.data?.reviewer?.options.find((r) => r.id === props.model.id)?.audio,
)
const operations = computed(() => localOperations(props.model, props.selection.data))
const active = computed(() => roles.filter((r) => props.selection.data?.[r]?.current === props.model.id))
const testing = ref(false)
const result = ref<'testModelText' | 'testModelTools'>()
const failure = ref('')
async function testModel() {
  if (testing.value || props.busy) return
  testing.value = true
  result.value = undefined
  failure.value = ''
  try {
    const reply = await commands.testModel(props.model.id)
    result.value = reply.tools ? 'testModelTools' : 'testModelText'
    await props.selection.refresh()
  } catch (error) {
    failure.value = error instanceof Error ? serverText(error.message) : words.value.testModelFailed
  } finally {
    testing.value = false
  }
}
function choose(event: Event) {
  const field = event.target as HTMLSelectElement
  const role = field.value as Role
  field.value = ''
  void props.selection.apply(role, props.model.id)
}
</script>
<template>
  <div class="gr setrow local-model" :data-folder="model.id">
    <div class="glabel">
      <div class="summary">
        <button v-if="file" class="expand" :aria-expanded="open" @click="open = !open">
          {{ model.label }}<ChevronRight :size="14" />
        </button>
        <b v-else>{{ model.label }}</b>
        <span
          class="assignment"
          v-for="role in active"
          :key="role"
          :title="selection.data?.[role]?.follows ? words.followDirector : selection.names[role]"
        >
          {{ selection.names[role] }}
        </span>
      </div>
      <span class="hint" v-if="showId">{{ model.id }}</span>
      <CapabilityBadges v-if="open || !file" :lang="lang" :name="model.label" :operations="operations" />
      <span v-if="model.weight_bytes === null" class="hint warn">{{ words.modelMissing }}</span>
      <span v-else class="hint meta">
        {{
          [size, runtime, audio && words.audioInput, model.loaded && words.modelLoaded]
            .filter(Boolean)
            .join(' · ') || tr('Installed')
        }}
      </span>
      <details v-if="!file">
        <summary>{{ words.modelFolder }}</summary>
        <span dir="ltr">{{ model.id }}</span>
      </details>
      <div v-if="(open || !file) && !model.needs_setup && model.weight_bytes !== null" class="test-model">
        <button type="button" class="btn" :disabled="testing || busy || settingUp" @click="testModel">
          {{ testing ? words.testingModel : words.testModel }}
        </button>
        <span class="hint" role="status" :class="{ warn: failure }">
          {{ failure || (result ? words[result] : words.testModelHint) }}
        </span>
      </div>
      <slot v-if="open || !file" />
    </div>
    <button
      v-if="model.needs_setup && model.runtime"
      class="btn"
      :disabled="busy || settingUp"
      @click="emit('setup', model.runtime)"
    >
      {{ words.setupRuntime.replace('{runtime}', runtimeName(model.runtime)) }}
    </button>
    <select
      v-else-if="!file || open"
      class="field"
      :aria-label="words.modelAssign + ' ' + model.label"
      :disabled="busy || selection.saving || model.weight_bytes === null"
      @change="choose"
    >
      <option value="" disabled selected>{{ words.modelAssign }}</option>
      <option
        v-for="role in roles"
        :key="role"
        :value="role"
        :disabled="active.includes(role) && !selection.data?.[role]?.follows"
      >
        {{ words.hubUse.replace('{role}', selection.names[role]) }}
      </option>
    </select>
    <ModelFiles v-if="file" :file="file" :storage="storage" :lang="lang" />
  </div>
</template>
<style scoped>
.local-model {
  flex-wrap: wrap;
}
.glabel {
  min-width: 0;
  overflow-wrap: anywhere;
}
.test-model {
  margin: 6px 0;
}
.test-model,
.summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 7px;
}
.assignment {
  font-size: 11px;
  font-weight: 550;
  color: var(--accent-text);
  padding: 2px 6px;
  border-radius: 5px;
  background: color-mix(in srgb, currentColor 10%, transparent);
}
details {
  font-size: 12px;
  color: var(--label2);
}
summary {
  cursor: pointer;
  width: fit-content;
}
details span {
  user-select: text;
}
select.field {
  width: 112px;
}
</style>
