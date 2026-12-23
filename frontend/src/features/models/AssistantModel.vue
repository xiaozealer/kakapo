<script setup lang="ts">
import { computed, toRefs } from 'vue'
import { MessageCircle, Clapperboard, Headphones } from '@lucide/vue'
import { messages } from '../../locales/messages'
import { serverText, tr } from '../../api/shared'
import type { Role } from './catalog'
import { roles, type ModelRoles } from './modelRoles'
import { reasoningLabel, type ModelOptionsState } from './modelOptions'
const emit = defineEmits<{ find: [role: Role]; tune: [id: string] }>()

const props = defineProps<{
  lang: 'en' | 'zh'
  selection: ModelRoles
  options: ModelOptionsState
  busy: boolean
}>()
const words = computed(() => messages[props.lang])
const { data, names, custom, address, saving: choosing, error } = toRefs(props.selection)
const { profiles, dirty, saving: savingOptions, saveDefault } = props.options
const saving = computed(() => choosing.value || savingOptions.value)
const effort = computed(() => {
  const id = data.value?.assistant.current
  const profile = profiles.value.find((p) => p.op === 'chat/1' && p.model === id)
  const field = profile?.schema.properties.reasoning_effort
  if (!profile || !field?.enum?.length) return
  return {
    profile,
    levels: field.enum,
    current: profile.defaults.reasoning_effort ?? field.default,
  }
})
async function chooseEffort(event: Event) {
  const setting = effort.value
  if (!setting || dirty.value || saving.value || props.busy) return
  const select = event.target as HTMLSelectElement
  const value = select.value
  select.value = String(setting.current)
  error.value = ''
  try {
    await saveDefault(setting.profile, 'reasoning_effort', value)
  } catch (reason) {
    error.value = serverText(String(reason instanceof Error ? reason.message : reason))
  }
}
const { apply, useFolder } = props.selection
const icons = { assistant: MessageCircle, llm: Clapperboard, reviewer: Headphones }
const descriptions = computed(() => {
  const review = data.value?.reviewer
  const listens = review?.options.find((x) => x.id === review.current)?.audio
  return {
    assistant: words.value.agentJob,
    llm: words.value.directorJob,
    reviewer: listens ? words.value.listenerJob : words.value.evidenceJob,
  }
})
const director = computed(
  () => data.value?.llm.options?.find((o) => o.id === data.value?.llm.current)?.label,
)
function selected(role: Role) {
  const row = data.value?.[role]
  if (role === 'assistant' && custom.value) return 'custom'
  return row?.follows ? '' : (row?.current ?? '')
}
function choose(role: Role, event: Event) {
  const field = event.target as HTMLSelectElement
  const id = field.value
  error.value = ''
  field.value = selected(role)
  if (id === 'online') return emit('find', role)
  if (role === 'assistant') custom.value = id === 'custom'
  if (id !== 'custom') void apply(role, id)
}
</script>
<template>
  <div v-if="error" class="small warn" role="alert">{{ error }}</div>
  <div class="heading">
    <h3>{{ words.activeModels }}</h3>
    <span class="small">{{ saving ? words.modelSaving : words.autoSaved }}</span>
  </div>
  <div v-if="data" class="roles">
    <template v-for="role in roles" :key="role">
      <div v-if="data[role]" class="role" :class="role + '-model'">
        <component :is="icons[role]" :size="18" aria-hidden="true" />
        <div>
          <label :for="role + '-model'"
            ><b>{{ names[role] }}</b
            ><span class="small">{{ descriptions[role] }}</span></label
          >
          <button
            v-if="profiles.some((p) => p.model === data?.[role]?.current && p.op === 'chat/1')"
            type="button"
            class="linkbtn configure"
            :disabled="busy || saving || dirty"
            :aria-label="names[role] + ' · ' + words.modelSettings"
            @click="emit('tune', data[role].current)"
          >
            {{ words.modelSettings }}…
          </button>
        </div>
        <select
          :id="role + '-model'"
          :aria-label="names[role]"
          class="field"
          :disabled="busy || saving"
          :value="selected(role)"
          @change="choose(role, $event)"
        >
          <option v-if="role !== 'llm'" value="">
            {{ words.followDirector }}{{ director ? ' · ' + director : '' }}
          </option>
          <option v-else-if="!data.llm.current" disabled value="">
            {{ tr('None yet: Manage Models…') }}
          </option>
          <option
            v-for="row in data[role].options"
            :disabled="row.needs_setup"
            :key="row.id"
            :value="row.id"
            :title="row.id"
          >
            {{ row.label
            }}{{
              data[role].options.some((other) => other.label === row.label && other.id !== row.id)
                ? ' · ' + row.id
                : ''
            }}{{ 'audio' in row && row.audio ? ' · ' + words.audioInput : '' }}
          </option>
          <option value="online">{{ words.findChat }}…</option>
          <option v-if="role === 'assistant'" value="custom">{{ words.localModel }}</option>
        </select>
        <template v-if="role === 'assistant' && !custom && effort">
          <label for="agent-reasoning" class="reasoning"
            >{{ words.reasoning }}
            <span class="small" id="agent-effort-help">{{
              dirty ? words.reasoningUnsaved : words.reasoningHint
            }}</span>
          </label>
          <select
            id="agent-reasoning"
            class="field"
            :aria-label="words.reasoning"
            aria-describedby="agent-effort-help"
            :disabled="busy || saving || dirty"
            :value="effort.current"
            @change="chooseEffort"
          >
            <option v-for="level in effort.levels" :key="String(level)" :value="level">
              {{ reasoningLabel(String(level), lang) }}
            </option>
          </select>
        </template>
        <div v-if="role === 'assistant' && custom" class="custom">
          <input
            v-model="address"
            :disabled="saving || busy"
            :aria-label="words.localTarget"
            class="field"
            spellcheck="false"
            placeholder="~/Models/…"
            @keydown.enter.prevent.stop="useFolder"
          />
          <button class="btn" :disabled="saving || busy || !address.trim()" @click="useFolder">
            {{ words.applyModel }}
          </button>
        </div>
      </div>
    </template>
  </div>
</template>
<style scoped>
.configure {
  font-size: 12px;
  margin-top: 4px;
}
.heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin: 18px 1px 8px;
}
.heading h3 {
  font-size: 14px;
  margin: 0;
}
.roles {
  border: 1px solid var(--sep);
  border-radius: 12px;
  padding: 0 14px;
}
.role {
  display: grid;
  grid-template-columns: 20px minmax(0, 1fr) minmax(0, 1fr);
  align-items: center;
  gap: 8px 12px;
  padding: 11px 0;
}
.role + .role {
  border-top: 1px solid var(--sep);
}
.role > svg {
  color: var(--label2);
}
label {
  display: grid;
  gap: 2px;
}
.role :is(input, select) {
  width: 100%;
  min-width: 0;
}
.reasoning {
  grid-column: 2;
}
.custom {
  display: flex;
  gap: 8px;
  grid-column: 2/-1;
}
.warn {
  margin: 8px 0;
}
@media (max-width: 570px) {
  .role {
    grid-template-columns: 20px minmax(0, 1fr);
  }
  select {
    grid-column: 2/-1;
  }
}
</style>
