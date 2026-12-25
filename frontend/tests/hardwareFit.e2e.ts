import { expect, test, type Page, type Route } from '@playwright/test'

const labels = {
  fits: { en: 'Should fit', zh: '应该放得下' },
  tight: { en: 'Tight on memory', zh: '内存紧张' },
  too_large: { en: 'Exceeds memory budget', zh: '超出内存预算' },
  unknown: { en: 'Memory unknown', zh: '内存需求未知' },
}
const hardware = (fit: keyof typeof labels, memory_gb: number | null = null) => ({
  fit: fit === 'unknown' ? null : fit,
  fit_label: labels[fit],
  memory_gb,
  room_gb: 7,
  measured: false,
})
const row = (name: string, over: object = {}) => ({
  plugin: 'hub.' + name,
  name,
  repo: 'test/' + name,
  owner: 'test',
  downloads: 12,
  runs: true,
  licence: 'MIT',
  url: 'https://example.com/' + name,
  ...over,
})
const search = (page: Page, rows: object[], over: object = {}) =>
  page.route('**/api/hub/search?*', (route) =>
    route.fulfill({ json: { searchable: true, matches: [], rows, ...over } }),
  )
const repoOf = (route: Route) => new URL(route.request().url()).searchParams.get('repo')!

async function openSearch(page: Page) {
  await page.goto('/')
  await page.evaluate(() => (window as unknown as { eval(code: string): void }).eval('findModel("speech")'))
  await expect(page.locator('#hubsheet')).toBeVisible()
}
const result = (page: Page, name: string) =>
  page.locator('#hublist .setrow').filter({ has: page.getByRole('link', { name, exact: true }) })

test('search follows the runtime’s local import capability even for an unfamiliar family', async ({
  page,
}) => {
  await search(page, [
    row('new-format', { family: 'future', can_inspect_local: true, hardware: hardware('fits', 3) }),
    row('different-runtime', { family: 'vits', can_inspect_local: false, hardware: hardware('fits', 3) }),
  ])
  await openSearch(page)
  const button = { name: 'Use local files…' }
  await expect(result(page, 'different-runtime')).toBeVisible()
  await expect(result(page, 'different-runtime').getByRole('button', button)).toHaveCount(0)
  await result(page, 'new-format').getByRole('button', button).click()
  await expect(page.locator('#setupsheet .import-local')).toContainText('test/new-format')
})

test('audio results say how they fit, asking only where it is not known and may be asked', async ({
  page,
}) => {
  await search(page, [
    row('given', { hardware: hardware('tight', 6.5) }),
    row('asked'),
    row('nothing'),
    row('failing'),
    row('closed', { gated: true }),
    row('other', { runs: false }),
  ])
  const asked: string[] = []
  let running = 0
  let most = 0
  await page.route('**/api/hub/fit?*', async (route) => {
    const repo = repoOf(route)
    expect(new URL(route.request().url()).searchParams.get('task')).toBe('speech')
    asked.push(repo)
    most = Math.max(most, ++running)
    await new Promise((resolve) => setTimeout(resolve, 100))
    running--
    if (repo === 'test/failing') return route.fulfill({ status: 502, json: { detail: 'offline' } })
    return route.fulfill({
      json: repo === 'test/asked' ? hardware('too_large', 12.34) : hardware('unknown'),
    })
  })
  await openSearch(page)
  await expect(result(page, 'given').locator('.fit')).toHaveText('Tight on memory')
  await expect(result(page, 'given')).toContainText(
    'Estimate: needs about 6.5 GB. This computer has about 7 GB for models.',
  )
  await expect(result(page, 'asked').locator('.fit')).toHaveText('Exceeds memory budget')
  await expect(result(page, 'asked')).toContainText('about 12.3 GB')
  for (const name of ['nothing', 'failing', 'closed'])
    await expect(result(page, name).locator('.fit')).toHaveText('Memory unknown')
  await expect(result(page, 'other')).toContainText('No compatible build')
  await expect(result(page, 'other').locator('.fit')).toHaveCount(0)
  expect(asked.sort()).toEqual(['test/asked', 'test/failing', 'test/nothing'])
  expect(most).toBeLessThanOrEqual(2)
  // Drawing the same search again asks nothing again and keeps the answers.
  await page.evaluate(() => (window as unknown as { eval(code: string): void }).eval('hubRender()'))
  await expect(result(page, 'asked').locator('.fit')).toHaveText('Exceeds memory budget')
  await page.waitForTimeout(300)
  expect(asked).toHaveLength(3)
  // Compatible is a separate question: a model too large for this computer stays listed.
  await page.locator('#hubsheet').getByLabel('Compatible only').check()
  await expect(result(page, 'asked')).toBeVisible()
  await expect(result(page, 'other')).toHaveCount(0)
  expect(asked).toHaveLength(3)
})

