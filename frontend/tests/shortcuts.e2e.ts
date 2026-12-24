import { expect, test, type Page } from '@playwright/test'

// The page as this kind of computer shows it. What Generate All and Stop would do is only counted.
async function studio(page: Page, platform: string, lang = 'en') {
  await page.addInitScript(
    ([platform, lang]) => {
      Object.defineProperty(navigator, 'platform', { get: () => platform })
      localStorage.setItem('studio.lang', lang)
    },
    [platform, lang],
  )
  await page.setViewportSize({ width: 1320, height: 850 })
  await page.goto('/')
  await expect(page.locator('#sidebar .launch')).toBeVisible()
  await page.evaluate(() => {
    const w = window as unknown as Record<string, unknown>
    w.pressed = []
    for (const name of ['genAll', 'stopAll', 'split']) w[name] = () => (w.pressed as string[]).push(name)
  })
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
}
const pressed = (page: Page) => page.evaluate(() => (window as unknown as { pressed: string[] }).pressed)
const panes = (page: Page) =>
  page.evaluate(() => ({
    side: !document.body.classList.contains('noside'),
    inspector: document.body.classList.contains('insp'),
  }))

for (const platform of ['Win32', 'Linux x86_64'])
  test(`${platform} has the shortcuts on Ctrl and shows them`, async ({ page }) => {
    await studio(page, platform)
    await expect(page.locator('#sidebar .launch kbd')).toHaveText('Ctrl+K')
    // On one line, whatever the font.
    expect((await page.locator('#sidebar .launch').boundingBox())!.height).toBeLessThan(40)
    await expect(page.locator('#genall')).toHaveAttribute('title', /\(Ctrl\+Enter\)$/)
    await expect(page.locator('#genall')).toHaveAttribute('aria-keyshortcuts', 'Control+Enter')
    await expect(page.locator('#sidebtn')).toHaveAttribute('title', 'Show or hide the sidebar (Ctrl+B)')
    await expect(page.locator('#sidebtn')).toHaveAttribute('aria-keyshortcuts', 'Control+B')
    await expect(page.locator('#inspbtn')).toHaveAttribute('title', 'Show or hide the inspector (Ctrl+I)')

    const before = await panes(page)
    await page.keyboard.press('Control+b')
    expect(await panes(page)).toEqual({ ...before, side: !before.side })
    await page.keyboard.press('Control+b')
    await page.keyboard.press('Control+i')
    expect(await panes(page)).toEqual({ ...before, inspector: !before.inspector })
    await page.keyboard.press('Control+i')
    await page.keyboard.press('Control+Enter')
    await page.keyboard.press('Control+.')
    expect(await pressed(page)).toEqual(['genAll', 'stopAll'])

    // The browser's own tools, and the letters AltGr types, stay what they are.
    for (const keys of ['Control+Shift+i', 'Control+Alt+i', 'Control+Alt+b', 'Control+Alt+Enter'])
      await page.keyboard.press(keys)
    expect(await panes(page)).toEqual(before)
    expect(await pressed(page)).toHaveLength(2)

    // Held down, a shortcut runs once.
    await page.keyboard.down('Control')
    await page.keyboard.down('Enter')
    await page.keyboard.down('Enter')
    await page.keyboard.up('Enter')
    await page.keyboard.up('Control')
    expect(await pressed(page)).toHaveLength(3)

    await page.keyboard.press('?')
    const help = page.locator('#keys')
    await expect(help).toBeVisible()
    await expect(help).not.toContainText(/[⌘⌃↩]|Return/)
    for (const keys of ['Ctrl Enter', 'Ctrl .', 'Ctrl B', 'Ctrl I', 'Ctrl J'])
      await expect(help.locator('td:first-child').getByText(keys, { exact: true })).toHaveCount(1)
  })

test('no Mac key is left in a label on Windows, in either language', async ({ page }) => {
  await studio(page, 'Win32', 'zh')
  await expect(page.locator('#inspbtn')).toHaveAttribute('title', '显示或隐藏检查器（Ctrl+I）')
  for (const lang of ['zh', 'en']) {
    await page.evaluate((l) => (window as unknown as { setLang(l: string): void }).setLang(l), lang)
    const left = () =>
      page.evaluate(() =>
        [...document.querySelectorAll('body *:not(script):not(style)')]
          .flatMap((el) => [
            el.getAttribute('title'),
            el.getAttribute('aria-label'),
            ...[...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.nodeValue),
          ])
          .filter((text) => /[⌘⌃⌥⇧↩]/.test(text ?? '')),
      )
    await expect.poll(left).toEqual([])
  }
})

test('a Mac keeps its own shortcuts, and Ctrl its editing keys', async ({ page }) => {
  await studio(page, 'MacIntel')
  await expect(page.locator('#sidebar .launch kbd')).toHaveText('K')
  await expect(page.locator('#genall')).toHaveAttribute('title', /\(⌘↩\)$/)
  await expect(page.locator('#sidebtn')).toHaveAttribute('title', 'Show or hide the sidebar (⌃⌘S)')
  const before = await panes(page)
  for (const keys of ['Control+b', 'Control+i', 'Control+Enter', 'Control+.'])
    await page.keyboard.press(keys)
  expect(await panes(page)).toEqual(before)
  expect(await pressed(page)).toEqual([])
  await page.keyboard.press('Control+Meta+s')
  expect((await panes(page)).side).toBe(!before.side)
  await page.keyboard.press('Control+Meta+s')
  await page.keyboard.press('Control+Meta+i')
  expect((await panes(page)).inspector).toBe(!before.inspector)
  await page.keyboard.press('Meta+Enter')
  await page.keyboard.press('Meta+.')
  expect(await pressed(page)).toEqual(['genAll', 'stopAll'])
})

test('Ctrl+Enter in the chapter text splits it and generates nothing', async ({ page }) => {
  await studio(page, 'Win32')
  await page.evaluate(() => {
    const src = document.querySelector<HTMLTextAreaElement>('#src')!
    src.closest('details')?.setAttribute('open', '')
    src.focus()
  })
  await expect(page.locator('#src')).toBeFocused()
  await page.keyboard.press('Control+Enter')
  expect(await pressed(page)).toEqual(['split'])
})
