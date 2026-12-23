import { expect, test } from 'vitest'
import { subtitleFile } from './protocol'

const text = '1\n00:00:01,100 --> 00:00:06,010\nTime to go.\n'
const link = { label: 'Download', target: 'subtitle', filename: '新录音 2.srt', text }
test('only a plain local subtitle download may be created', () => {
  expect(subtitleFile(link)).toBe(true)
  expect(
    subtitleFile({ ...link, filename: 'clips.vtt', text: 'WEBVTT\n\n' + text.replaceAll(',', '.') }),
  ).toBe(true)
  expect(subtitleFile({ ...link, text: 'javascript:alert(0)' })).toBe(false)
  expect(subtitleFile({ ...link, target: 'exports' })).toBe(false)
  for (const filename of [
    '/etc/hosts.srt',
    'https://example.test/file.srt',
    '..\\file.srt',
    'bad.vtt',
    'hidden.srt.html',
    'foo\u202e.srt',
    '.srt',
  ]) {
    expect(subtitleFile({ ...link, filename })).toBe(false)
  }
})
