import { expect, test, type Page } from '@playwright/test'
import { hear } from './musicAudition'

async function check(page: Page, project = 'Music ducking') {
  await page.goto('/')
  await page.locator('#projlist .pj-item').filter({ hasText: project }).click()
  await page.locator('#projview [data-workspace=review]').click()
  await page.getByRole('button', { name: 'Check an output' }).click()
  const form = page.locator('.output-review')
  await form.locator('[name=workflow]').selectOption('mastering')
  await expect(form.locator('[name=output]')).toHaveValue('mix')
  await form.getByRole('button', { name: 'Run review' }).press('Enter')
  return form
}

test('quieter music matches the full audition and undo restores the original after reopening', async ({
  page,
  request,
}) => {
  const projects: { id: string; name: string }[] = await (await request.get('/api/projects')).json()
  const url = '/api/projects/' + projects.find((p) => p.name === 'Music ducking')!.id
  const load = async () => (await request.get(url)).json()
  const before = await load()
  const form = await check(page)
  const card = form.getByRole('group', { name: 'Lower music behind dialogue' })
  await expect(card).toHaveAttribute('data-music-duck', 'preview')
  await expect(card).toContainText('Interview score · −9 dB · 0:02.00 – 0:04.40')
  await expect(card).toContainText('400 ms fades')
  await expect(form.locator('[data-music-break]')).toHaveCount(0)
  await expect(form.locator('.review-values')).toContainText('-1.6 dB')
  const save = card.getByRole('button', { name: 'Save music take' })
  await expect(save).toBeDisabled()
  const original = await hear(form, /Current mix/)
  const duration = () => form.locator('audio').evaluate((a: HTMLAudioElement) => a.duration)
  const seconds = await duration()
  expect(seconds).toBeGreaterThanOrEqual(2.4 + 2 * 0.4)
  await expect(save).toBeDisabled()
  const quieter = await hear(form, /Quieter music/)
  expect(quieter).not.toEqual(original)
  expect(await duration()).toEqual(seconds)
  expect(await load()).toEqual(before)
  await expect(save).toBeEnabled()
  await save.press('Enter')
  const receipt = form.locator('[data-score-result]')
  await expect(receipt).toContainText('Music lowered behind dialogue')
  await expect(receipt).toBeFocused()
  const after = await load()
  expect(after.clips.c1).toEqual(before.clips.c1)
  expect(after.tracks).toEqual(before.tracks)
  expect(after.clips.c2.chosen).not.toBe(before.clips.c2.chosen)
  expect(after.clips.c2.takes).toContain(before.clips.c2.takes[before.clips.c2.chosen])

  const reopened = await check(page)
  const undo = reopened.locator('[data-music-duck="undo"]')
  await expect(undo).toContainText('Interview score · −9 dB')
  await expect(reopened.locator('[data-finding=masked_dialogue]')).toHaveCount(0)
  await expect(reopened.locator('.review-values')).toContainText('7.4 dB')
  expect(await hear(reopened, /Listen to current mix/)).toEqual(quieter)
  await undo.getByRole('button', { name: 'Undo music ducking' }).press('Enter')
  await expect(reopened.locator('[data-score-result]')).toContainText('Previous music take restored')
  const restored = await load()
  expect(restored.clips.c2.chosen).toEqual(before.clips.c2.chosen)
  expect(restored.clips.c2.takes).toEqual(after.clips.c2.takes)
  await reopened.getByRole('button', { name: 'Check mix again' }).click()
  expect(await hear(reopened, /Current mix/)).toEqual(original)
})

test('Chinese controls locate the exact passage without committing a change', async ({ page }) => {
  const form = await check(page)
  const card = form.locator('[data-music-duck="preview"]')
  await expect(card).toBeVisible()
  await page.locator('#langsw button[lang="zh-CN"]').click()
  await expect(card).toContainText('降低对白处的配乐音量')
  await expect(card.getByRole('button', { name: 'B · 降低配乐音量' })).toBeVisible()
  await expect(card.getByRole('button', { name: '保存新配乐版本' })).toBeDisabled()
  await card.getByRole('button', { name: '在时间线上查看' }).press('Enter')
  await expect(page.locator('#pjtime')).toContainText('0:02')
  await expect(page.locator('#pjtl')).toBeVisible()
})

test('layered scores explain why manual mixing is needed and keep the finding playable', async ({
  page,
}) => {
  const form = await check(page, 'Music rehearsal')
  const card = form.locator('[data-music-duck="blocked"]')
  await expect(card).toContainText('only the dialogue and one music clip')
  await expect(card.getByRole('button')).toHaveCount(0)
  await expect(form.locator('[data-finding=masked_dialogue] .play-issue')).toBeEnabled()
  await page.locator('#langsw button[lang="zh-CN"]').click()
  await expect(card).toContainText('对白和一个配乐片段')
})
