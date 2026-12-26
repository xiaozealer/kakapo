import { readFileSync } from 'node:fs'
import { expect, test } from '@playwright/test'

test('preview the opening, then produce an editable mix without remaking the speech', async ({ page, request }) => {
  const upload = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'Distant lights.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# One flight\n\nThe horizon grew brighter.\n\n# Landing\n\nAt last.\n'),
      },
    },
  })
  expect(upload.ok()).toBe(true)
  const { id } = await upload.json()
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  const status = async () => (await request.get('/api/books/job')).json()
  const current = async () => (await request.get(url)).json()
  try {
    const catalog = async () => (await request.get('/api/books/workflows')).json()
    expect(await catalog()).toEqual([])
    const uploadPlugin = await request.post('/api/plugins/add', {
      multipart: {
        paths: 'plugin.toml',
        files: { name: 'plugin.toml', mimeType: 'text/plain', buffer: readFileSync('../tests/fixtures/book-workflow/plugin.toml') },
      },
    })
    const proposal = await uploadPlugin.json()
    expect(proposal.ok, JSON.stringify(proposal)).toBe(true)
    expect(await catalog()).toEqual([])
    const installed = await request.post('/api/plugins/add/' + proposal.token + '/confirm', { data: {} })
    expect(installed.ok(), await installed.text()).toBe(true)
    expect(await catalog()).toMatchObject([{ id: 'example.production' }])
    const lines = [{ text: 'The horizon grew brighter.', voice: 'NARRATOR', label: 'NARRATOR' }]
    expect((await request.put(url + '/lines', { data: { lines } })).ok()).toBe(true)
    for (const workflow of [
      { id: '../outside', layers: ['music'] },
      { id: 'example.production', layers: ['effects'], preview: true },
      { id: 'example.production', layers: ['effects', 'effects'] },
    ]) {
      const invalid = await request.post('/api/books/run', { data: { book: id, chapters: [1, 2], workflow } })
      expect(invalid.status()).toBe(400)
    }
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    await page.getByRole('button', { name: 'Example production…' }).click()
    const sheet = page.locator('#pksheet')
    await expect(sheet.locator('#pk-list input:checked')).toHaveCount(1)
    await sheet.locator('#pk-brief').fill('Intimate and quiet')
    await sheet.getByLabel('Music').uncheck()
    await sheet.getByLabel('Sound effects').uncheck()
    await sheet.getByLabel('Ambience').uncheck()
    await expect(sheet.locator('#pk-go')).toBeDisabled()
    await sheet.getByLabel('Ambience').check()
    await sheet.locator('#pk-all').click()
    await sheet.locator('#pk-preview').click()
    await expect.poll(async () => (await status()).state, { timeout: 15000 }).toMatch(/done|failed/)
    const preview = await status()
    expect(preview.state, JSON.stringify(preview)).toBe('done')
    await expect(sheet.locator('#pk-listen audio')).toHaveCount(3)
    const audio = await request.get(preview.reports[0].audio[1].url)
    expect((await audio.body()).subarray(0, 4).toString()).toBe('RIFF')
    const before = await current()
    expect(before.export_url).toBeFalsy()
    await expect(sheet.locator('#pk-brief')).toHaveValue('Intimate and quiet')
    await expect(sheet.locator('#pk-list input:checked')).toHaveCount(2)
    await sheet.locator('#pk-list input').last().uncheck()
    await expect.poll(() => sheet.locator('#pk-listen audio').nth(1).evaluate((el: HTMLAudioElement) => el.duration)).toBeGreaterThan(0)
    await sheet.locator('#pk-go').click()
    await expect.poll(async () => (await status()).job).not.toBe(preview.job)
    await expect.poll(async () => (await status()).state, { timeout: 15000 }).toMatch(/done|failed/)
    const produced = await status()
    expect(produced.state, JSON.stringify(produced)).toBe('done')
    expect(produced.reports[0].added).toBeGreaterThan(0)
    const after = await current()
    expect(after.lines[0].res.path).toEqual(before.lines[0].res.path)
    expect(after.export_url).toBeTruthy()
    expect((await request.get(after.export_url)).ok()).toBe(true)
  } finally {
    await request.delete(base)
    const removed = await request.delete('/api/plugins/example.production')
    expect(removed.ok(), await removed.text()).toBe(true)
    expect(await (await request.get('/api/books/workflows')).json()).toEqual([])
  }
})
