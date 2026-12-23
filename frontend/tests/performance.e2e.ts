import { expect, test } from '@playwright/test'

test('review ties pacing and continuity to the active line without offering an automatic retry', async ({
  page,
  request,
}) => {
  const chapters = '/api/books/000000000000/chapters'
  const { added } = await (await request.post(chapters)).json()
  const url = chapters + '/' + added
  const req = { text: 'Will you go and call for help?', voice: '阿明' }
  const lines = [
    { label: 'NARRATOR', voice: 'NARRATOR', text: 'Ray spoke quickly.' },
    { ...req, label: 'Ray', req, res: { path: 'repair-2.wav', dur: 5 } },
  ]
  try {
    await expect(
      await request.put(url + '/lines', { data: { lines, text: lines.map((l) => l.text).join('\n') } }),
    ).toBeOK()
    const before = await (await request.get(url)).json()
    await page.route('**' + url + '/listen', (route) =>
      route.fulfill({
        json: {
          status: 'check',
          checked: ['signal', 'transcript', 'speaker', 'continuity', 'relative_pace'],
          models: {},
          missing: {},
          issues: [
            { code: 'slower_than_cue', at_s: 0.2 },
            { code: 'role_voice', at_s: 0.2 },
          ],
          heard: req.text,
          similarity: 0.48,
          manuscript_cue: { line: 1, text: lines[0].text },
          direction_target: { kind: 'pace', target: 'fast' },
          relative_pace: { target: 'fast', rate: 106.1, reference: 170, unit: 'words' },
          cast_evidence: { state: 'uncertain', primary: 0.48, alternative: 0.45, voices: 3 },
          continuity: { line: 1, changed: true, previous_voice: 'Guest' },
        },
      }),
    )
    await page.goto('/')
    await page.locator('.ownrow[data-n="' + added + '"]').click()
    await page.locator('#ln1 .txt').click()
    await page.locator('#review-line-tab').click()
    await page.locator('#line-review').getByRole('button', { name: 'Review take' }).click()
    const panel = page.getByRole('dialog', { name: /Review take|检查录音/ })
    await expect(panel.locator('[data-delivery-pace]')).toContainText('106 · Reference 170 words/min')
    await expect(panel.locator('[data-delivery-continuity]')).toContainText('Previous voice · Guest')
    await expect(panel.locator('[data-cast-uncertain]')).toContainText('Voice match uncertain')
    await expect(panel.getByRole('button', { name: /Preview|Use this take/ })).toHaveCount(0)
    await panel.getByRole('button', { name: 'Close' }).click()
    await page.locator('#langsw button[lang="zh-CN"]').click()
    await page.locator('#chapter-tools [data-workspace=review]').click()
    await page.locator('.inbox [data-row="1"] .issue').first().click()
    await expect(panel.locator('[data-delivery-pace]')).toContainText('106 · 参考 170 词/分钟')
    await expect(panel.locator('[data-cast-uncertain]')).toContainText('音色匹配不明确')
    await expect(panel.locator('[data-delivery-continuity]')).toContainText('前次音色 · Guest')
    await panel.getByRole('button', { name: '关闭' }).click()
    expect((await (await request.get(url)).json()).lines).toEqual(before.lines)
  } finally {
    await request.delete(url)
  }
})