test('closing the search or starting another one stops the questions', async ({ page }) => {
  await search(
    page,
    ['a', 'b', 'c', 'd'].map((name) => row(name)),
  )
  const asked: string[] = []
  const held: Route[] = []
  await page.route('**/api/hub/fit?*', (route) => {
    asked.push(repoOf(route))
    held.push(route)
  })
  await openSearch(page)
  await expect.poll(() => asked).toEqual(['test/a', 'test/b'])
  await expect(result(page, 'a')).toContainText('Checking memory…')
  await page.unroute('**/api/hub/search?*')
  await search(page, [row('a'), row('z')])
  await page.locator('#hubq').fill('z')
  await page.locator('#hubgo').click()
  await expect.poll(() => asked).toEqual(['test/a', 'test/b', 'test/a', 'test/z'])
  await held[0].fulfill({ json: hardware('too_large', 99) }).catch(() => {}) // from the first search, too late
  await held[2].fulfill({ json: hardware('fits', 2) })
  await expect(result(page, 'a').locator('.fit')).toHaveText('Should fit')
  await expect(page.locator('#hublist')).not.toContainText('99')
  const stopped = page.waitForEvent('requestfailed', (r) => r.url().includes('test%2Fz'))
  await page.locator('#hubdone').click()
  await stopped
  expect(asked).toHaveLength(4)
})

test("the studio's own matches use the estimates sent with the search", async ({ page }) => {
  const id = 'openbmb.voxcpm2'
  await search(page, [], { matches: [id], local_hardware: { [id]: hardware('fits', 5) } })
  await page.goto('/')
  // A prepared search waits for the click. Until it has answered, nothing is said about memory.
  await page.evaluate(() =>
    (window as unknown as { eval(code: string): void }).eval('findModel("speech", null, "voxcpm")'),
  )
  const own = page.locator(`#hubsheet [data-plugin="${id}"]`)
  await expect(own).toBeVisible()
  await expect(own.locator('.fit')).toHaveCount(0)
  await page.locator('#hubgo').click()
  await expect(own.locator('.fit')).toHaveText('Should fit')
  await expect(own).toContainText('about 5 GB')
})

test('chat results carry the same label, in Chinese too, and older answers read unknown', async ({
  page,
}) => {
  await page.addInitScript(() => localStorage.setItem('studio.lang', 'zh'))
  await page.route('**/api/chat-hub/search?*', (route) =>
    route.fulfill({ json: ['test/small', 'test/huge', 'test/old'] }),
  )
  await page.route('**/api/chat-hub/inspect?*', (route) => {
    const repo = repoOf(route)
    const snapshot = {
      repo,
      revision: 'a'.repeat(40),
      size: 5e8,
      chat: true,
      runtime: 'mlx',
      licence: 'mit',
    }
    if (repo === 'test/small')
      return route.fulfill({ json: { ...snapshot, hardware: hardware('fits', 3) } })
    if (repo === 'test/huge')
      return route.fulfill({ json: { ...snapshot, hardware: hardware('too_large', 40) } })
    return route.fulfill({ json: snapshot })
  })
  await page.goto('/')
  await page.locator('#studio-shortcuts').getByText('模型').click()
  await page.locator('#setupsheet [data-section=library]').first().waitFor()
  await page.locator('#setupsheet').getByRole('button', { name: '添加模型', exact: true }).click()
  await page.locator('.overview').getByText('搜索 Hugging Face').click()
  const hub = page.locator('.chat-hub')
  await hub.getByRole('button', { name: 'Qwen3' }).click()
  await expect(hub.locator('.fit')).toHaveText(['应该放得下', '超出内存预算', '内存需求未知'])
  await expect(hub.locator('.result').nth(1)).toContainText('估计：约需 40 GB，这台电脑的模型约可用 7 GB。')
})
