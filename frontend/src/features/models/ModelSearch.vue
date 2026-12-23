<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import MetadataAdvice from './MetadataAdvice.vue'
import { commands as api, type hub } from './catalog'
import { tr } from '../../api/shared'
import ModelRow from './ModelRow.vue'
import Icon from '../../components/Icon.vue'
const props = defineProps<{ view: ReturnType<typeof hub> }>()
const compatible = ref(false)
watch(
  () => props.view.session,
  () => {
    compatible.value = false
  },
)
const rows = computed(() => props.view.rows.filter((r) => !compatible.value || r.runsHere))
const results = computed(() =>
  props.view.results.filter((x) => !compatible.value || (x.localRow ? x.localRow.runsHere : x.runs)),
)
</script>
<template>
  <Teleport to="#hubform">
    <select
      v-if="view.tasks.length > 1"
      class="field"
      :aria-label="tr('Find a Model')"
      :value="view.task"
      :disabled="view.adding"
      @change="api.task(($event.target as HTMLSelectElement).value)"
    >
      <option v-for="task in view.tasks" :key="task.id" :value="task.id">{{ task.label }}</option>
    </select>
  </Teleport>
  <label class="small hub-filter"
    ><input type="checkbox" v-model="compatible" />{{ tr('Compatible only') }}</label
  >
  <p
    v-if="compatible && (view.results.length || view.rows.length) && !results.length && !rows.length"
    class="small"
    role="status"
  >
    {{ tr('No compatible builds in these results.') }}
    <button class="linkbtn" @click="compatible = false">{{ tr('Show all results') }}</button>
  </p>
  <template v-if="rows.length">
    <div class="lbl-top">{{ tr('Models for this') }}</div>
    <div class="group"><ModelRow v-for="r in rows" :key="r.id" :row="r" :busy="view.busy" /></div>
  </template>
  <Teleport to="#hublist">
    <p v-if="view.busy" role="status" class="small">
      {{
        tr(
          'You can keep searching while setup runs. Wait for setup to finish before starting another download.',
        )
      }}
    </p>
    <template v-if="results.length">
      <div class="lbl-top">{{ tr('On Hugging Face') }}</div>
      <div class="group">
        <template v-for="x in results" :key="x.repo">
          <ModelRow v-if="x.localRow" :row="x.localRow" :busy="view.busy" :source-url="x.url" />
          <div v-else class="gr setrow">
            <div class="glabel">
              <b
                ><a :href="x.url" target="_blank" rel="noopener">{{ x.name }}</a></b
              >
              <span v-if="x.gated" class="tag">{{ tr('gated') }}</span><span class="hint meta">{{
                x.meta
              }}</span>
              <span v-if="!x.runs" class="hint">
                <strong>{{
                  x.compatibility === 'unknown' ? tr('Compatibility unknown') : tr('No compatible build')
                }}</strong>
                · {{ x.reason }}
              </span>
              <template v-else
                ><span v-for="note in x.hints" :key="note" class="hint meta">{{ note }}</span></template
              >
              <MetadataAdvice v-if="!x.runs && !x.family && !x.gated" :repo="x.repo" />
            </div>
            <div class="act">
              <span v-if="x.added" class="ok"><Icon name="check" />{{ tr('Added') }}</span>
              <button
                v-else-if="x.runs"
                class="btn"
                :disabled="view.busy || view.adding"
                @click="api.add(x.index)"
              >
                {{ tr('Download') }}
              </button>
            </div>
          </div>
        </template>
      </div>
    </template>
  </Teleport>
</template>
