import { expect, test } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import { frames, plan, resetModel, script } from './scriptedModel'

test.beforeEach(({ request }) => resetModel(request))
test.afterEach(({ request }) => resetModel(request))

test('subtitle export requires approval and offers a local file and copyable text', async ({
  page,
  request,
}) => {
  await page.goto('/')
  await page.locator('#projlist .pj-item').filter({ hasText: 'Transcript practice' }).click()
  await page.locator('#pjtl [data-cid="c1"]').first().click()
  await page.locator('.assistant-trigger:visible').click()
  const panel = page.locator('#assistant-panel')
  const prompt = panel.locator('.assistant-composer textarea')
  const primary = panel.locator('.assistant-actions .primary')
  // The export tool has no language field, so a model can only explain the limit.
  await script(request, [
    {
      kind: 'unavailable',
      text: 'Bilingual subtitles need timed translations. I can export the saved transcript in its original language.',
    },
  ])
  await prompt.fill('Export English and Chinese subtitles')
  await prompt.press('Enter')
  await expect(panel).toContainText('Bilingual subtitles')
  await expect(primary).toHaveCount(0)
  const exporter = (await frames(request)).frames[0].tools.plan.operations!.export as {
    arguments: Record<string, unknown>
  }
  expect(Object.keys(exporter.arguments)).not.toContain('language')
  for (const format of ['SRT', 'VTT']) {
    await script(request, [plan({ op: 'export', target: 'selected', format: format.toLowerCase() })])
    await prompt.fill('Export English captions as ' + format)
    await prompt.press('Enter')
    await expect(primary).toHaveText('Prepare subtitles')
    await expect(panel.locator('.assistant-subtitles')).toHaveCount(0)
    await primary.click()
    await expect(primary).toHaveText('Download ' + format)
    const attachment = page.waitForEvent('download')
    await primary.click()
    const file = await attachment
    expect(file.suggestedFilename()).toBe('Field notes.' + format.toLowerCase())
    const text = await readFile(await file.path(), 'utf8')
    expect(text.startsWith('WEBVTT\n\n')).toBe(format === 'VTT')
    expect(text).toContain('What changed?')
    expect(text).toContain('Nothing changed.')
    expect(text).toContain(format === 'VTT' ? '00:00:00.250' : '00:00:00,250')
    await panel.locator('.assistant-subtitles summary').click()
    const area = panel.locator('.assistant-subtitles textarea')
    await expect(area).toHaveValue(text)
    await area.focus()
    expect(await area.evaluate((el: HTMLTextAreaElement) => el.selectionEnd - el.selectionStart)).toBe(
      text.length,
    )
  }
})

test('preview actual cleanup, play both sides and save a separate MP3 only after approval', async ({
  page,
  request,
}) => {
  await page.goto('/')
  await page.locator('#projlist .pj-item').filter({ hasText: 'Transcript practice' }).click()
  await page.locator('#pjtl [data-cid="c1"]').first().click()
  await page.locator('.assistant-trigger:visible').click()
  const panel = page.locator('#assistant-panel')
  const prompt = panel.locator('.assistant-composer textarea')
  const primary = panel.locator('.assistant-actions .primary')
  await script(request, [
    plan({ op: 'export', target: 'recordings', format: 'mp3', clean: true, target_lufs: -16 }),
  ])
  await prompt.fill('Clean up all these recordings, match their loudness and export them as MP3s')
  await prompt.press('Enter')
  await expect(primary).toHaveText('Preview copies')
  await expect(panel).toContainText('Field notes')
  await expect(panel).toContainText('-16 LUFS')
  await primary.click()
  await expect(primary).toHaveText('Save to Exports', { timeout: 15_000 })
  const samples = panel.locator('.take-audio')
  await expect(samples).toHaveCount(2)
  for (let index = 0; index < 2; index++) {
    const player = samples.nth(index)
    await player.locator('.toggle').click()
    await expect
      .poll(() => player.locator('audio').evaluate((el: HTMLAudioElement) => el.currentTime))
      .toBeGreaterThan(0)
  }
  await primary.click()
  await expect(panel).toContainText('View exports')
  const saved = panel.locator('audio[src^="/audio?path=studio/exports/"]')
  await expect(saved).toHaveCount(1)
  await expect(saved).toHaveAttribute('src', /\.mp3$/)
  await expect.poll(() => saved.evaluate((el: HTMLAudioElement) => el.duration)).toBeGreaterThan(7.9)
})
