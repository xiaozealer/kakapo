import { expect, test, type Page } from '@playwright/test'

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

const id = 'fishaudio.drama3'
const drama = 'Fish Audio Drama 3'

// A computer whose Drama 3 runs from the user's own server. Nothing reaches a real port or the engine.
async function studio(page: Page, { connected = false, zh = false } = {}) {
  if (zh) await page.addInitScript(() => localStorage.setItem('studio.lang', 'zh'))
  const state = {
    connected,
    up: true,
    refuse: '',
    speech: '',
    ports: [] as unknown[],
    switches: [] as unknown[],
  }
  const catalog = await (await page.request.get('/api/plugins')).json()
  const info = await (await page.request.get('/api/info')).json()
  const models = await (await page.request.get('/api/models')).json()
  const model = catalog.plugins.find((p: { id: string }) => p.id === id)
  await page.route('**/api/plugins', (route) => {
    Object.assign(model, {
      name: drama,
      variant: { name: 'sglang-omni', backend: 'cuda', memory_gb: 0.1, download_mb: 0 },
      speech: 'drama3',
      runs_with: null,
      default: false,
      state: {
        runs_here: true,
        ready: state.connected,
        installed: state.connected,
        environment: { ready: true },
        weights: [],
        local_server: { set_up: state.connected, host: state.connected ? '127.0.0.1:8021' : '' },
      },
    })
    return route.fulfill({ json: catalog })
  })
  await page.route('**/api/plugins/' + id + '/local-server', (route) => {
    const { port } = route.request().postDataJSON()
    state.ports.push(port)
    if (port !== null && !state.up)
      return route.fulfill({ status: 400, json: { detail: `Nothing answers on port ${port}.` } })
    state.connected = port !== null
    return route.fulfill({ json: { set_up: state.connected } })
  })
  await page.route('**/api/model', (route) => {
    const body = route.request().postDataJSON()
    state.switches.push(body)
    if (!state.up)
      return route.fulfill({ status: 400, json: { detail: 'Start the local server on port 8021.' } })
    if (state.refuse) return route.fulfill({ status: 409, json: { detail: state.refuse } })
    state.speech = body.speech
    return route.fulfill({ json: models })
  })
  await page.route('**/api/info', (route) =>
    route.fulfill({ json: state.speech ? { ...info, speech: state.speech } : info }),
  )
  await page.goto('/')
  await page
    .locator('#studio-shortcuts')
    .getByText(zh ? '模型' : 'Models')
    .click()
  const sheet = page.locator('#setupsheet')
  return { state, sheet, row: sheet.locator('[data-plugin="' + id + '"]') }
}

test('connecting leads to the model in My models and switches the narrator only when asked', async ({
  page,
}) => {
  const { state, sheet, row } = await studio(page)
  await sheet.getByRole('button', { name: 'Add model', exact: true }).click()
  await sheet.getByRole('searchbox').fill('drama')
  await row.getByLabel('Local server port').fill('8021')
  await row.getByLabel('Local server port').press('Enter')

  // My models is showing, without the filter, at the connected row.
  await expect(sheet.getByRole('button', { name: 'Add model', exact: true })).toBeVisible()
  await expect(sheet.getByRole('searchbox')).toHaveValue('')
  await expect(row).toBeFocused()
  await expect(row).toBeInViewport()
  await expect(row.getByRole('status')).toContainText('Connected.')
  await expect(row).toContainText('127.0.0.1:8021')
  const use = row.getByRole('button', { name: 'Use for narration' })
  await expect(use).toHaveClass(/primary/)
  await page.keyboard.press('Enter') // a repeated Enter does not reach the button
  expect(state.switches).toEqual([])

  await use.click()
  await expect(row.getByRole('status')).toContainText('Now narrating with ' + drama)
  await expect(row).toContainText('In use')
  await expect(row).toBeFocused()
  await expect(row.getByRole('button', { name: 'Disconnect' })).toHaveCount(0)
  expect(state.ports).toEqual([8021]) // the switch does not save the connection again
  expect(state.switches).toEqual([{ speech: 'drama3' }])
})

test('a stopped server or a refused switch keeps the narrator and says why', async ({ page }) => {
  const { state, row } = await studio(page, { connected: true })
  const use = row.getByRole('button', { name: 'Use for narration' })
  state.up = false
  await use.click()
  const alert = row.getByRole('alert')
  await expect(alert).toContainText('Your narrator was not changed.')
  await expect(alert).toContainText('Start the local server on port 8021.')
  await expect(use).toBeEnabled()
  await expect(row).not.toContainText('In use')

  state.up = true
  state.refuse = 'A line is being generated.'
  await use.click()
  await expect(alert).toContainText('A line is being generated.')
  await expect(use).toBeEnabled()

  state.refuse = ''
  await use.click()
  await expect(row).toContainText('In use')
  await expect(alert).toHaveCount(0)
  expect(state.switches).toEqual(Array(3).fill({ speech: 'drama3' }))
  expect(state.ports).toEqual([]) // a failed switch leaves the saved connection alone
})

test('a local server can be set up from the local import area and disconnected again', async ({ page }) => {
  const { state, sheet, row } = await studio(page)
  await sheet.getByRole('button', { name: 'Add model', exact: true }).click()
  await sheet.getByRole('button', { name: 'Use local files or server' }).click()
  const server = sheet.locator('[data-server="' + id + '"]')
  await expect(server).toContainText('no second download')
  state.up = false
  await server.getByLabel('Local server port').fill('8021')
  await server.getByRole('button', { name: 'Connect local server' }).click()
  await expect(server.getByRole('alert')).toContainText('Could not connect on port 8021.')
  state.up = true
  await server.getByRole('button', { name: 'Connect local server' }).click()
  await expect(row).toBeFocused()

  // Returning to the import area leads back to the row, not to a second connection.
  await sheet.getByRole('button', { name: 'Add model', exact: true }).click()
  await sheet.getByRole('button', { name: 'Use local files or server' }).click()
  await expect(server).toContainText('127.0.0.1:8021')
  await server.getByRole('button', { name: 'Show in My models' }).click()
  await expect(row).toBeFocused()

  await row.getByRole('button', { name: 'Disconnect' }).click()
  await expect(row).toHaveCount(0)
  const notice = sheet.getByRole('status').filter({ hasText: 'Disconnected ' + drama })
  await expect(notice).toBeFocused()
  await expect(notice).toBeInViewport()
  expect(state.ports).toEqual([8021, 8021, null])
  expect(state.switches).toEqual([])
})

test('the flow reads in Chinese and fits a phone', async ({ page }) => {
  const { sheet, row } = await studio(page, { zh: true })
  await page.setViewportSize({ width: 375, height: 740 })
  const fits = () =>
    expect
      .poll(() => sheet.locator('.library').evaluate((e) => e.scrollWidth - e.clientWidth))
      .toBeLessThanOrEqual(0)
  await sheet.getByRole('button', { name: '添加模型', exact: true }).click()
  await sheet.getByRole('button', { name: '使用本地文件或服务' }).click()
  const server = sheet.locator('[data-server="' + id + '"]')
  await fits()
  await server.getByLabel('本地服务端口').fill('8021')
  await server.getByRole('button', { name: '连接本地服务' }).click()
  await expect(row.getByRole('status')).toContainText('已连接')
  await fits()
  await row.getByRole('button', { name: '用于旁白' }).click()
  await expect(row.getByRole('status')).toContainText('已改用 ' + drama)
  await fits()
})
