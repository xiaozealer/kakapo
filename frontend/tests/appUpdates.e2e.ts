import { test, expect } from '@playwright/test'

test('native update controls and safe restart', async ({ page }) => {
  await page.addInitScript(() => {
    const status = { version: '1.2.3', automatic: true, preview: false }
    const updates = {
      async postMessage(request: { action: string; automatic?: boolean; preview?: boolean }) {
        if (request.action === 'preferences') Object.assign(status, request)
        if (request.action === 'check') document.body.dataset.checked = 'yes'
        return { ...status }
      },
    }
    Object.defineProperty(window, 'webkit', { value: { messageHandlers: { updates } } })
  })
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  await page.locator('#settings-nav [data-section=general]').click()
  await expect(page.locator('#app-version')).toHaveText('Kakapo 1.2.3')
  await page.getByLabel('Include preview releases').check()
  await page.getByLabel('Check for app updates daily').uncheck()
  await page.getByRole('button', { name: 'Check for updates…' }).click()
  await expect(page.locator('body')).toHaveAttribute('data-checked', 'yes')

  const ready = (save = false) => page.evaluate((apply) => window.kakapoCanRestartForUpdate?.(apply), save)
  await expect.poll(() => ready()).toBe(true)
  expect(await ready(true)).toBe(true)
  await page.evaluate(() => document.body.appendChild(document.createElement('dialog')).showModal())
  expect(await ready(true)).toBe(false)
  await page.evaluate(() => document.querySelector<HTMLDialogElement>('body > dialog:last-child')!.remove())
  await page.keyboard.press('Escape')
  const message = page.locator('#assistant-panel textarea').last()
  if (!(await message.isVisible())) {
    await page.evaluate(() => window.dispatchEvent(new Event('studio:assistant')))
  }
  await message.fill('Unsent edit instructions')
  expect(await ready(true)).toBe(false)
  await expect(message).toHaveValue('Unsent edit instructions')
  await message.fill('')
  await expect.poll(() => ready(true)).toBe(true)
  await page.route('**/api/desktop/update-ready', (route) => route.fulfill({ json: { ready: false } }))
  expect(await ready(true)).toBe(false)
  await page.route('**/api/desktop/update-ready', (route) => route.abort())
  expect(await ready(true)).toBe(false)
})
