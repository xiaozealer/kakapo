<script setup lang="ts">
import { tr } from '../../api/shared'
import Icon from '../../components/Icon.vue'
import { edit, type Recording } from './controller'
defineProps<{ v: Recording }>()
const ranges = [
  { field: 'num_steps', key: 'steps', id: 'edsteps', label: 'Steps' },
  { field: 'guidance_scale', key: 'guidance', id: 'edcfg', label: 'Guidance' },
  { field: 'speaker_scale', key: 'strength', id: 'edspk', label: 'Strength' },
] as const
const voices = [true, 'auto', false] as const
function display(e: Event, digits: number) {
  const el = e.target as HTMLInputElement
  el.nextElementSibling!.textContent = Number(el.value).toFixed(digits)
}
</script>
<template>
  <details class="ed-more" :open="v.showSet" @toggle="edit.expand('showSet', $event)">
    <summary>
      <Icon name="chev" />{{ tr('Settings')
      }}<span class="sum">{{ v.qualityName }} · {{ tr('seed {n}', { n: v.opts.seed }) }}</span>
    </summary>
    <div class="ed-grid">
      <span class="lab tipw" tabindex="0"
        >{{ tr('Quality') }}<i class="qi">ⓘ</i
        ><span class="tip" role="tooltip">{{ v.tips.quality }}</span></span
      >
      <div class="wide">
        <span class="segctl" role="group" :aria-label="tr('Quality')"
          ><button
            v-for="q in v.quality"
            :key="q.n"
            :aria-pressed="v.opts.num_steps === q.n"
            @click="edit.opt('num_steps', q.n)"
          >
            {{ q.name }} · {{ q.n }}
          </button></span
        >
      </div>
      <template v-for="r in ranges" :key="r.field">
        <template v-if="r.key === 'strength'">
          <span class="lab tipw" tabindex="0"
            >{{ tr('Keep the voice') }}<i class="qi">ⓘ</i
            ><span class="tip" role="tooltip">{{ v.tips.voice }}</span></span
          >
          <div class="wide">
            <span class="segctl" role="group" :aria-label="tr('Speaker guidance')"
              ><button
                v-for="(value, i) in voices"
                :key="i"
                :aria-pressed="v.opts.use_xvector === value"
                @click="edit.opt('use_xvector', value)"
              >
                {{ tr(['On', 'Auto', 'Off'][i]) }}
              </button></span
            >
          </div>
        </template>
        <label class="lab tipw" :for="r.id" tabindex="0"
          >{{ tr(r.label) }}<i class="qi">ⓘ</i
          ><span class="tip" role="tooltip">{{ v.tips[r.key] }}</span></label
        >
        <input
          type="range"
          :id="r.id"
          :min="r.key === 'steps' ? 1 : 0"
          :max="r.key === 'steps' ? 32 : 3"
          :step="r.key === 'steps' ? 1 : 0.1"
          :disabled="r.key === 'strength' && v.opts.use_xvector === false"
          :value="v.opts[r.field]"
          @input="display($event, r.key === 'steps' ? 0 : 1)"
          @change="edit.opt(r.field, +($event.target as HTMLInputElement).value)"
        />
        <output>{{
          r.key === 'strength' && v.opts.use_xvector === false
            ? tr('off')
            : v.opts[r.field].toFixed(r.key === 'steps' ? 0 : 1)
        }}</output>
      </template>
      <label class="lab tipw" for="edode" tabindex="0"
        >{{ tr('Solver') }}<i class="qi">ⓘ</i
        ><span class="tip" role="tooltip">{{ v.tips.solver }}</span></label
      >
      <div class="wide">
        <select
          class="field"
          id="edode"
          :value="v.opts.ode_method"
          @change="edit.opt('ode_method', ($event.target as HTMLSelectElement).value)"
        >
          <option v-for="m in v.info.ode_methods" :key="m" :value="m">
            {{ m === 'rk4' ? 'RK4' : m[0].toUpperCase() + m.slice(1) }}
          </option>
        </select>
      </div>
      <label class="lab tipw" for="edseed" tabindex="0"
        >{{ tr('Seed') }}<i class="qi">ⓘ</i><span class="tip" role="tooltip">{{ v.tips.seed }}</span></label
      >
      <div class="wide">
        <input
          class="field"
          type="number"
          id="edseed"
          :value="v.opts.seed"
          @change="
            edit.opt('seed', Math.max(0, Math.floor(+($event.target as HTMLInputElement).value || 0)))
          "
        />
        <button
          class="btn"
          @click="edit.opt('seed', Math.floor(Math.random() * 2147483647))"
          :title="tr('Another seed: the same edits give another take')"
        >
          <Icon name="regen" />{{ tr('New Seed') }}
        </button>
        <button class="linkbtn" @click="edit.reset">{{ tr("Makers' Defaults") }}</button>
      </div>
    </div>
  </details>
</template>
