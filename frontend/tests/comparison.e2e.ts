import { expect, test } from '@playwright/test'

test('listen to alternatives, save and withdraw a choice without changing chapter audio', async ({
  page,
  request,
}) => {
  const upload = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'compare.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# First\n\nDid you hear that?\n'),
      },
    },
  })
  expect(upload.ok()).toBe(true)
  const { id } = await upload.json()
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  const text = 'Did you hear that?'
  const voice = 'NARRATOR'
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  try {
    let lineId: string | undefined
    for (const take of [0, 1, 2]) {
      const saved = await request.put(url + '/lines', {
        data: {
          lines: [
            {
              id: lineId,
              text,
              voice,
              label: voice,
              req: { text, voice, take },
              take,
              res: { path: 'comparison-' + take + '.wav', dur: 3 + take },
            },
          ],
        },
      })
      expect(saved.ok()).toBe(true)
      const next: string = (await saved.json()).ids[0]
      if (lineId) expect(next).toBe(lineId)
      lineId = next
    }
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    const open = page.getByRole('button', { name: 'Compare takes' })
    await open.click()
    const sheet = page.getByRole('dialog', { name: /Compare takes/ })
    await sheet.getByRole('button', { name: 'Close' }).click()
    await page.locator('#ln0 .txt').click()
    await page.keyboard.press('Control+k')
    await page.locator('dialog.palette [role=combobox]').fill('Compare performances')
    await page.getByRole('option', { name: /Compare takes/ }).click()
    const save = sheet.getByRole('button', { name: 'Save comparison' })
    await expect(save).toBeDisabled()
    const players = sheet.locator('audio')
    await expect(players).toHaveCount(2)
    for (const p of await players.all()) {
      await p.evaluate((a: HTMLAudioElement) => a.play())
      await expect(p).toHaveJSProperty('muted', true)
    }
    await expect(players.first()).toHaveJSProperty('paused', true)
    await expect(sheet.getByRole('radio', { checked: true })).toHaveCount(0)
    await sheet.getByRole('button', { name: 'Show current take' }).click()
    await expect(sheet).toContainText('In the chapter')
    await sheet.getByLabel('Earlier take').selectOption({ index: 1 })
    await expect(sheet.getByRole('button', { name: 'Show current take' })).toBeVisible()
    await sheet.getByRole('radio', { name: 'Take A' }).check()
    await sheet.getByLabel('Reason').selectOption('pacing')
    await save.click()
    await expect(sheet).toContainText('Comparison saved with this book.')
    const pick = await players.first().getAttribute('src')
    await expect(save).toBeDisabled()
    await sheet.getByRole('button', { name: 'Close' }).click()
    await open.click()
    await sheet.getByLabel('Earlier take').selectOption({ index: 1 })
    const which = (await players.first().getAttribute('src')) === pick ? 'A' : 'B'
    await expect(sheet.getByRole('radio', { name: 'Take ' + which })).toBeChecked()
    await expect(sheet.getByLabel('Reason')).toHaveValue('pacing')
    await sheet.getByLabel('Tie').check()
    await save.click()
    await expect(save).toBeDisabled()
    await sheet.getByRole('button', { name: 'Withdraw comparison' }).click()
    await expect(sheet).toHaveCount(0)
    await open.click()
    await expect(sheet.locator('details')).toHaveCount(0)
    await sheet.getByLabel('Earlier take').selectOption({ index: 1 })
    await expect(sheet.getByRole('radio', { checked: true })).toHaveCount(0)
    expect((await (await request.get(url)).json()).lines[0].res.path).toBe('comparison-2.wav')

    // The book must keep a withdrawal path even when no line can open Compare takes.
    await sheet.getByLabel('Tie').check()
    await save.click()
    await expect(sheet).toContainText('Comparison saved with this book.')
    await sheet.getByRole('button', { name: 'Close' }).click()
    expect((await request.post(url + '/reset')).ok()).toBe(true)
    await page.reload()
    await page.locator('[data-bid="' + id + '"]').click()
    await page.locator('#bh-book').click()
    await expect(open).toHaveCount(0)
    await page.getByRole('button', { name: 'Saved comparisons' }).click()
    const history = page.getByRole('dialog', { name: 'Saved comparisons' })
    await expect(history).toContainText('Chapter at review 1 · Line 1')
    await expect(history.locator('audio')).toHaveCount(0)
    await expect(history.getByRole('button', { name: 'Save comparison' })).toHaveCount(0)
    await history.getByRole('button', { name: 'Withdraw' }).click()
    await expect(history).toContainText('No saved comparisons.')
    expect((await (await request.get(base + '/comparisons')).json()).history).toEqual([])
    expect((await (await request.get(url)).json()).lines).toEqual([])
    expect(errors).toEqual([])
  } finally {
    await request.delete(base)
  }
})
