import { expect, test } from '@playwright/test'

test('audition an actual bank clip and test output without changing the default or a chapter', async ({
  page,
  request,
}) => {
  const base = '/api/books/000000000000/chapters'
  const { added: n } = await (await request.post(base)).json()
  const url = base + '/' + n
  const text = '这封信是你写的吗？'
  const voice = '阿明'
  const data = { text, lines: [{ voice, label: voice, text }] }
  const read = async () => (await request.get(url)).json()
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  const actions: string[] = []
  page.on('request', (r) => {
    if (r.method() === 'POST') actions.push(new URL(r.url()).pathname)
  })
  // Let the real line suggestions arrive between pressing and releasing the
  // button. The inspector must keep the target under the pointer.
  let release!: () => void
  const gate = new Promise<void>((resolve) => (release = resolve))
  await page.route(
    (url) =>
      url.pathname === '/api/assistant/suggestions' &&
      url.searchParams.get('chapter') === String(n) &&
      url.searchParams.has('line'),
    async (route) => {
      await gate
      await route.continue()
    },
  )
  try {
    expect((await request.put(url + '/lines', { data })).ok()).toBe(true)
    const before = await read()
    await page.addInitScript((n) => localStorage.setItem('studio.ownch', String(n)), n)
    await page.goto('/')
    await page.locator('.ownrow[data-n="' + n + '"]').click()
    await page.locator('#cast .vopen').filter({ hasText: voice }).click()
    const refs = page.locator('#refsheet')
    await refs.getByRole('button', { name: 'Audition voice' }).click()
    const panel = page.getByRole('dialog', { name: 'Voice audition' })
    await expect(panel).toContainText('Permission to use this recording is unstated.')
    const sentence = panel.getByRole('textbox', { name: 'Test sentence' })
    const generate = panel.getByRole('button', { name: 'Generate and review' })
    await sentence.fill('   ')
    await expect(generate).toBeDisabled()
    await panel.getByRole('button', { name: '中文' }).click()
    await expect(sentence).toHaveValue(/留着灯/)
    await generate.click()
    await expect(panel).toContainText('Unavailable checks')
    await expect(panel.getByText('Play both clips. Does it sound like the same person?')).toBeVisible()
    await expect(panel.locator('.scrubber path')).toHaveCount(2)
    await expect(panel.locator('audio').first()).toHaveAttribute('src', /audition.wav/)
    await panel.getByRole('button', { name: 'Play · Reference' }).click()
    await expect(panel.locator('audio').first()).toHaveJSProperty('paused', false)
    await panel.getByRole('button', { name: 'Play · Test voice' }).click()
    await expect(panel.locator('audio').first()).toHaveJSProperty('paused', true)
    await panel.getByRole('button', { name: 'English' }).click()
    await expect(panel.locator('audio')).toHaveCount(1)
    await expect(generate).toBeEnabled()
    await panel.getByRole('button', { name: 'Close' }).click()
    await expect(panel).toHaveCount(0)
    await expect(refs).toBeVisible()
    await refs.getByRole('button', { name: 'Done' }).click()
    expect((await read()).lines).toEqual(before.lines)
    expect(actions.filter((action) => action.includes('/voice'))).toEqual(['/api/voices/audition'])

    await page.locator('#ln0 [data-act="gen"]').click()
    const audition = page.locator('#audition-voice')
    await expect(audition).toBeVisible()
    await expect.poll(async () => (await read()).lines[0].res?.path).toBeTruthy()
    const generated = await read()
    await audition.hover()
    await page.mouse.down()
    release()
    const chips = page.locator('#assistant-context .assistant-suggestions button')
    await expect(chips.first()).toBeVisible()
    await page.mouse.up()
    await expect(panel).toBeVisible()
    await panel.getByRole('button', { name: 'Current line' }).click()
    await expect(sentence).toHaveValue(text)
    await generate.click()
    await expect(panel.getByRole('button', { name: 'Play · Test voice' })).toBeVisible()
    await panel.getByRole('button', { name: 'Done' }).click()
    await expect(panel).toHaveCount(0)
    expect((await read()).lines).toEqual(generated.lines)
    expect(errors).toEqual([])
  } finally {
    release()
    await request.delete(url)
  }
})
