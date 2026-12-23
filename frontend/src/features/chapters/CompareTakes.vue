<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import TakeAudio from '../../components/TakeAudio.vue'
import { lang, tr } from '../../api/shared'
import { auditionOrder, comparisonReasons, type Comparison } from './comparison'

const props = defineProps<{ source: Comparison }>()
const emit = defineEmits<{ close: [] }>()
const ui = (en: string, zh: string) => (lang() === 'zh' ? zh : en)
const reasons = comparisonReasons(ui)
const source = props.source
const bookHistory = 'book' in source
const heading = bookHistory
  ? tr('Saved comparisons')
  : `${tr('Compare takes')} · ${ui('Line', '行')} ${source.number}`
const description = bookHistory ? source.book : source.text
const panel = shallowRef(
  bookHistory ? { enabled: false, current: null, alternatives: [], history: source.history } : source.data,
)
const dialog = ref<HTMLDialogElement>()
const busy = ref(false),
  error = ref(''),
  status = ref('')
const index = ref(0),
  rating = ref(''),
  reason = ref('')
const flip = ref(false)
const reveal = ref(false)
const other = computed(() => panel.value.alternatives[index.value])
const takes = computed(() => auditionOrder(panel.value.current, other.value, flip.value))
const title = (i: number) => (i === 0 ? 'A' : 'B')
const history = computed(() => panel.value.history.filter((x) => x.version !== other.value?.version))
const changed = computed(
  () =>
    rating.value && (rating.value !== other.value?.choice || reason.value !== (other.value?.reason || '')),
)
function stop(except: EventTarget | null = null) {
  dialog.value?.querySelectorAll('audio').forEach((el) => {
    if (el !== except) el.pause()
  })
}
function reset() {
  stop()
  reveal.value = false
  error.value = status.value = ''
  rating.value = other.value?.choice || ''
  reason.value = other.value?.reason || ''
  flip.value = Math.random() < 0.5
}
async function submit(remove?: string) {
  if (busy.value) return
  busy.value = true
  stop()
  error.value = status.value = ''
  try {
    if (remove) {
      await source.withdraw(remove)
      if (!bookHistory) return dialog.value?.close()
      panel.value = { ...panel.value, history: history.value.filter((x) => x.version !== remove) }
      status.value = ui('Comparison withdrawn.', '已撤回对比记录。')
      return
    }
    if (bookHistory) return
    const key = other.value.key
    const result = await source.save(other.value.ticket, rating.value, reason.value)
    panel.value = result
    index.value = result.alternatives.findIndex((x) => x.key === key)
    status.value = ui('Comparison saved with this book.', '对比选择已保存到本书。')
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
onMounted(() => {
  reset()
  dialog.value?.showModal()
})
onBeforeUnmount(() => stop())
</script>

<template>
  <dialog
    ref="dialog"
    aria-labelledby="compareTitle"
    @cancel="busy && $event.preventDefault()"
    @close="emit('close')"
  >
    <div class="sh-head">
      <h2 id="compareTitle">{{ heading }}</h2>
      <p>{{ description }}</p>
    </div>
    <div class="sh-body" :inert="busy">
      <template v-if="takes.length">
        <div class="select">
          <span>{{
            ui('Same words and voice name, in random order.', '台词和声音名称相同，顺序随机。')
          }}</span>
          <select
            v-if="panel.alternatives.length > 1"
            v-model="index"
            :aria-label="ui('Earlier take', '较早版本')"
            @change="reset"
          >
            <option v-for="(take, i) in panel.alternatives" :key="take.key" :value="i">
              {{ ui('Earlier take', '较早版本') }} {{ i + 1 }} · {{ take.seconds?.toFixed(1) }} s
              {{ take.version ? '✓' : '' }}
            </option>
          </select>
        </div>
        <div class="pair">
          <TakeAudio
            v-for="(take, i) in takes"
            :key="take.key"
            :url="take.url"
            :label="ui('Take', '版本') + ' ' + title(i)"
            :badge="
              (reveal || other.version) && panel.current?.key === take.key ? ui('In use', '使用中') : ''
            "
            @play="stop($event)"
          />
        </div>
        <div class="select">
          <span v-if="reveal || other.version">
            {{ ui('In the chapter', '本章当前版本') }} · {{ title(flip ? 1 : 0) }}
          </span>
          <button v-else class="btn" @click="reveal = true">
            {{ ui('Show current take', '显示当前版本') }}
          </button>
        </div>
        <template v-if="panel.enabled">
          <fieldset>
            <legend>{{ ui('Which reading fits the scene?', '哪个版本更符合场景？') }}</legend>
            <label v-for="(take, i) in takes" :key="take.key">
              <input type="radio" name="choice" v-model="rating" :value="take.key" @change="status = ''" />
              {{ ui('Take', '版本') }} {{ title(i) }}
            </label>
            <label
              ><input type="radio" name="choice" v-model="rating" value="tie" @change="status = ''" />{{
                ui('Tie', '一样好')
              }}</label
            >
            <label
              ><input type="radio" name="choice" v-model="rating" value="neither" @change="status = ''" />{{
                ui('Neither', '都不合适')
              }}</label
            >
          </fieldset>
          <label class="select"
            >{{ ui('Reason', '原因') }}
            <select v-model="reason" @change="status = ''">
              <option value="">{{ ui('Optional', '可选') }}</option>
              <option v-for="(caption, key) in reasons" :key="key" :value="key">{{ caption }}</option>
            </select>
          </label>
          <p>
            {{
              ui(
                'Save this choice with the book in your Studio workspace. Saving leaves the audio unchanged and excludes the comparison from training.',
                '点击保存后，选择将存入工作区的本书目录，不用于训练，也不会更改章节音频。',
              )
            }}
          </p>
        </template>
        <p v-else>{{ tr('Feedback recording is off or unavailable') }}</p>
        <div v-if="other.version" class="select">
          <span>{{ status || ui('A comparison is saved for this pair.', '此组对比选择已保存。') }}</span>
          <button class="btn" @click="submit(other.version)">
            {{ ui('Withdraw comparison', '撤回选择') }}
          </button>
        </div>
      </template>
      <p v-else-if="!bookHistory">
        {{
          ui(
            'To compare, save another distinct take with the same words and voice name. Regenerating may return the same audio.',
            '需要另一段台词和声音名称相同、音频不同的录音。再次生成可能得到相同音频。',
          )
        }}
      </p>
      <p v-else-if="!history.length">{{ ui('No saved comparisons.', '暂无已保存的对比记录。') }}</p>
      <details v-if="history.length" :open="bookHistory">
        <summary>
          {{ bookHistory ? tr('Saved comparisons') : ui('Other saved comparisons', '其他对比记录') }} ·
          {{ history.length }}
        </summary>
        <div class="select" v-for="(entry, i) in history" :key="entry.version">
          <span
            >{{ ui('Chapter at review', '对比时所在章') }} {{ entry.chapter }} · {{ ui('Line', '行') }}
            {{ entry.position }} · #{{ i + 1 }}</span
          >
          <button class="btn" @click="submit(entry.version)">{{ ui('Withdraw', '撤回') }}</button>
        </div>
      </details>
      <p v-if="bookHistory && status" role="status">{{ status }}</p>
      <p v-if="error" role="alert">{{ error }}</p>
    </div>
    <div class="sh-foot">
      <button class="btn" :disabled="busy" @click="dialog?.close()">{{ tr('Close') }}</button>
      <button
        v-if="panel.enabled && takes.length"
        class="btn primary"
        :disabled="busy || !changed"
        @click="submit()"
      >
        {{ ui('Save comparison', '保存选择') }}
      </button>
    </div>
  </dialog>
</template>
<style scoped>
dialog {
  width: min(575px, calc(100vw - 24px));
}
.sh-head p {
  max-height: 120px;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.sh-body {
  font-size: 13px;
  line-height: 1.55;
}
p,
.select {
  color: var(--label2);
  margin: 0;
}
.select,
fieldset,
label,
.sample {
  display: flex;
  align-items: center;
  gap: 7px;
}
.select {
  justify-content: space-between;
  flex-wrap: wrap;
}
fieldset {
  border: 0;
  margin: 4px 0 0;
  padding: 0;
  flex-wrap: wrap;
  gap: 8px 18px;
}
fieldset label,
summary {
  cursor: pointer;
}
legend {
  padding: 0;
  margin-bottom: 8px;
  font-weight: 600;
}
.pair {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(200px, 100%), 1fr));
  gap: 10px;
}
input {
  accent-color: var(--accent);
  margin: 0;
}
details .select {
  padding-top: 8px;
}
[role='alert'] {
  color: var(--red);
}
</style>
