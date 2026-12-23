import { expect, test, type Page } from '@playwright/test'
import { hear } from './musicAudition'

async function check(page: Page) {
  await page.goto('/')
  await page.locator('#projlist .pj-item').filter({ hasText: 'Music rehearsal' }).click()
  await page.locator('#projview [data-workspace=review]').click()
  await page.getByRole('button', { name: 'Check an output' }).click()
  const form = page.locator('.output-review')
  await form.locator('[name=workflow]').selectOption('drama')
  await form.locator('[name=output]').selectOption('mix')
  await form.locator('[name=music_break_clip]').selectOption('c1')
  await form.getByRole('button', { name: 'Run review' }).press('Enter')
  await expect(form.locator('[data-music-break]')).toContainText('The last question')
  return form
}

test('a music break preserves all other clips and sounds identical after save and undo', async ({
  page,
  request,
}) => {
  const projects: { id: string; name: string }[] = await (await request.get('/api/projects')).json()
  const base = '/api/projects/' + projects.find((p) => p.name === 'Music rehearsal')!.id
  const load = async () => (await request.get(base)).json()
  const before = await load()
  const form = await check(page)
  const save = form.getByRole('button', { name: 'Save music take' })
  await expect(save).toBeDisabled()
  const original = await hear(form, /Current mix/)
  await expect(save).toBeDisabled()
  const proposed = await hear(form, /Music break/)
  expect(proposed).not.toEqual(original)
  await expect(save).toBeEnabled()
  expect(await load()).toEqual(before)
  await save.click()
  await expect(form.locator('[data-score-result]')).toContainText('Music break saved')
  const after = await load()
  expect(after.clips.c1).toEqual(before.clips.c1)
  expect(after.clips.c3).toEqual(before.clips.c3)
  expect(after.tracks).toEqual(before.tracks)
  expect(after.clips.c2.chosen).not.toBe(before.clips.c2.chosen)

  const reopened = await check(page)
  await expect(reopened.locator('[data-music-break]')).toHaveAttribute('data-score-repair', 'undo')
  expect(await hear(reopened, /Listen near/)).toEqual(proposed)
  await reopened.getByRole('button', { name: 'Undo music break' }).click()
  await expect(reopened.locator('[data-score-result]')).toContainText('Previous music take restored')
  expect((await load()).clips.c2.chosen).toBe(before.clips.c2.chosen)
  await reopened.getByRole('button', { name: 'Check mix again' }).click()
  expect(await hear(reopened, /Current mix/)).toEqual(original)
})
