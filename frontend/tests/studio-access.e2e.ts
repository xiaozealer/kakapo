import { expect, test } from '@playwright/test'

test('the narrow sidebar keeps keyboard focus visible across recording review and exports', async ({
  page,
}) => {
  await page.setViewportSize({ width: 815, height: 603 })
  await page.emulateMedia({ colorScheme: 'dark' })
  await page.goto('/')
  await page.locator('html').evaluate((el) => el.classList.add('macapp', 'glass'))
  const sidebar = page.locator('#sidebar')
  const project = sidebar.locator('.pj-item').filter({ hasText: 'Radio rehearsal' })
  // Projects can arrive before the editor has restored its initial chapter.
  await expect(sidebar.locator('#cast .vopen').first()).toBeAttached()
  await expect(project).toBeAttached()
  await page.locator('#sidebtn').press('Enter')
  await expect(sidebar.locator(':focus')).toHaveCount(1)
  await expect(sidebar).toHaveCSS('background-color', /^rgb\(/)
  await expect(project).toBeVisible()
  await project.press('Enter')
  await expect(sidebar).toBeHidden()
  await page.locator('#projview [data-workspace=review]').click()
  await expect(page.locator('[data-recording-review] [data-passage]').first()).toBeVisible()
  const launcher = page.locator('#sidebtn4')
  await launcher.press('Enter')
  await expect(launcher).toHaveAttribute('aria-expanded', 'true')
  await expect(project).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(sidebar.locator(':focus')).toHaveCount(1)
  await page.keyboard.press('Escape')
  await expect(sidebar).toBeHidden()
  await expect(launcher).toBeFocused()
  await expect(launcher).toHaveAttribute('aria-expanded', 'false')

  await page.keyboard.press('Control+Meta+s')
  await expect(project).toBeFocused()
  await page.locator('#projview [data-workspace=timeline]').focus()
  await expect(sidebar).toBeHidden()
  await launcher.press('Enter')
  await sidebar.locator('#tab-exports').press('Enter')
  await expect(sidebar).toBeHidden()
  await page.locator('#sidebtn3').press('Enter')
  await expect(sidebar.locator('#tab-exports')).toBeFocused()
  await sidebar.locator('.side-top').click() // clicking a blank area leaves keyboard focus on the document
  await page.keyboard.press('Escape')
  await expect(page.locator('#sidebtn3')).toBeFocused()
})

test('compact script rows announce the character separately from the assigned voice', async ({
  page,
  request,
}) => {
  const base = '/api/books/000000000000/chapters'
  const { added } = await (await request.post(base)).json()
  const url = base + '/' + added
  try {
    const role = 'Captain Eleanor March'
    const lines = [
      { text: 'A light appeared.', voice: 'NARRATOR', label: 'NARRATOR' },
      { text: '请帮我留着门。', voice: '阿明', label: role },
    ].map((line) => ({ ...line, res: { path: 'audition.wav', dur: 3 } }))
    const text = lines.map((line) => line.text).join('\n')
    expect((await request.put(url + '/lines', { data: { lines, text } })).ok()).toBe(true)
    await page.goto('/')
    await page.locator('.ownrow[data-n="' + added + '"]').click()
    const row = page.locator('#ln1')
    await expect(row.locator('.script-speaker')).toBeVisible()
    await page.locator('#ln0').press('ArrowDown')
    await expect(row).toBeFocused()
    await expect(row).toHaveAccessibleDescription(role)
    await page.keyboard.press('Tab')
    const voice = row.locator('[data-act=voice]')
    await expect(voice).toBeFocused()
    await expect(voice).toHaveAccessibleDescription(role)
    await expect(voice).toHaveValue('阿明')
    await page.locator('#langsw button[lang="zh-CN"]').click()
    await expect(page.locator('#ln0')).toHaveAccessibleDescription('旁白')
    await expect(voice).toHaveAccessibleDescription(role)
  } finally {
    await request.delete(url)
  }
})
