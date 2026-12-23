import { computed, onBeforeUnmount, ref, shallowRef, watch, type Ref } from 'vue'
import { serverText } from '../../api/shared'
import { session } from '../recording/recordingReview'
import {
  type Brief,
  type Choices,
  type Handle,
  type MusicCue,
  type Report,
  type ReviewRole,
  type ScoreAction,
  comparisons,
  inputs,
  musicBreakLines,
  musicCue,
  request,
  StaleReview,
} from './outputReview'

type Receipt = {
  project: string
  revision: string
  kind: MusicCue['kind']
  line?: string
  action: ScoreAction
}

export function useOutputReview(
  props: { projectId: string; revision: string; kind: string; clipId: string },
  player: Ref<HTMLAudioElement | undefined>,
) {
  const options = shallowRef<Choices>()
  const workflow = ref('mastering'),
    target = ref(''),
    source = ref(''),
    reference = ref('')
  const brief = ref<Brief>({})
  const report = shallowRef<Report>()
  const approval = ref('')
  const saving = ref(false)
  const receipt = shallowRef<Receipt>()
  const error = ref(''),
    busy = ref(''),
    playing = ref('')
  const profile = computed(() => options.value?.profiles[workflow.value])
  const has = (key: string) => !!profile.value?.checks.includes(key)
  const clips = computed(() => options.value?.clips ?? [])
  const selected = computed(() => clips.value.find((c) => c.clip === target.value))
  const moving = computed(() => has('approach') && !!brief.value.approach_from)
  const sources = computed(() => {
    const choices = moving.value ? clips.value.filter((c) => c.playing) : clips.value
    return comparisons(choices, target.value).filter((c) => !moving.value || c.current)
  })
  const musicLines = computed(() => musicBreakLines(clips.value, target.value, profile.value))
  const cue = computed(() => {
    const music = musicCue(report.value, brief.value.music_break_clip)
    if (music && has(music.kind === 'music-break' ? 'music_break' : 'masking')) return music
  })
  const canSource = computed(
    () => moving.value || ['preservation', 'joins', 'translation', 'alignment', 'continuity'].some(has),
  )
  const canReview = computed(
    () =>
      !!options.value &&
      (target.value === 'mix'
        ? profile.value?.mix && clips.value.some((c) => c.playing)
        : !!selected.value),
  )
  const current = (c?: Handle) => (c ? { clip: c.clip, take: c.take } : undefined)
  const handle = (key: string) => current(sources.value.find((c) => c.key === key))
  const payload = computed(() => ({
    contract: options.value?.contract,
    revision: options.value?.revision,
    workflow: workflow.value,
    target: target.value === 'mix' ? { mix: true } : current(selected.value),
    source: canSource.value ? handle(source.value) : undefined,
    reference: has('speaker') ? handle(reference.value) : undefined,
    intent: inputs(brief.value),
  }))
  let controller: AbortController | undefined
  let loadedProject = ''
  let media = ''
  let active = true
  function stop() {
    if (player.value) {
      player.value.pause()
      player.value.removeAttribute('src')
    }
    if (media) URL.revokeObjectURL(media)
    media = ''
    playing.value = ''
  }
  function cancel() {
    controller?.abort()
    controller = undefined
    stop()
    busy.value = ''
  }
  function reset() {
    cancel()
    approval.value = ''
    report.value = undefined
    error.value = ''
  }
  async function run(task: string, action: (signal: AbortSignal) => Promise<void>): Promise<void> {
    cancel()
    const pending = new AbortController()
    controller = pending
    busy.value = task
    error.value = ''
    try {
      await action(pending.signal)
    } catch (e) {
      if (pending.signal.aborted) return
      // A revision conflict invalidates the entire report, including any
      // suggested fixes. Refresh only the inventory, never the model or player.
      if (task !== 'load' && e instanceof StaleReview) return reload(true)
      stop()
      error.value = (e as Error).message
    } finally {
      if (controller === pending) {
        busy.value = ''
        controller = undefined
      }
    }
  }
  function reload(conflict = false) {
    reset()
    return run('load', async (signal) => {
      // A clip ID can be reused or moved in a new snapshot.
      delete brief.value.music_break_clip
      options.value = undefined
      const result: Choices = await (await request(props.projectId, signal)).json()
      if (signal.aborted) return
      options.value = result
      if (loadedProject !== props.projectId || !profile.value) {
        loadedProject = props.projectId
        source.value = reference.value = ''
        brief.value = {}
        const clip = result.clips.find((c) => c.clip === props.clipId)
        workflow.value =
          clip?.kind === 'music'
            ? 'music'
            : clip?.kind === 'effects'
              ? 'sfx'
              : props.kind in result.profiles
                ? props.kind
                : 'mastering'
        target.value = clip?.clip ?? (profile.value?.mix ? 'mix' : result.clips[0]?.clip || '')
      } else {
        // Never redirect a brief to a different recording after an external edit.
        if (target.value === 'mix' ? !profile.value.mix : !selected.value) target.value = ''
        if (!handle(source.value)) source.value = ''
        if (!handle(reference.value)) reference.value = ''
      }
      // Restore a cue only for the exact snapshot returned by our own edit.
      const saved = receipt.value
      if (saved) {
        if (
          saved.project !== props.projectId ||
          saved.revision !== result.revision ||
          target.value !== 'mix'
        )
          receipt.value = undefined
        else if (saved.kind === 'music-break') {
          if (musicLines.value.some((c) => c.clip === saved.line)) brief.value.music_break_clip = saved.line
          else receipt.value = undefined
        } else if (!has('masking')) receipt.value = undefined
      }
      if (conflict)
        error.value = serverText('The project changed. Check the refreshed output and run review again.')
    })
  }
  function choose() {
    brief.value = {}
    reference.value = source.value = ''
    if (!profile.value?.mix && target.value === 'mix') target.value = clips.value[0]?.clip || ''
    else if (workflow.value === 'mastering') target.value = 'mix'
  }
  function check() {
    if (saving.value) return
    receipt.value = undefined
    reset()
    if (!canReview.value) return
    return run('check', async (signal) => {
      const result: Report = await (await request(props.projectId, signal, payload.value)).json()
      if (signal.aborted) return
      const output = result.target
      if (
        result.contract !== 'review/1' ||
        result.workflow !== workflow.value ||
        output?.project !== props.projectId ||
        output.revision !== options.value?.revision ||
        (target.value === 'mix'
          ? !output.mix
          : output.clip !== selected.value?.clip || output.take !== selected.value?.take)
      )
        throw new StaleReview()
      report.value = result
    })
  }
  function play(id: string, at: number = 0, role: ReviewRole = 'target') {
    if (!report.value || saving.value) return
    if (id === playing.value || busy.value === id) return cancel()
    const preview = id === 'score-preview'
    const music = cue.value
    if (preview && music?.repair?.state !== 'preview') return
    if (id === 'score-current' && !music?.passage) return
    if (preview) approval.value = ''
    return run(id, async (signal) => {
      // Both sides of a duck play the entire affected region, even when longer than a normal excerpt.
      const response =
        preview && music
          ? await request(props.projectId, signal, payload.value, `${music.kind}/preview`)
          : id === 'score-current' && music?.kind === 'music-duck'
            ? await request(props.projectId, signal, payload.value, 'music-duck/current')
            : await request(props.projectId, signal, { ...payload.value, role, at_s: at }, 'listen')
      const blob = await response.blob()
      if (signal.aborted || !player.value) return
      session.pause()
      media = URL.createObjectURL(blob)
      player.value.src = media
      playing.value = id
      await player.value.play()
      if (preview && !signal.aborted) approval.value = response.headers.get('X-Preview-Approval') || ''
    })
  }
  async function score(action: ScoreAction) {
    const saved = receipt.value
    const kind = cue.value?.kind ?? saved?.kind
    const state = cue.value?.repair?.state
    if (!kind || saving.value || busy.value || !canReview.value) return
    const canRestore =
      saved?.action === 'apply' &&
      saved.project === props.projectId &&
      saved.revision === options.value?.revision
    if (action === 'apply' ? state !== 'preview' || !approval.value : state !== 'undo' && !canRestore)
      return
    const pid = props.projectId
    const line = brief.value.music_break_clip
    const prior = payload.value
    const body = action === 'apply' ? { ...prior, approval: approval.value } : prior
    stop()
    session.pause()
    approval.value = ''
    error.value = ''
    saving.value = true
    try {
      // A committed edit must finish even if the user closes this panel.
      const result = await (await request(pid, undefined, body, `${kind}/${action}`)).json()
      if (active && prior === payload.value) {
        reset()
        receipt.value = { project: pid, revision: result.revision, kind, line, action }
      }
      await session.reload(pid)
      if (active && props.projectId === pid && !busy.value && options.value?.revision !== result.revision)
        await reload()
    } catch (e) {
      if (!active || props.projectId !== pid) return
      if (e instanceof StaleReview) await reload(true)
      else error.value = (e as Error).message
    } finally {
      saving.value = false
    }
  }
  watch(
    moving,
    (enabled) => {
      source.value = ''
      if (enabled) delete brief.value.side
    },
    { flush: 'sync' },
  )
  watch(
    target,
    () => {
      source.value = reference.value = ''
      delete brief.value.music_break_clip
      if (target.value === 'mix') brief.value.whisper = false
    },
    { flush: 'sync' },
  )
  watch(
    payload,
    () => {
      if (busy.value !== 'load') {
        receipt.value = undefined
        reset()
      }
    },
    { deep: true, flush: 'sync' },
  )
  watch([() => props.projectId, () => props.revision], () => void reload(), { immediate: true })
  onBeforeUnmount(() => {
    active = false
    cancel()
  })
  return {
    options,
    workflow,
    target,
    source,
    reference,
    brief,
    report,
    cue,
    canSave: computed(() => !!approval.value),
    saving,
    receipt,
    score,
    busy,
    error,
    playing,
    profile,
    has,
    clips,
    selected,
    sources,
    musicLines,
    canSource,
    canReview,
    reload,
    choose,
    check,
    play,
    stop,
    cancel,
  }
}
