// Script, Review, and post-repair checks share one writer per chapter. Claim
// it before flushing edits so a slow save cannot start a superseded scan.
import { onBeforeUnmount, ref, shallowRef, watch, type Ref } from 'vue'
import { scan, ScanError, type ChapterReview, type Row } from '../chapters/chapterReview'
import { ui } from '../chapters/review'
import { publish, same } from './inbox'
import { production } from './workspace'

const checks = new Map<string, AbortController>()
async function check(
  url: string,
  signal: AbortSignal,
  changedOnly: boolean,
  source?: ChapterReview,
  receive?: (rows: Row[]) => void,
) {
  if (signal.aborted) throw new ScanError('interrupted')
  const controller = new AbortController()
  const cancel = () => controller.abort()
  signal.addEventListener('abort', cancel, { once: true })
  checks.get(url)?.abort()
  checks.set(url, controller)
  try {
    const saved = source ?? (await production.scan())
    if (controller.signal.aborted) throw new ScanError('interrupted')
    if (!saved || saved.url !== url) throw new ScanError('changed')
    const results: Row[] = []
    await scan(
      saved,
      controller.signal,
      (row) => {
        if (controller.signal.aborted) return
        results.push(row)
        receive?.(results)
      },
      changedOnly,
    )
    if (controller.signal.aborted) throw new ScanError('interrupted')
    const current = production.source()
    if (
      current?.url !== saved.url ||
      current.references !== saved.references ||
      current.lines.length !== saved.lines.length ||
      saved.lines.some((line, i) => !same(line, current.lines[i]))
    )
      throw new ScanError('changed')
    publish(saved, results)
  } catch (e) {
    if (controller.signal.aborted) throw new ScanError('interrupted')
    throw e
  } finally {
    signal.removeEventListener('abort', cancel)
    if (checks.get(url) === controller) checks.delete(url)
  }
}

export function recheckChanged(source: ChapterReview, signal: AbortSignal): Promise<void> {
  return check(source.url, signal, true, source)
}

export function useChapterCheck(url: Ref<string | undefined>, silence: () => void) {
  const running = ref(false)
  const error = ref('')
  const progress = ref(0)
  const checked = shallowRef<Row[]>([])
  let request: AbortController | undefined
  function stop() {
    request?.abort()
    request = undefined
    running.value = false
    checked.value = []
    silence()
  }
  watch(url, () => {
    stop()
    error.value = ''
  })
  onBeforeUnmount(stop)
  async function start(changedOnly = false) {
    if (!url.value) return false
    stop()
    const control = new AbortController()
    request = control
    running.value = true
    error.value = ''
    progress.value = 0
    try {
      production.stop()
      await check(url.value, control.signal, changedOnly, undefined, (rows) => {
        progress.value = rows.length
        if (rows.length <= 10 || rows.length % 10 === 0) checked.value = rows.slice()
      })
      return !control.signal.aborted
    } catch (e) {
      if (!control.signal.aborted)
        error.value =
          e instanceof ScanError
            ? e.kind === 'changed'
              ? ui(
                  'The chapter changed or is busy. Wait for edits to finish, then check again.',
                  '本章已变更或正在处理。编辑完成后请重试。',
                )
              : ui('Scan interrupted. No results were saved.', '检查中断，未保存检查结果。')
            : (e as Error).message
      return false
    } finally {
      if (control === request) stop()
    }
  }
  return { running, error, progress, checked, start, stop }
}
