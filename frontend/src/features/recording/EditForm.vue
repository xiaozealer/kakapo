<script setup lang="ts">
import { computed } from 'vue'
import { tr } from '../../api/shared'
import Choices from './Choices.vue'
import { edit, type Recording } from './controller'
const props = defineProps<{ v: Recording }>()
const f = computed(() => props.v.form!)
const word = computed(() => ['insert', 'replace'].includes(f.value.kind))
const speeds = [0.7, 0.85, 1.15, 1.3]
</script>
<template>
  <div class="ed-form" :class="'k-' + f.kind">
    <div v-if="f.kind === 'emotion'" class="ed-row">
      <Choices
        field="mode"
        :values="['type', 'desc']"
        :labels="[tr('Choose an emotion'), tr('Describe it')]"
        :current="f.mode"
        :label="tr('How the emotion is given')"
      />
    </div>
    <template v-if="word">
      <input
        class="field"
        data-fid="text"
        :placeholder="tr(f.kind === 'replace' ? 'The new words' : 'The words to add here')"
        :value="f.text"
        @input="edit.text('text', ($event.target as HTMLInputElement).value)"
        @keydown.enter="!$event.isComposing && edit.commit()"
      />
      <div class="ed-row">
        <span class="small">{{ tr('How the new words are said') }}</span>
        <Choices
          field="emoMode"
          :values="['none', 'type', 'desc', 'pitch', 'rate']"
          :labels="['As around them', 'Emotion', 'Describe', 'Pitch', 'Speed'].map((s) => tr(s))"
          :current="f.emoMode"
          :label="tr('How the new words are said')"
        />
      </div>
    </template>
    <template v-if="(f.kind === 'emotion' && f.mode === 'type') || (word && f.emoMode === 'type')">
      <div class="chips">
        <button
          class="chip k-emotion"
          v-for="e in v.info.emotions"
          :key="e"
          :aria-pressed="e === (word ? f.emoType : f.type)"
          @click="edit.set(word ? 'emoType' : 'type', e)"
        >
          {{ v.emotions[e] || e }}
        </button>
      </div>
      <div class="ed-row">
        <span class="small">{{ tr('Strength') }}</span><Choices
          :field="word ? 'emoLevel' : 'level'"
          :values="[1, 2, 3]"
          :labels="[tr('Slight'), tr('Clear'), tr('Strong')]"
          :current="word ? f.emoLevel : f.level"
          :label="tr('Strength')"
        />
      </div>
    </template>
    <template v-else-if="(f.kind === 'emotion' && f.mode === 'desc') || (word && f.emoMode === 'desc')">
      <input
        class="field"
        :data-fid="word ? 'emodesc' : 'desc'"
        :maxlength="v.info.desc_max"
        :placeholder="
          tr(
            word
              ? 'How the new words sound, e.g. a weary sigh'
              : 'How it sounds, e.g. tense, trembling breath',
          )
        "
        :value="word ? f.emoDesc : f.desc"
        @input="edit.text(word ? 'emoDesc' : 'desc', ($event.target as HTMLInputElement).value)"
        @keydown.enter="!$event.isComposing && edit.commit()"
      />
      <span class="small">{{
        tr(
          'A few words about the sound: pitch, energy, pace, breath, a smile in the voice. About 3–8 words, or 4–16 characters in Chinese.',
        )
      }}</span>
    </template>
    <div class="ed-row" v-else-if="f.kind === 'pitch' || (word && f.emoMode === 'pitch')">
      <span class="small">{{ tr('Lower') }}</span>
      <Choices
        :field="word ? 'saySt' : 'semitones'"
        :values="v.info.pitch"
        :labels="v.info.pitch.map((p) => (p > 0 ? '+' : '−') + Math.abs(p))"
        :current="word ? f.saySt : f.semitones"
        :label="tr('Semitones')"
      />
      <span class="small">{{ tr('Higher') }}</span>
    </div>
    <template v-else-if="f.kind === 'rate' || (word && f.emoMode === 'rate')">
      <div class="ed-row" v-if="!word">
        <span class="small">{{ tr('Slower') }}</span><input
          type="range"
          data-fid="rate"
          :aria-label="tr('Speed')"
          :min="v.info.rate[0]"
          :max="v.info.rate[1]"
          step=".01"
          :value="f.factor"
          @input="edit.rate(+($event.target as HTMLInputElement).value)"
        />
        <span class="small">{{ tr('Faster') }}</span><span class="num" id="edrate">{{
          edit.rateText(f.factor)
        }}</span>
      </div>
      <div class="ed-row">
        <button
          class="chip"
          v-for="n in speeds"
          :key="n"
          :aria-pressed="(word ? f.sayFactor : f.factor) === n"
          @click="word ? edit.set('sayFactor', n) : edit.rate(n, true)"
        >
          {{ n }}×
        </button>
      </div>
    </template>
    <template v-else-if="f.kind === 'pause'">
      <div class="ed-row">
        <Choices
          field="act"
          :values="['ins', 'red']"
          :labels="[tr('Add a pause'), tr('Shorten the pause')]"
          :current="f.act"
          :label="tr('edit|Pause')"
        />
      </div>
      <div class="ed-row">
        <span class="small">{{ tr(f.act === 'red' ? 'By' : 'Length') }}</span><Choices
          field="level"
          :values="[1, 2, 3]"
          :labels="f.act === 'red' ? [tr('A little'), tr('Some'), tr('A lot')] : v.pauses"
          :current="f.level"
          :label="tr('How much')"
        />
      </div>
    </template>
    <div v-if="word && f.emoMode !== 'none'" class="small">
      {{
        tr(
          'New words only exist once the model has said them, so how they are said is one more pass, on the result.',
        )
      }}
    </div>
    <div v-if="f.kind === 'delete'" class="small">
      {{ tr('The selected words are removed; the rest is spoken as before.') }}
    </div>
    <div v-if="f.err" class="ed-err" role="alert">{{ f.err }}</div>
    <div class="inline">
      <span class="sp" /><button class="btn" v-if="f.idx >= 0" @click="edit.remove(f.idx)">
        {{ tr('Remove') }}</button
      ><button class="btn" @click="edit.cancel">{{ tr('Cancel') }}</button
      ><button class="btn primary" @click="edit.commit">
        {{ tr(f.idx >= 0 ? 'Update Edit' : 'Add Edit') }}
      </button>
    </div>
  </div>
</template>
