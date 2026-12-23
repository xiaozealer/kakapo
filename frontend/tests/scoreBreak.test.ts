import { expect, test, vi } from 'vitest'
import { effectScope, nextTick, reactive, shallowRef } from 'vue'
import { useOutputReview } from '../src/features/reviewer/useOutputReview'

// Exercise the composable in a Vue scope without a browser, project shell or audio device.
vi.mock('vue', async (load) => {
  const vue = await load<typeof import('vue')>()
  return { ...vue, onBeforeUnmount: vue.onScopeDispose }
})
vi.mock('../src/features/recording/recordingReview', () => ({
  session: { pause: vi.fn(), reload: vi.fn() },
}))

test.each(['music-break', 'music-duck'])(
  '%s approval belongs to the heard preview, intent and exact revision',
  async (kind) => {
    const line = kind === 'music-break' ? 'c0' : undefined
    const props = reactive({ projectId: 'p', revision: 'first', kind: 'drama', clipId: '' })
    const player = { pause() {}, removeAttribute() {}, play: vi.fn().mockResolvedValue(undefined), src: '' }
    let revision = 1
    const send = vi.fn(async (url: string, init: RequestInit) => {
      const body = init.body && JSON.parse(String(init.body))
      if (!body)
        return Response.json({
          revision,
          contract: 'review/1',
          profiles: { drama: { mix: true, checks: ['music_break', 'masking'] } },
          clips: ['dialogue', 'music'].map((kind, i) => ({
            kind,
            clip: 'c' + i,
            take: kind,
            takes: [kind],
            playing: true,
            start_s: 1,
            duration_s: 2,
          })),
        })
      expect(body.revision).toBe(revision)
      expect(body.intent.music_break_clip).toBe(line)
      if (url.endsWith('/review'))
        return Response.json({
          contract: 'review/1',
          workflow: 'drama',
          target: { project: 'p', mix: true, revision },
          evidence: line
            ? { music_break: { clip: line, repair: { state: 'preview' } } }
            : {
                masking: {
                  repair: { state: 'preview', clip: 'c1', start_s: 1, end_s: 3, reduction_db: 8 },
                },
              },
        })
      if (url.endsWith(line ? '/review/listen' : '/review/music-duck/current')) {
        expect(body.at_s).toBe(line ? 1 : undefined)
        return new Response('Original')
      }
      expect(url).toContain('/review/' + kind + '/')
      if (url.endsWith('/preview'))
        return new Response('WAV', { headers: { 'X-Preview-Approval': 'ticket' } })
      expect(body.approval).toBe(url.endsWith('/apply') ? 'ticket' : undefined)
      return Response.json({ revision: ++revision })
    })
    vi.stubGlobal('fetch', send)
    const scope = effectScope()
    try {
      const ui = scope.run(() => useOutputReview(props, shallowRef(player as unknown as HTMLAudioElement)))!
      await ui.reload()
      if (line) ui.brief.value.music_break_clip = line
      await ui.check()
      await ui.play('score-current', 1)
      expect(ui.playing.value).toBe('score-current')
      expect(ui.canSave.value).toBe(false)
      await ui.score('apply')
      expect(revision).toBe(1)
      player.play.mockRejectedValueOnce(new Error('Audio device unavailable'))
      await ui.play('score-preview')
      expect(ui.error.value).toContain('unavailable')
      await ui.score('apply')
      expect(revision).toBe(1)
      await ui.play('score-preview')
      expect(ui.canSave.value).toBe(true)
      ui.target.value = 'c0'
      expect(ui.canSave.value).toBe(false)
      expect(ui.brief.value.music_break_clip).toBeUndefined()
      ui.target.value = 'mix'
      if (line) ui.brief.value.music_break_clip = line
      await ui.check()
      await ui.play('score-preview')
      await ui.score('apply')
      expect(ui.canSave.value).toBe(false)
      expect(ui.receipt.value).toMatchObject({ kind, action: 'apply' })
      await ui.score('undo')
      expect(ui.receipt.value).toMatchObject({ kind, action: 'undo' })
      expect(revision).toBe(3)
      ++revision
      props.revision = 'external edit'
      await nextTick()
      await ui.reload()
      expect(ui.brief.value.music_break_clip).toBeUndefined()
      expect(ui.receipt.value).toBeUndefined()
    } finally {
      scope.stop()
      vi.unstubAllGlobals()
    }
  },
)
