import { expect, test } from '@playwright/test'

test('a local speech service can be connected and used without starting a model download', async ({
  page,
}) => {
  const id = 'fishaudio.drama3'
  let connected = false
  const calls: unknown[] = []
  const catalog = await (await page.request.get('/api/plugins')).json()
  const model = catalog.plugins.find((p: { id: string }) => p.id === id)
  await page.route('**/api/plugins', (route) => {
    model.variant = { name: 'sglang-omni', backend: 'cuda', memory_gb: 0.1, download_mb: 0 }
    model.speech = 'drama3'
    model.runs_with = null
    model.default = false
    model.state = {
      runs_here: true,
      ready: connected,
      installed: connected,
      environment: { ready: true },
      weights: [],
      local_server: { set_up: connected, host: connected ? '127.0.0.1:8021' : '' },
    }
    return route.fulfill({ json: catalog })
  })
  await page.route('**/api/plugins/' + id + '/local-server', (route) => {
    const request = route.request().postDataJSON()
    calls.push(request)
    if (request.port === 8000)
      return route.fulfill({ status: 400, json: { detail: 'Start the local server first.' } })
    connected = request.port !== null
    return route.fulfill({ json: { set_up: connected } })
  })
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('Models').click()
  const sheet = page.locator('#setupsheet')
  await sheet.getByRole('button', { name: 'Add model', exact: true }).click()
  const row = sheet.locator('[data-plugin="' + id + '"]')
  await expect(row.getByRole('button', { name: 'Download' })).toHaveCount(0)
  const connect = row.getByRole('button', { name: 'Connect local server' })
  await connect.click({ timeout: 6000 })
  await expect(row.getByRole('alert')).toContainText('Start the local server first.')
  await row.getByLabel('Local server port').fill('8021')
  await connect.click()
  await expect.poll(() => calls.length).toEqual(2)
  expect(calls).toEqual([{ port: 8000 }, { port: 8021 }])
  await expect(connect).toHaveCount(0)
})
