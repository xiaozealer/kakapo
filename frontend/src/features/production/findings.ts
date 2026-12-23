// Labels describe what the listener can try. The server always checks the
// saved take, the available models and the candidate before issuing a ticket.
import { type Finding, type Row, category } from '../chapters/chapterReview'
import { issueName, ui } from '../chapters/review'

export function offset(row: Pick<Row, 'issues'>) {
  return (
    row.issues?.find((i) => i.at_s != null && Number.isFinite(i.at_s) && i.at_s >= 0)?.at_s ?? undefined
  )
}
export function time(seconds: number) {
  return ui(seconds.toFixed(1) + ' s', seconds.toFixed(1) + ' 秒')
}
export function repairKind(issues?: Pick<Finding, 'code'>[]) {
  const has = (...codes: string[]) => issues?.some((i) => codes.includes(i.code))
  if (has('repeated_line')) return 'duplicate'
  if (has('silent', 'nonfinite', 'saturation', 'hidden_clipping', 'reference_audio')) return 'signal'
  if (has('words')) return 'words'
  if (has('role_voice', 'ambiguous_cast', 'voice')) return 'cast'
  if (has('cast')) return 'voice'
  if (has('voiced_whisper', 'script_whisper')) return 'whisper'
  if (has('slow')) return 'pace'
  if (has('rushed') && issues?.length === 1) return 'slower'
  if (has('pause', 'rushed', 'slower_than_cue', 'faster_than_cue', 'delivery', 'script_laughter'))
    return 'direction'
  if (has('click', 'level_jump')) return 'level'
  if (has('homophone', 'contraction', 'readings_differ')) return 'variant'
  return 'other'
}
export function previewable(row: Row) {
  if (
    !row.path ||
    !row.revision ||
    row.state !== 'checked' ||
    row.ignored ||
    row.locked ||
    category(row) !== 'attention'
  )
    return false
  // Flattened peaks alone require listening. An isolated word substitution
  // cannot trigger a retake either. For truncated evidence let the server decide.
  if (row.issues?.length === 1) {
    const code = row.issues[0].code
    if (code === 'hidden_clipping') return false
    const diffs = row.differences
    if (
      code === 'words' &&
      diffs?.length &&
      diffs.length < 4 &&
      diffs.every((d) => d.kind && d.kind !== 'delete')
    )
      return false
  }
  return ['duplicate', 'signal', 'words', 'voice', 'whisper', 'pace', 'slower'].includes(
    repairKind(row.issues),
  )
}
export function previewTitle(row: Row) {
  switch (repairKind(row.issues)) {
    case 'duplicate':
      return ui('Preview without repeat', '试听去重版')
    case 'signal':
      return ui('Preview fresh take', '试听新录音')
    case 'words':
      return ui('Preview wording repair', '试听台词修复')
    case 'voice':
      return ui('Preview voice repair', '试听音色修复')
    case 'whisper':
      return ui('Preview whisper', '试听耳语版')
    case 'slower':
      return ui('Preview slower take', '试听放慢版')
    case 'pace':
      return ui('Preview faster take', '试听加速版')
    default:
      return ui('Preview repair', '试听修复版')
  }
}
export function repairReason(reason?: string) {
  switch (reason) {
    case 'ignored':
      return ui('Reopen this finding to try a repair.', '重新打开此问题后可尝试修复。')
    case 'locked':
      return ui(
        'The take is locked or approved. Listen and review it manually.',
        '录音已锁定或确认，请手动复听。',
      )
    case 'approved':
      return ui('An approved take is protected.', '已确认的录音受到保护。')
    case 'shared':
      return ui(
        'Multiple lines use this take. Check them before editing.',
        '多句共用此录音，编辑前请逐句确认。',
      )
    case 'missing':
      return ui(
        'No saved audio for this line. Generate a take in Script.',
        '此句没有已保存的录音，请先在台词页生成。',
      )
    case 'unavailable':
      return ui('A required local check or model is unavailable.', '所需的本机检查或模型暂不可用。')
    case 'failed_checks':
      return ui(
        'The alternative did not pass the required checks. The original stays in use.',
        '备选录音未通过所需检查，保留原版。',
      )
    case 'no_issue':
      return ui('The latest check did not reproduce this finding.', '最新检查没有重现此问题。')
    case 'manual_voice':
      return ui(
        'Compare the assigned voice with the surrounding lines before recasting.',
        '请对比相邻台词的音色后再调整选角。',
      )
    case 'manual_words':
      return ui(
        'Speech recognition can confuse similar sounds. Listen before changing pronunciation.',
        '识别可能混淆相似读音，请先复听再调整发音。',
      )
    case 'manual_delivery':
      return ui(
        'Acting needs a listening decision. Adjust the direction in Script.',
        '请先听表演，再到台词页调整指导。',
      )
    case 'manual_level':
      return ui(
        'Choose the cut or level by ear in the recording editor.',
        '请在录音编辑器中试听并调整切口或音量。',
      )
    case 'manual_pace':
      return ui(
        'Check pauses and direction. Only verified narration with a pace target can be sped up.',
        '请检查停顿和表演指导。仅对已核实且设置语速目标的旁白提供加速。',
      )
    case 'unsupported':
      return ui(
        'No verified automatic repair for this finding. Review the take manually.',
        '此问题暂无可验证的自动修复，请手动复听。',
      )
    default:
      return ui('Could not verify an alternative for this line.', '未能核实此句的备选录音。')
  }
}
export function guidance(row: Pick<Row, 'issues' | 'locked' | 'ignored'>) {
  if (row.ignored) return repairReason('ignored')
  if (row.locked) return repairReason('locked')
  switch (repairKind(row.issues)) {
    case 'voice':
    case 'cast':
      return repairReason('manual_voice')
    case 'words':
    case 'variant':
      return repairReason('manual_words')
    case 'whisper':
    case 'direction':
      return repairReason('manual_delivery')
    case 'level':
      return repairReason('manual_level')
    case 'slower':
    case 'pace':
      return repairReason('manual_pace')
    default:
      return repairReason('unsupported')
  }
}
export function requestText(row: Row) {
  // These are labels in a command. Avoid a dialogue-only speaker filter
  // (台词), a second performance instruction or an unnamed exception.
  const labels: Record<string, string> = {
    words: ui('Wording mismatch', '文字不符'),
    repeated_line: ui('Repeated sentence', '整句重复'),
    voiced_whisper: ui('Whispering sounds voiced', '耳语中可能有正常发声'),
    script_whisper: ui('Whispering expected', '原文提示耳语'),
    delivery: ui('Delivery mismatch', '语气不符'),
  }
  const note = row.issues
    ?.map(
      (i) =>
        (labels[i.code] ?? issueName(i.code)) +
        (i.at_s != null && Number.isFinite(i.at_s) ? ' · ' + time(i.at_s) : ''),
    )
    .join(ui(', ', '，'))
  return ui(
    'Review flagged line ' +
      (row.index + 1) +
      ' (' +
      note +
      '). Suggest a fix for this line only, keeping the surrounding takes.',
    '请只针对第 ' + (row.index + 1) + ' 句的复听标记（' + note + '）提出修复建议。',
  )
}
