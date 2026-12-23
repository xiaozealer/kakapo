import { expect, test, type Page, type APIRequestContext } from '@playwright/test'

async function chapter(
  page: Page,
  request: APIRequestContext,
  run: (url: string, id: string) => Promise<void>,
  beforeOpen?: (url: string) => Promise<void>,
) {
  const upload = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'scene-copy.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Night watch\n\nA bell rang.\n'),
      },
    },
  })
  expect(upload.ok()).toBeTruthy()
  const { id } = await upload.json()
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  const lines = ['A bell rang.', 'Can you hear it?', 'I can.', 'A moment later…'].map((text, i) => {
    const [label, voice] = [
      ['NARRATOR', 'NARRATOR'],
      ['May', '阿明'],
      ['Lee', '阿明'],
      ['NARRATOR', 'NARRATOR'],
    ][i]
    return {
      text,
      label,
      voice,
      req: { text, voice },
      ...(i < 3 ? { res: { path: 'excerpt-' + i + '.wav', dur: 3 + i } } : {}),
    }
  })
  try {
    await expect(await request.put(url + '/lines', { data: { lines } })).toBeOK()
    await beforeOpen?.(url)
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    await expect(page.locator('#ln1 .txt')).toContainText('Can you hear')
    await page.locator('#ln0 .txt').click()
    if (!(await page.locator('#abbody').isVisible())) await page.locator('#abbtn').click()
    await page.locator('#mix-toggle').click()
    await run(url, id)
  } finally {
    await request.delete(base)
  }
}

test('copy only a recorded passage into a separate scene and open its score controls', async ({
  page,
  request,
}) => {
  const errors: string[] = []
  page.on('pageerror', (err) => errors.push(err.message))
  await chapter(page, request, async (url, id) => {
    const book = async () => (await (await request.get(url)).json()).lines
    const before = await book()
    await page.getByRole('button', { name: 'Create scene copy' }).click()
    const d = page.getByRole('dialog', { name: 'Create scene copy' })
    const create = d.getByRole('button', { name: 'Create & open' })
    await expect(d.getByLabel('From line')).toHaveValue('0')
    await expect(d.getByLabel('Through line')).toHaveValue('2')
    await expect(d.getByRole('checkbox')).not.toBeChecked()
    await d.getByLabel('Through line').selectOption('3')
    await expect(create).toBeDisabled()
    await expect(d).toContainText('Every selected line needs a recording')
    await d.getByLabel('From line').selectOption('1')
    await d.getByLabel('Through line').selectOption('2')
    await d.getByRole('checkbox').check()
    await expect(d).toContainText('2 speakers')
    const made = page.waitForResponse(
      (r) => r.url().endsWith(url + '/scene-copy') && r.request().method() === 'POST',
    )
    await create.click()
    const response = await made
    expect(response.ok()).toBeTruthy()
    const project = '/api/projects/' + (await response.json()).project
    try {
      const scoring = page.getByRole('dialog', { name: 'Score scene' })
      await expect(scoring).toBeVisible()
      await expect(scoring.getByLabel('Balance dialogue levels for music')).toBeChecked()
      await expect(scoring.getByLabel('Time effects with local speech recognition')).not.toBeChecked()
      const saved = async () => (await request.get(project)).json()
      const state = await saved()
      expect(state.tracks).toHaveLength(1)
      expect(Object.keys(state.clips)).toHaveLength(2)
      expect(state.clips.c1.pan * state.clips.c2.pan).toBeLessThan(0)
      expect(state.clips.c1.payload.source).toMatchObject({ book: id, chapter: 1, line: 2 })
      expect(state.clips.c2.payload.text).toBe('I can.')
      await scoring.getByLabel('Sound effect').selectOption('bell')
      await scoring.getByRole('button', { name: 'Preview score' }).click()
      await expect(scoring.getByRole('button', { name: /Bell/ })).toBeVisible()
      await page.keyboard.press('Escape')
      expect((await saved()).tracks).toEqual(state.tracks)
      expect(await book()).toEqual(before)
      expect(errors).toEqual([])
    } finally {
      await request.delete(project)
    }
  })
})

test('a slow first layout sets the export levels before the scene revision is read', async ({
  page,
  request,
}) => {
  let ready = false
  let layouts = 0
  const reads: boolean[] = []
  await chapter(
    page,
    request,
    async () => {
      await page.getByRole('button', { name: 'Create scene copy' }).click()
      const d = page.getByRole('dialog', { name: 'Create scene copy' })
      await expect(d.getByRole('button', { name: 'Create & open' })).toBeEnabled()
      expect(layouts).toBeGreaterThan(0)
      expect(reads).toEqual([true])
      await d.getByRole('button', { name: 'Cancel' }).click()
    },
    async (url) => {
      await page.route('**' + url + '/timeline', async (route) => {
        layouts++
        await new Promise((resolve) => setTimeout(resolve, 800))
        const response = await route.fetch()
        ready = response.ok()
        await route.fulfill({ response })
      })
      page.on('request', (r) => {
        if (r.url().endsWith(url + '/scene-copy')) reads.push(ready)
      })
    },
  )
})

test('a changed chapter invalidates an open selection and refreshes in Chinese', async ({
  page,
  request,
}) => {
  await chapter(page, request, async (url) => {
    await page.locator('#langsw button[lang="zh-CN"]').click()
    await page.getByRole('button', { name: '创建场景副本' }).click()
    const d = page.getByRole('dialog', { name: '创建场景副本' })
    const create = d.getByRole('button', { name: '创建并打开' })
    await expect(create).toBeEnabled()
    const library = async () =>
      ((await (await request.get('/api/projects')).json()) as { id: string }[]).map((p) => p.id).sort()
    const before = await library()
    const lines = (await (await request.get(url)).json()).lines
    lines.pop()
    await expect(await request.put(url + '/lines', { data: { lines } })).toBeOK()
    await create.click()
    await expect(d.getByRole('alert')).toContainText('章节已更改')
    expect(await library()).toEqual(before)
    await d.getByRole('button', { name: '刷新' }).click()
    await expect(d.getByLabel('起始句').locator('option')).toHaveCount(3)
    await d.getByRole('button', { name: '取消' }).click()
    expect(await library()).toEqual(before)
  })
})
