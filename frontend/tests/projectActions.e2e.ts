import { expect, test, type Page } from '@playwright/test'
import { readFile } from 'node:fs/promises'

// One second of synthetic PCM. The test never reads a user's recordings.
function tone() {
  const rate = 16000
  const wav = Buffer.alloc(44 + 2 * rate)
  wav.write('RIFF')
  wav.writeUInt32LE(wav.length - 8, 4)
  wav.write('WAVEfmt ', 8)
  wav.writeUInt32LE(16, 16)
  wav.writeUInt16LE(1, 20)
  wav.writeUInt16LE(1, 22)
  wav.writeUInt32LE(rate, 24)
  wav.writeUInt32LE(2 * rate, 28)
  wav.writeUInt16LE(2, 32)
  wav.writeUInt16LE(16, 34)
  wav.write('data', 36)
  wav.writeUInt32LE(2 * rate, 40)
  for (let i = 0; i < rate; i++)
    wav.writeInt16LE(Math.round(5000 * Math.sin((i * Math.PI) / 20)), 44 + 2 * i)
  return { name: 'cue.wav', mimeType: 'audio/wav', buffer: wav }
}

async function select(page: Page, label: string) {
  await page.keyboard.press('Control+k')
  const dialog = page.locator('dialog.palette')
  await dialog.getByRole('combobox').fill(label)
  await dialog.locator('#commands [role=option]').getByText(label, { exact: true }).click()
  return dialog
}

test('a timed local file grant adds the clip only after file selection, then archives chosen takes', async ({
  page,
  request,
}) => {
  const created = await request.post('/api/projects', { data: { name: 'Timed grant' } })
  await expect(created).toBeOK()
  const { id } = await created.json()
  const base = '/api/projects/' + id
  try {
    await page.goto('/')
    await page.locator('#projlist [data-pid="' + id + '"]').click()
    await expect(page.locator('#pjtl')).toBeVisible()
    const panel = page.locator('#assistant-panel')
    const dialog = await select(page, 'Import media')
    await dialog.getByLabel('Start (s)').fill('1.125')
    await dialog.getByRole('button', { name: 'Preview in Studio' }).click()
    await expect(panel).toContainText('1.125 s')
    const picker = page.waitForEvent('filechooser')
    await panel.getByRole('button', { name: /Choose one file/ }).click()
    const grant = await picker
    expect(grant.isMultiple()).toBe(false)
    expect((await (await request.get(base)).json()).clips).toEqual({})
    const imported = page.waitForResponse((r) => r.url().endsWith(base + '/import'))
    await grant.setFiles(tone())
    const response = await imported
    expect(response.ok()).toBe(true)
    const { clip } = await response.json()
    expect(clip.start_s).toBe(1.125)
    await expect(page.locator('#pjtl [data-cid="' + clip.id + '"]').first()).toBeVisible()
    const before = (await (await request.get(base)).json()).clips
    const save = await select(page, 'Save project archive')
    await save.getByLabel('Takes *').selectOption('chosen')
    await save.getByRole('button', { name: 'Preview in Studio' }).click()
    const archive = page.waitForEvent('download')
    await panel.getByRole('button', { name: 'Save chosen takes' }).click()
    const file = await archive
    const bytes = await readFile(await file.path())
    expect(bytes.toString('ascii', 0, 2)).toBe('PK')
    expect(file.suggestedFilename()).toMatch(/\.vsproj$/)
    expect((await (await request.get(base)).json()).clips).toEqual(before)
  } finally {
    await request.delete(base)
  }
})

test('split and rejoin audio on one track, and undo either edit', async ({ page, request }) => {
  const created = await request.post('/api/projects', { data: { name: 'Timeline audio edits' } })
  await expect(created).toBeOK()
  const { id } = await created.json()
  const base = '/api/projects/' + id
  try {
    await expect(await request.post(base + '/import', { multipart: { file: tone() } })).toBeOK()
    await page.goto('/')
    await page.locator('#projlist [data-pid="' + id + '"]').click()
    const clips = page.locator('#pjtl .pj-clip[data-cid]')
    const split = async () => {
      await clips.first().click({ button: 'right' })
      await page.getByRole('menuitem', { name: 'Split clip here' }).click()
      await expect(clips).toHaveCount(2)
    }
    await split()
    await page.getByRole('button', { name: 'Undo split' }).click()
    await expect(clips).toHaveCount(1)
    await clips.first().click()
    await expect(page.locator('#pjtime')).toHaveText(/^0:00\.5 /)
    await page.getByRole('button', { name: 'Split at playhead' }).click()
    await expect(clips).toHaveCount(2)
    await clips.first().click()
    await clips.last().click({ modifiers: ['Meta'] })
    await page.getByRole('button', { name: 'Merge selected clips' }).click()
    await expect(clips).toHaveCount(1)
    await page.getByRole('button', { name: 'Undo merge' }).click()
    await expect(clips).toHaveCount(2)
    const project = await (await request.get(base)).json()
    expect(project.tracks).toHaveLength(1)
    expect(project.clips.c1.takes).toEqual(project.clips.c2.takes)
  } finally {
    await request.delete(base)
  }
})

