import { expect, test, type Page, type Response } from '@playwright/test'
import type { Question } from '../src/features/assistant/protocol'

const root = '/api/assistant/attachments'
const drawer = '#assistant-panel'
const uploads = drawer + ' .attach-picker input[type=file]'
const chips = drawer + ' .reference-chip'
const prompt = drawer + ' .assistant-composer textarea'

async function open(page: Page, project = false) {
  await page.goto('/')
  await expect(page.locator('#cast .vopen').first()).toBeAttached()
  if (project) {
    await page.locator('#projlist .pj-item').filter({ hasText: 'Music rehearsal' }).click()
    await page.locator('#pjtl .pj-clip').nth(2).click()
  }
  await page.keyboard.press('Control+j')
  await expect(page.locator(prompt)).toBeFocused()
}

async function ask(page: Page, message: string) {
  const response = page.waitForResponse(
    (r) => r.url().endsWith('/api/assistant') && r.request().method() === 'POST',
  )
  await page.locator(prompt).fill(message)
  await page.locator(prompt).press('Enter')
  const answer = await response
  expect(answer.ok(), await answer.text()).toBe(true)
  await expect(page.locator(drawer + ' .assistant-pending')).toHaveCount(0)
  return answer.request().postDataJSON() as Question
}

test('multiple local files follow the conversation by ID and are released on removal and New chat', async ({
  page,
  request,
}) => {
  const replies: Response[] = []
  const released: string[] = []
  page.on('response', (r) => {
    if (r.url().endsWith(root) && r.ok()) replies.push(r)
    if (r.url().includes(root + '/') && r.request().method() === 'DELETE' && r.ok())
      released.push(r.url().split('/').pop()!)
  })
  const wav = await request.get('/audio?path=audition.wav')
  await expect(wav).toBeOK()
  await open(page)
  const add = page.getByRole('button', { name: 'Add references' })
  await add.click()
  const chooser = page.waitForEvent('filechooser')
  await page.getByRole('button', { name: /Choose files/ }).click()
  await (
    await chooser
  ).setFiles([
    { name: 'Reference.wav', mimeType: 'audio/wav', buffer: await wav.body() },
    { name: '歌词.txt', mimeType: 'text/plain', buffer: Buffer.from('Example lyric 回声') },
  ])
  await expect(page.locator(chips)).toHaveCount(2)
  await expect(page.locator(chips + ' .spin')).toHaveCount(0)
  // WebKit may finish painting the chips before Playwright has read the
  // response bodies. Preserve upload order even when decoding finishes out of order.
  await expect.poll(() => replies.length).toBe(2)
  const ids = await Promise.all(replies.map(async (reply) => (await reply.json()).id))
  const q = await ask(page, 'Compare the recording to the attached script.')
  expect(q.attachments).toEqual(ids)
  expect(JSON.stringify(q)).not.toContain('Example lyric')
  await page.keyboard.press('Control+j')
  await page.keyboard.press('Control+j')
  expect((await ask(page, 'What about the timing?')).attachments).toEqual(ids)
  await page.getByRole('button', { name: 'Remove reference Reference.wav' }).click()
  await expect.poll(() => released).toEqual([ids[0]])
  const changed = await ask(page, 'What remains?')
  expect(changed.attachments).toEqual([ids[1]])
  expect(changed.previous).toBeUndefined()
  await page.getByRole('button', { name: 'New chat' }).click()
  await expect(page.locator(chips)).toHaveCount(0)
  await expect.poll(() => released).toEqual(ids)
})

test('pin a timeline range and a bank voice while keeping a different edit target', async ({ page }) => {
  await open(page, true)
  const clip = page.locator('#pjtl [data-cid=c3]')
  const { x, y, width } = (await clip.boundingBox())!
  await page.keyboard.down('Shift')
  await page.mouse.move(x + width * 0.25, y + 30)
  await page.mouse.down()
  await page.mouse.move(x + width * 0.5, y + 30, { steps: 4 })
  await page.mouse.up()
  await page.keyboard.up('Shift')
  const add = page.getByRole('button', { name: 'Add references' })
  await add.click()
  const pending = page.waitForResponse((r) => r.url().endsWith(root + '/reference'))
  await page.getByRole('button', { name: /Attach selected range/ }).click()
  const saved = await pending
  expect(saved.ok(), await saved.text()).toBe(true)
  expect(saved.request().postDataJSON()).toMatchObject({ clip: 'c3' })
  expect((await saved.json()).duration_s).toBeCloseTo(2, 1)
  await page.locator('#pjtl .pj-clip').nth(1).click()
  await add.click()
  await page.locator('.reference-popup').getByRole('button', { name: 'Voice bank' }).click()
  await page.getByLabel('Search voices', { exact: true }).last().fill('明')
  await page.locator('.voice-list').getByRole('button', { name: '阿明' }).click()
  await expect(page.locator(chips)).toHaveCount(2)
  await expect(page.locator(chips + ' .spin')).toHaveCount(0)
  await expect(page.locator(drawer + ' .assistant-refs [role=alert]')).toHaveCount(0)
  await expect(page.locator(drawer + ' .assistant-attachment')).toContainText('Target')

  const q = await ask(page, 'What can I do with these references?')
  expect(q.context.clip).toBe('c2')
  expect(q.context.rangeStart).toBeUndefined()
  expect(q.attachments).toHaveLength(2)
  expect(q.attachments![0]).toBe((await saved.json()).id)
})

