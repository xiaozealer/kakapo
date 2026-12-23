<script setup lang="ts">
import { tr } from '../../api/shared'
import Icon from '../../components/Icon.vue'
import WordStrip from './WordStrip.vue'
import EditForm from './EditForm.vue'
import Settings from './Settings.vue'
import { edit, type Recording } from './controller'
defineProps<{ v: Recording | null }>()
</script>
<template>
  <div v-if="!v" class="ed-off">
    {{
      tr(
        'The editing model, dots.tts.edit, is not installed on this computer. It runs in its own Python environment (KAKAPO_DOTS_PYTHON, default work/venv-dots).',
      )
    }}
    <button class="btn" @click="edit.setup">{{ tr('Models…') }}</button>
  </div>
  <template v-else>
    <div class="ed-sec">
      <h4>{{ tr('Say how it should change') }}</h4>
      <div class="ed-note">
        <input
          class="field"
          data-fid="note"
          :placeholder="tr('e.g. sadder and slower on the second half, with a pause before the last word')"
          :value="v.note"
          :aria-label="tr('The change, in words')"
          :disabled="v.busy"
          @input="edit.note(($event.target as HTMLInputElement).value)"
          @keydown.enter="!$event.isComposing && !v.planning && edit.plan()"
        />
        <button class="btn" @click="edit.plan" :disabled="v.busy || v.planning">
          <span class="spin" v-if="v.planning" /><Icon v-else name="sparkles" />{{
            tr(v.planning ? 'Thinking…' : 'Suggest Edits')
          }}
        </button>
      </div>
      <div v-for="(hint, i) in v.hint" :key="i" class="ed-msg" :class="{ warn: v.plan?.error }">
        {{ hint }}
      </div>
    </div>
    <div class="ed-sec">
      <h4>
        {{ tr(v.takes.length > 1 ? 'Take {k} of {n}' : 'Take {k}', { k: v.take, n: v.takes.length }) }} ·
        {{ v.length }}
        <span
          v-if="v.base"
          class="small"
          :title="
            tr(
              'These edits made the take in the chapter. Changing them and applying makes a new take from this one, not an edit of an edit.',
            )
          "
          >{{ tr('its edits made take {k}', { k: v.used + 1 }) }}</span
        >
        <span class="sp" /><button class="linkbtn" :data-src="v.url" @click="edit.play(v.url)">
          <Icon name="play" />{{ tr('Play') }}
        </button>
        <button class="linkbtn" @click="edit.all" :disabled="v.busy">
          {{ tr(v.clip ? 'Select All' : 'Select the whole line') }}
        </button>
      </h4>
      <WordStrip :v="v" />
      <div v-if="v.mode === 'code'" class="small ed-hint">
        {{ tr('Editing the code: the marks show what it does. Switch to Visual to select words.') }}
      </div>
      <div v-else-if="!v.sel" class="small ed-hint">
        {{
          tr(
            "Select words to change how they are said: click a word, drag across several, or Shift-click to extend. Click between two words to add a pause or new words there. Click an edit's number to change it. Edits can stack on the same words; they are then made in passes.",
          )
        }}
      </div>
      <template v-else>
        <div class="ed-here" v-if="v.here.length">
          <span class="small">{{ tr('Edits on these words') }}</span>
          <button
            v-for="o in v.here"
            :key="o.index"
            class="chip"
            :class="'k-' + o.kind"
            @click="edit.pick(o.index)"
          >
            {{ o.index + 1 }} · {{ o.name }} {{ o.desc }}
          </button>
        </div>
        <div class="ed-tools">
          <span class="ed-what">{{ v.selected }}</span>
          <button
            v-for="kind in v.tools"
            :key="kind"
            class="btn tool"
            :class="['k-' + (kind === 'describe' ? 'emotion' : kind), { on: v.activeTool === kind }]"
            @click="edit.form(kind)"
            :disabled="v.busy"
          >
            <i class="dot" />{{ v.names[kind] }}
          </button>
          <button class="ib sm" :aria-label="tr('Clear the selection')" @click="edit.cancel">
            <Icon name="x" />
          </button>
        </div>
        <EditForm v-if="v.form" :v="v" />
      </template>
    </div>
    <div class="ed-sec">
      <h4>
        {{ tr('Edits')
        }}<span v-if="v.mode !== 'code' && v.passes > 1" class="small">{{
          tr('{n} passes', { n: v.passes })
        }}</span>
        <span class="sp" /><button
          v-if="v.mode !== 'code' && v.ops.length"
          class="linkbtn"
          @click="edit.clear"
          :disabled="v.busy"
        >
          {{ tr('Clear All') }}
        </button>
        <span
          v-if="!v.clip"
          class="segctl"
          role="group"
          :aria-label="tr('Edits as marks or as the model\'s code')"
        >
          <button
            v-for="mode in ['ui', 'code']"
            :key="mode"
            :aria-pressed="v.mode === mode"
            @click="edit.mode(mode)"
            :disabled="v.busy"
          >
            {{ tr(mode === 'ui' ? 'Visual' : 'Code') }}
          </button>
        </span>
      </h4>
      <template v-if="v.mode === 'code'">
        <textarea
          class="field ed-code"
          data-fid="code"
          :rows="Math.max(3, v.code.split('\n').length + 1)"
          spellcheck="false"
          autocapitalize="off"
          :aria-label="tr('The instructions for the model, one pass per line')"
          @input="edit.code(($event.target as HTMLTextAreaElement).value)"
          :disabled="v.busy"
          :value="v.code"
        />
        <div class="ed-codemsg" id="edcodemsg">
          <span class="ed-err" v-if="v.codeErr">{{ v.codeErr }}</span><span
            v-else-if="v.codeInfo"
            class="small"
            >{{ tr('it will say: {text}', { text: v.codeInfo.target_text }) }}</span
          >
        </div>
        <details class="ed-more" :open="v.showHelp" @toggle="edit.expand('showHelp', $event)">
          <summary><Icon name="chev" />{{ tr('Tags the model reads') }}</summary>
          <div class="ed-ins">{{ v.help }}</div>
        </details>
      </template>
      <template v-else>
        <div class="ed-ops">
          <span
            v-for="o in v.operations"
            :key="o.index"
            class="ed-op"
            :class="['k-' + o.kind, { cur: v.form?.idx === o.index }]"
          >
            <button class="open" @click="edit.pick(o.index)" :title="tr('Change this edit')">
              <span class="n">{{ o.index + 1 }}</span><b>{{ o.name }}</b
              ><span class="d">{{ o.desc }}</span>
            </button>
            <button
              class="ib sm"
              :aria-label="tr('Remove edit {n}', { n: o.index + 1 })"
              @click="edit.remove(o.index)"
            >
              <Icon name="x" />
            </button>
          </span>
          <span v-if="!v.operations.length" class="ed-empty">{{
            tr(
              'None yet. Select words, or describe the change above. Edits on different words are made in one pass; edits on the same words, in passes.',
            )
          }}</span>
        </div>
        <div v-for="m in v.merges" :key="m.ks.join()" class="ed-msg">
          <Icon name="sparkles" /><span
            >{{
              tr(
                'Edits {ks} are on the same words, so they take a pass each. As one description, “{desc}”, they take one pass; it is softer and less exact than the numbers.',
                { ks: m.ks.map((k) => k + 1).join(' + '), desc: m.desc },
              )
            }}
            <button class="linkbtn" @click="edit.merge(m.ks)" :disabled="v.busy">
              {{ tr('Merge them') }}
            </button></span
          >
        </div>
        <div v-if="!v.clip" class="ed-clean k-enhance">
          <label for="edenh"
            >{{ tr('Clean up the sound')
            }}<span class="hint">{{
              tr('Remove background noise and room echo from {what}', { what: tr('the whole line') })
            }}</span></label
          >
          <input
            class="switch"
            type="checkbox"
            role="switch"
            id="edenh"
            data-fid="enh"
            :checked="v.enhance"
            @change="edit.clean(($event.target as HTMLInputElement).checked)"
          />
        </div>
      </template>
      <div class="ed-preview" v-if="v.preview">
        <button
          class="ib sm"
          :data-src="v.preview.url"
          :aria-label="tr('Play the preview')"
          @click="edit.play(v.preview.url)"
        >
          <Icon name="play" />
        </button>
        <span class="t"
          ><b>{{ tr('Preview') }}</b> · {{ tr('{n} steps', { n: v.preview.steps }) }},
          {{ v.preview.length }} · {{ tr('Apply keeps it as it is') }}</span
        >
        <button
          v-if="v.opts.num_steps > v.preview.steps"
          class="linkbtn"
          @click="edit.remake"
          :disabled="v.busy"
        >
          {{ tr('Re-make at {q}', { q: v.qualityName }) }}
        </button>
        <button class="ib sm" :aria-label="tr('Discard the preview')" @click="edit.discard">
          <Icon name="x" />
        </button>
      </div>
    </div>
    <Settings v-if="!v.clip" :v="v" />
    <details
      v-if="v.prev && v.mode !== 'code'"
      class="ed-more"
      :open="v.showIns"
      @toggle="edit.expand('showIns', $event)"
    >
      <summary><Icon name="chev" />{{ tr('What the model is told') }}</summary>
      <div class="ed-ins">
        <span
          v-for="(piece, i) in v.prev.instruction.split(/(<[^>]*>)/g)"
          :key="i"
          :class="{ tg: i % 2 }"
          >{{ piece }}</span
        >
      </div>
      <div v-if="v.prev.target_text !== v.text" class="small">
        {{ tr('It will say: {text}', { text: v.prev.target_text }) }}
      </div>
    </details>
    <details
      v-if="!v.clip && v.takes.length > 1"
      class="ed-more"
      :open="v.showTakes"
      @toggle="edit.expand('showTakes', $event)"
    >
      <summary>
        <Icon name="chev" />{{ tr('Takes')
        }}<span class="sum"
          >{{ v.takes.length }} ·
          {{
            v.used ? tr('edit {n} in the chapter', { n: v.used }) : tr('the generated one in the chapter')
          }}</span
        >
      </summary>
      <div class="ed-takes">
        <div v-for="(tk, n) in v.takes" :key="n" class="ed-take" :class="{ cur: tk.current }">
          <button
            class="ib sm"
            :data-src="tk.res.url"
            :aria-label="tr('Play take {n}', { n: n + 1 })"
            :disabled="!tk.res.url"
            @click="edit.play(tk.res.url)"
          >
            <Icon name="play" />
          </button>
          <span class="t" :title="tk.text"
            ><b>{{ n ? tr('Edit {n}', { n }) : tr('Generated') }}</b
            >{{ tk.label }} · {{ tk.duration }} {{ tk.text !== v.takes[0].text ? tk.text : '' }}</span
          >
          <span class="inch" v-if="tk.current"><Icon name="check" />{{ tr('In the chapter') }}</span
          ><button class="btn" v-else @click="edit.use(n)" :disabled="v.busy || !tk.res.url">
            {{ tr('Use This Take') }}
          </button>
        </div>
      </div>
    </details>
  </template>
</template>
