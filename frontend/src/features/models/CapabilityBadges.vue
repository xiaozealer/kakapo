<script setup lang="ts">
import { computed } from 'vue'
import { messages } from '../../locales/messages'
import { badges } from './capabilities'
import { runtimeName } from './runtimes'

const props = defineProps<{
  lang: 'en' | 'zh'
  name: string
  operations?: readonly string[]
  namedOnly?: readonly string[]
  runtime?: string | null
  assigned?: readonly string[]
}>()
const words = computed(() => messages[props.lang])
const list = computed(() => badges(props.operations, props.namedOnly))
function about(key: string, named: boolean) {
  if (key === 'capDesignScored') return words.value.capDesignScoredAbout
  if (key === 'capDesignStarter')
    return words.value.capDesignStarterAbout + ' · ' + words.value.capNamedOnly
  return named ? words.value.capNamedOnly : undefined
}
</script>
<template>
  <span
    v-if="list.length || runtime || assigned?.length"
    class="badges"
    role="list"
    :aria-label="words.capCapabilities.replace('{name}', name)"
  >
    <span
      v-for="b in list"
      :key="b.op"
      role="listitem"
      class="badge"
      :class="{ named: b.named }"
      :data-op="b.op"
      :title="about(b.key, b.named)"
      >{{ words[b.key] }}</span
    >
    <span v-if="runtime" role="listitem" class="badge runtime" :data-runtime="runtime">{{
      words.modelRuntime.replace('{runtime}', runtimeName(runtime))
    }}</span>
    <span v-for="role in assigned" :key="role" role="listitem" class="badge assigned">{{
      words.capAssigned.replace('{role}', role)
    }}</span>
  </span>
</template>
<style scoped>
.badges {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin: 3px 0 2px;
}
.badge {
  font-size: 11px;
  line-height: 18px;
  padding: 0 6px;
  border-radius: 5px;
  border: 1px solid var(--sep);
  color: var(--label2);
}
.badge.named {
  border-style: dashed;
}
.badge.runtime {
  color: var(--label3, var(--label2));
}
.badge.assigned {
  border-color: var(--accent);
  color: var(--accent);
}
</style>