test('dropping mixed files keeps successful references and blocks a partial request', async ({ page }) => {
  await open(page)
  const dt = await page.evaluateHandle(() => {
    const files = new DataTransfer()
    files.items.add(new File(['Read this'], 'Notes.md', { type: 'text/markdown' }))
    files.items.add(new File(['Invalid audio'], 'Audio.wav', { type: 'audio/wav' }))
    return files
  })
  await page.locator(prompt).dispatchEvent('dragover', { dataTransfer: dt })
  await expect(page.locator('.assistant-drop')).toBeVisible()
  await page.locator(prompt).dispatchEvent('drop', { dataTransfer: dt })
  await expect(page.locator(chips)).toHaveCount(2)
  await expect(page.locator(drawer + ' .assistant-refs [role=alert]')).toBeVisible()
  await page.locator(prompt).fill('Keep my draft')
  await expect(page.getByRole('button', { name: 'Send message' })).toBeDisabled()
  await page.getByRole('button', { name: 'Remove reference Audio.wav' }).click()
  await expect(page.getByRole('button', { name: 'Send message' })).toBeEnabled()
  await expect(page.locator(prompt)).toHaveValue('Keep my draft')
  await expect(page.locator(chips)).toContainText('Notes.md')
})

test('New chat prevents an in-flight upload from reappearing', async ({ page }) => {
  let resume!: () => void
  const wait = new Promise<void>((resolve) => (resume = resolve))
  const id = 'a'.repeat(32)
  await page.route('**' + root, async (r) => {
    await wait
    await r.fulfill({ json: { id, name: 'Notes.txt', kind: 'text' } })
  })
  await open(page)
  const inFlight = page.waitForRequest((r) => r.url().endsWith(root))
  await page
    .locator(uploads)
    .setInputFiles({ name: 'Notes.txt', mimeType: 'text/plain', buffer: Buffer.from('hello') })
  await inFlight
  await expect(page.locator(chips + ' .spin')).toBeVisible()
  await page.getByRole('button', { name: 'New chat' }).click()
  const cleanup = page.waitForRequest((r) => r.url().endsWith(root + '/' + id) && r.method() === 'DELETE')
  resume()
  await cleanup
  await expect(page.locator(chips)).toHaveCount(0)
})

test('Chinese composer pins a recorded line and protects against stale approvals', async ({
  page,
  request,
}) => {
  const chapters = '/api/books/000000000000/chapters'
  const { added } = await (await request.post(chapters)).json()
  const base = chapters + '/' + added
  try {
    const lines = [
      { text: '午夜。', voice: 'NARRATOR' },
      { text: '霓虹灯亮了。', voice: 'NARRATOR', res: { path: 'audition.wav', dur: 3 } },
    ]
    await expect(
      await request.put(base + '/lines', { data: { text: '午夜。霓虹灯亮了。', lines } }),
    ).toBeOK()
    await page.goto('/')
    await expect(page.locator('#cast .vopen').first()).toBeAttached()
    await page.locator('.ownrow[data-n="' + added + '"]').click()
    await page.locator('#langsw [lang=zh-CN]').click()
    await expect(page.locator('#ln1')).toContainText(lines[1].text)
    await page.locator('#ln1').focus()
    await page.keyboard.press('Control+j')
    await page.getByRole('button', { name: '添加参考资料' }).click()
    await page.getByRole('button', { name: /附加当前句/ }).click()
    await expect(page.locator(chips)).toContainText('3.0s')
    await page.route('**/api/assistant', (r) =>
      r.fulfill({
        json: {
          title: '预览',
          turn: 'listening',
          detail: '未更改。',
          scope: '当前句',
          used: 'rules',
          token: 'old',
          confirm: '试听参考片段',
        },
      }),
    )
    const q = await ask(page, '对照选区试听')
    expect(q.attachments).toHaveLength(1)
    const action = page.getByRole('button', { name: '试听参考片段' })
    await expect(action).toBeEnabled()
    await page.getByRole('button', { name: /移除参考资料/ }).click()
    await expect(action).toBeDisabled()
    await expect(page.locator(drawer)).toContainText('参考资料已变化')
  } finally {
    await request.delete(base)
  }
})
