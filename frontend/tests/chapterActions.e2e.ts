import { expect, test, type Page } from '@playwright/test'

const panel = '#assistant-panel'
const form = 'dialog.palette'
async function choose(page: Page, name: string) {
  await page.keyboard.press('Control+k')
  const palette = page.locator(form)
  await palette.getByRole('combobox').fill(name)
  await palette.getByRole('option').first().click()
  return palette.getByRole('button', { name: 'Preview in Studio' })
}
const action = (page: Page, name: string) => page.locator(panel).getByRole('button', { name, exact: true })

test('re-split a saved bilingual chapter, check the proposed lines and undo before a deletion review', async ({
  page,
  request,
}) => {
  const upload = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'Studio split test.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Canal\n\nNarrator: The lock opened.\n\n阿明：船来了。\n'),
      },
    },
  })
  await expect(upload).toBeOK()
  const { id } = await upload.json()
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  const load = async () => (await (await request.get(url)).json()).lines
  try {
    await expect(
      await request.put(url + '/lines', {
        data: { lines: [{ text: 'Earlier draft.', voice: 'NARRATOR', label: 'NARRATOR' }] },
      }),
    ).toBeOK()
    const before = await load()
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    await expect(page.locator('#ln0 .txt')).toContainText('Earlier draft.')
    await (await choose(page, 'resplit_chapter')).click()
    await action(page, 'Analyze chapter').click()
    await expect(page.locator(panel)).toContainText('船来了。')
    expect(await load()).toEqual(before)
    await action(page, 'Apply split').click()
    await expect(page.locator('#ln1 .txt')).toContainText('船来了。')
    await action(page, 'Undo').click()
    await expect(page.locator('#ln0 .txt')).toContainText('Earlier draft.')
    expect(await load()).toEqual(before)
    await (await choose(page, 'delete_book')).click()
    await action(page, 'Review book deletion…').click()
    await expect(page.locator('#alerttitle')).toContainText('Studio split test')
    await page.locator('#alertno').click()
    expect(await load()).toEqual(before)
  } finally {
    await request.delete(base)
  }
})

test('import a sound at line two with the timeline folded, then open the guarded chapter timeline', async ({
  page,
  request,
}) => {
  const projects: { id: string; name: string }[] = await (await request.get('/api/projects')).json()
  const source = '/api/projects/' + projects.find((p) => p.name === 'Music rehearsal')!.id
  const clip = (await (await request.get(source)).json()).clips.c1
  const buffer = await (await request.get('/api/artifacts/' + clip.takes[clip.chosen] + '/audio')).body()
  const upload = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'Studio FX test.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Canal\n\nA boat.\n'),
      },
    },
  })
  await expect(upload).toBeOK()
  const { id } = await upload.json()
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  const load = async () => (await (await request.get(url)).json()).lines
  try {
    const lines = ['A boat.', '船来了。'].map((text, i) => ({
      text,
      approved: i === 0,
      label: i ? '阿明' : 'NARRATOR',
      voice: i ? '阿明' : 'NARRATOR',
    }))
    await expect(await request.put(url + '/lines', { data: { lines } })).toBeOK()
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    await expect(page.locator('#ln1 .txt')).toContainText('船来了。')
    if (await page.locator('#abbody').isVisible()) await page.locator('#abbtn').click()
    const before = await load()
    expect(before[0].approved).toBe(true)
    const submit = await choose(page, 'import_backing_audio')
    const palette = page.locator(form)
    await palette.getByLabel('Layer *').selectOption('effects')
    await palette.getByLabel('Line', { exact: true }).fill('2')
    await submit.click()
    const chooser = page.waitForEvent('filechooser')
    await action(page, 'Choose local audio…').click()
    const loaded = page.waitForResponse(
      (r) => r.url().endsWith('/import') && r.request().method() === 'POST',
    )
    await (await chooser).setFiles({ name: 'Signal.wav', mimeType: 'audio/wav', buffer })
    const response = await loaded
    await expect(response.ok()).toBe(true)
    await expect(page.locator('#abbody')).toBeVisible()
    const timeline = await (await request.get(url + '/timeline')).json()
    const project = await (await request.get('/api/projects/' + timeline.extras.project)).json()
    const imported = project.clips[(await response.json()).clip.id]
    expect(project.tracks.find((t: { id: string }) => t.id === imported.track).kind).toBe('effects')
    expect(imported.start_s).toBeCloseTo(timeline.lines[1].start_s, 2)
    expect(await load()).toEqual(before)
    // A fresh visit clears the imported clip selection without changing the chapter.
    await page.reload()
    await page.locator('[data-bid="' + id + '"]').click()
    await expect(page.locator('#ln1 .txt')).toContainText('船来了。')
    await page.locator('#chmore').click()
    await expect(page.locator('#ch-timeline')).toBeEnabled()
    await page.keyboard.press('Escape')
    await (await choose(page, 'open_chapter_timeline')).click()
    await action(page, 'Open chapter in Timeline').click()
    await expect(page.locator('#pjtl')).toBeVisible()
    await expect(page.locator('#pjtl')).toContainText('Signal')
    expect(await load()).toEqual(before)
  } finally {
    await request.delete(base)
  }
})
