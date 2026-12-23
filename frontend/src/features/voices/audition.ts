import { ui, unavailable } from '../chapters/review'

interface Finding {
  code: string
  at_s?: number | null
}
interface Clip {
  url: string
  text: string
}
interface Report {
  contract: 'review/1'
  workflow: 'voice_clone' | 'voice_design'
  checked: string[]
  recommendation: 'ask' | 'accept' | 'regenerate' | 'repair'
  evidence: {
    transcript?: { heard: string | null }
    speaker?: { similarity: number | null }
    quality?: { score: number }
  }
  missing: Record<string, string>
  uncertain: Record<string, string>
  findings: Finding[]
  models: Record<string, string>
}
interface Audition {
  url: string
  text: string
  model: string
  source: {
    basis: string
    design?: { description?: string; model?: string }
    breeze: boolean
    check_models: string[]
    review_policy: string
  }
  reference: Clip & { issues: Finding[] }
  supporting: Clip[]
  review: Report
}
export interface VoiceSource {
  title: string
  model: string
  reference: Clip
  line?: string
  basis: string
  brief?: string
  breeze: boolean
  basisLabel: (basis: string) => string
  preview: (text: string) => Promise<Audition>
  advice: (code: string) => string
}

export function unavailableChecks(missing: Report['missing']) {
  // The shared report may include both the failed operation and the check it supports.
  const keys = new Set(
    Object.keys(missing).map((name) => {
      if (name === 'speaker') return 'embed_speaker/1'
      if (name === 'transcript') return 'transcribe/1'
      if (name === 'quality' || name === 'score_quality/1') return ui('Speech quality', '语音质量')
      if (name === 'artifacts') return ui('Artifacts', '音频瑕疵')
      return name
    }),
  )
  return unavailable([...keys])
}

export function status(report: Report) {
  if (report.findings.length) return ui('Listen again', '需要复听')
  if (Object.keys(report.missing).length) return ui('Partial review', '检查未完成')
  return ui('Check by ear', '请试听确认')
}
