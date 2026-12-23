import { expect, test, type APIRequestContext } from '@playwright/test'

async function seed(request: APIRequestContext) {
  const file = {
    name: 'Two stops.md',
    mimeType: 'text/markdown',
    buffer: Buffer.from('# First\n\nOn the platform.\n\n# Second\n\nAfter the rain.'),
  }
  const upload = await request.post('/api/books', { multipart: { file } })
  await expect(upload).toBeOK()
  const { id } = await upload.json()
  const book = '/api/books/' + id
  const chapter = (n: number) => book + '/chapters/' + n
  const view = async (n: number) => (await request.get(chapter(n) + '/memory')).json()
  const lines = [
    { text: 'The station bell rang.', label: 'NARRATOR', voice: 'NARRATOR' },
    { text: 'Is Ed there?', label: 'Nora', voice: '阿明' },
  ]
  for (const n of [1, 2])
    await expect(await request.put(chapter(n) + '/lines', { data: { lines } })).toBeOK()
  const note = async (n: number, value: string) =>
    expect(
      await request.put(chapter(n) + '/memory', {
        data: { speaker: 'Nora', revision: (await view(n)).revision, kind: 'arc', note: value },
      }),
    ).toBeOK()
  await note(1, 'Tired after a long walk.')
  return { id, book, view, note, chapter, lines }
}

test('edit the character before rendering, keep earlier chapters and undo', async ({ page, request }) => {
  const { id, book, view, chapter } = await seed(request)
  try {
    const before = await (await request.get(chapter(2))).json()
    const panel = page.getByRole('dialog', { name: 'Book memory' })
    const category = panel.getByRole('combobox', { name: 'Direction notes' })
    const field = panel.locator('textarea')
    const save = panel.getByRole('button', { name: 'Save', exact: true })
    const open = async () => {
      await page.getByRole('button', { name: 'Book memory' }).click()
      await expect(panel).toBeVisible()
    }
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    await page.locator('#bh-next').click()
    await expect(page.locator('#bh-next')).toBeDisabled()
    await page.locator('#ln1 .txt').click()
    if (!(await page.locator('#line-identity').isVisible())) await page.locator('#inspbtn').click()
    await open()
    await expect(panel).toContainText('Chapter 2')
    await expect(panel.getByRole('combobox', { name: 'Cast' })).toHaveValue('Nora')
    await category.selectOption('arc')
    await expect(panel.locator('[data-inherited]')).toContainText('Tired after a long walk.')
    await panel.getByRole('button', { name: 'Copy into this chapter' }).click()
    await expect(field).toHaveValue('Tired after a long walk.')
    await expect(category).toBeDisabled()
    await field.fill('A little more hopeful.')
    await save.click()
    await expect(panel).not.toBeVisible()
    expect((await view(2)).context).toContain('A little more hopeful.')
    expect((await view(1)).context).toContain('Tired after a long walk.')
    await open()
    await panel.getByRole('button', { name: /Undo.*Nora/ }).click()
    await expect(panel).not.toBeVisible()
    expect((await view(2)).context).toBe((await view(1)).context)
    await open()
    await category.selectOption('arc')
    await panel.getByRole('button', { name: 'Stop from here' }).click()
    await expect(panel).not.toBeVisible()
    expect((await view(2)).context).toBe('')
    await open()
    await category.selectOption('arc')
    await panel.getByRole('button', { name: 'Resume' }).click()
    await expect(panel).not.toBeVisible()
    expect((await view(2)).context).toBe((await view(1)).context)
    expect((await (await request.get(chapter(2))).json()).lines).toEqual(before.lines)
    await open()
    await category.selectOption('pronunciation')
    await panel.getByLabel('Term (optional)').fill('Ed')
    await field.fill('One short syllable.')
    await save.click()
    await expect(panel).not.toBeVisible()
    await open()
    await panel.getByText('Director context for this chapter').click()
    await expect(panel).toContainText('pronunciation [Ed] · One short syllable.')
    await panel.getByText('Character history', { exact: false }).click()
    await panel.getByRole('button', { name: /One short syllable/ }).click()
    await expect(category).toHaveValue('pronunciation')
    await expect(field).toHaveValue('One short syllable.')
    await panel.getByText('Saved comparisons through this chapter').click()
    await expect(panel).toContainText('Likes and dislikes are logged separately')
    await expect(panel).toContainText('Preferred a take · 0')
    await expect(panel).toContainText('Neither affects direction or grants permission to train')
    await page.keyboard.press('Escape')
    await expect(panel).not.toBeVisible()
  } finally {
    await request.delete(book)
  }
})

test('a voice change is flagged without recasting an actor', async ({ page, request }) => {
  const { id, book, view, chapter, lines } = await seed(request)
  try {
    const changed = [lines[0], { ...lines[1], voice: 'NARRATOR' }]
    await expect(await request.put(chapter(2) + '/lines', { data: { lines: changed } })).toBeOK()
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    await page.locator('#bh-next').click()
    await expect(page.locator('#bh-next')).toBeDisabled()
    await page.locator('#ln1 .txt').click()
    if (!(await page.locator('#line-identity').isVisible())) await page.locator('#inspbtn').click()
    await page.getByRole('button', { name: 'Book memory' }).click()
    const panel = page.getByRole('dialog', { name: 'Book memory' })
    await expect(panel.getByRole('status')).toContainText('The last note used 阿明 · Chapter 1')
    await panel.getByText('Character history', { exact: false }).click()
    await panel.getByRole('button', { name: /Tired after a long walk/ }).click()
    await expect(panel.locator('textarea')).toHaveValue('Tired after a long walk.')
    await page.keyboard.press('Escape')
    await expect(panel).not.toBeVisible()
    expect((await view(2)).cast.Nora).toEqual(['NARRATOR'])
    expect((await view(2)).notes).toHaveLength(1)
  } finally {
    await request.delete(book)
  }
})

test('a stale edit keeps its draft and never replaces another reader’s correction', async ({
  page,
  request,
}) => {
  const { id, book, view, note } = await seed(request)
  try {
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    await page.locator('#ln1 .txt').click()
    if (!(await page.locator('#line-identity').isVisible())) await page.locator('#inspbtn').click()
    await page.locator('#langsw button[lang="zh-CN"]').click()
    await page.getByRole('button', { name: '本书记忆' }).click()
    const panel = page.getByRole('dialog', { name: '本书记忆' })
    await panel.getByRole('combobox', { name: '表演笔记' }).selectOption('arc')
    const text = '林乔压低声音，显得有点着急。'
    await panel.locator('textarea').fill(text)
    await note(1, '她沉默下来。')
    await panel.getByRole('button', { name: '保存', exact: true }).click()
    await expect(panel.getByRole('alert')).toContainText('重新打开表演笔记')
    await expect(panel.locator('textarea')).toHaveValue(text)
    expect((await view(1)).context).toContain('她沉默下来。')
    await page.keyboard.press('Escape')
    await expect(panel).not.toBeVisible()
  } finally {
    await request.delete(book)
  }
})