test('takes can be removed and restored without losing the active audio or the final take', async ({
  page,
  request,
}) => {
  const projects: { name: string; id: string }[] = await (await request.get('/api/projects')).json()
  const { id } = projects.find((p) => p.name === 'Take removal')!
  const clip = async () => (await (await request.get('/api/projects/' + id)).json()).clips.c1
  const original = await clip()
  await page.goto('/')
  await page.locator('#projlist [data-pid="' + id + '"]').click()
  await page.locator('#pjtl .pj-clip[data-cid="c1"]').click()
  const list = page.locator('#insp .pj-takes')
  const undo = page.getByRole('button', { name: 'Undo removal' })
  const removeOther = list.getByRole('button', { name: 'Remove Take 1 from this clip' })
  const removeActive = list.getByRole('button', { name: 'Remove Take 2 and switch to another take' })
  await expect(removeActive).toBeVisible()
  await expect(list.locator('.pj-take.on')).toContainText('Take 2')
  await expect(list).toContainText('4.0 s')
  await expect(list.locator('.pj-take.on')).toContainText('Vevo2')
  await expect(list).toContainText('Mel-Band RoFormer')
  await page.emulateMedia({ colorScheme: 'dark' })
  await removeOther.click()
  await expect(list.locator('.pj-take')).toHaveCount(1)
  await expect(list.getByRole('button', { name: /Remove Take/ })).toHaveCount(0)
  expect(await clip()).toMatchObject({ takes: [original.takes[1]], chosen: 0 })
  await expect(undo).toBeFocused()
  await undo.press('Enter')
  await expect(removeActive).toBeVisible()
  expect(await clip()).toEqual(original)
  await removeActive.click()
  await expect(undo).toBeVisible()
  await expect(list.locator('.pj-take.on')).toContainText('Take 1')
  expect(await clip()).toMatchObject({ takes: [original.takes[0]], chosen: 0 })
  await undo.click()
  await expect(removeActive).toBeVisible()
  expect(await clip()).toEqual(original)
})

test('a stacked clip can change tracks, keep its timing, unstack and undo', async ({ page, request }) => {
  const { id } = await (await request.post('/api/projects', { data: { name: 'Clip placement' } })).json()
  const base = '/api/projects/' + id
  const snapshot = async () => (await request.get(base)).json()
  try {
    for (const [name, start, track] of [
      ['Song', '0', ''],
      ['Overlay', '0.123', 't1'],
      ['Another', '0', ''],
    ]) {
      await expect(
        await request.post(base + '/import', {
          multipart: {
            file: { ...tone(), name: name + '.wav' },
            start_s: start,
            ...(track ? { track } : {}),
          },
        }),
      ).toBeOK()
    }
    const initial = await snapshot()
    await page.goto('/')
    await page.locator('#projlist [data-pid="' + id + '"]').click()
    const tl = page.locator('#pjtl')
    const rows = tl.locator('.pj-row[data-tid]')
    const clip = tl.locator('.pj-clip[data-cid=c2]')
    const header = clip.locator('.pj-handle')
    const bar = page.locator('#pjclipbar')
    const original = rows.first().locator('.pj-clip')
    await expect(original).toHaveCount(2)
    await clip.click({ button: 'right' })
    await page.locator('#pjctx [data-do=move-new]').click()
    await expect(rows).toHaveCount(3)
    await expect(rows.nth(1).locator('.pj-tname')).toHaveValue('Overlay')
    await bar.getByRole('button', { name: 'Mute clip', exact: true }).click()
    await expect(clip).toHaveClass(/clip-muted/)
    await page.keyboard.press('Control+z')
    await expect(clip).not.toHaveClass(/clip-muted/)
    await page.keyboard.press('Meta+z')
    await expect(original).toHaveCount(2)
    await rows.first().locator('.pj-unstack').click()
    await expect(rows).toHaveCount(3)
    await bar.getByRole('button', { name: 'Undo unstack' }).click()
    await expect(original).toHaveCount(2)
    await header.dragTo(rows.last().locator('.pj-lane'))
    await expect(rows.last().locator('.pj-clip')).toHaveCount(2)
    expect((await snapshot()).clips.c2).toEqual({ ...initial.clips.c2, track: 't2' })
    await bar.locator('select').selectOption('t1')
    await expect(original).toHaveCount(2)
    await header.dragTo(tl.locator('.pj-drop-label'))
    await expect(rows).toHaveCount(3)
    await bar.getByRole('button', { name: 'Undo move' }).click()
    await expect(original).toHaveCount(2)
    expect((await snapshot()).clips).toEqual(initial.clips)
  } finally {
    await request.delete(base)
  }
})

test('gain line previews a level, cancels with Escape and resets with double click', async ({
  page,
  request,
}) => {
  const { id } = await (await request.post('/api/projects', { data: { name: 'Waveform level' } })).json()
  const base = '/api/projects/' + id
  try {
    await expect(await request.post(base + '/import', { multipart: { file: tone() } })).toBeOK()
    await page.goto('/')
    await page.locator('#projlist [data-pid="' + id + '"]').click()
    const clip = page.locator('#pjtl .pj-clip').first()
    const line = clip.locator('.pj-gain')
    const saved = async () => (await (await request.get(base)).json()).clips.c1.gain_db
    await line.focus()
    await line.press('ArrowDown')
    await expect(line).toHaveAttribute('aria-valuenow', '-0.5')
    await line.dblclick()
    await expect.poll(saved).toBe(0)
    await expect(line).toHaveAttribute('aria-valuenow', '0')
    const b = (await line.boundingBox())!
    const x = b.x + b.width / 2,
      y = b.y + b.height / 2
    await page.mouse.move(x, y)
    await page.mouse.down()
    await page.mouse.move(x, y - 12, { steps: 4 })
    await expect(line).toHaveAttribute('aria-valuenow', '3')
    await page.keyboard.press('Escape')
    await page.mouse.up()
    await expect(line).toHaveAttribute('aria-valuenow', '0')
    expect(await saved()).toBe(0)
  } finally {
    await request.delete(base)
  }
})
