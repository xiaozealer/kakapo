import { expect, test, type Page } from '@playwright/test'

async function hold(page: Page, url: string) {
  let release!: () => void
  const gate = new Promise<void>((resolve) => (release = resolve))
  const pending = page.waitForRequest(url)
  await page.route(
    url,
    async (route) => {
      await gate
      await route.continue()
    },
    { times: 1 },
  )
  return { pending, release }
}

async function selectClip(page: Page, id: string) {
  const project = page.locator('#projlist .pj-item').filter({ hasText: 'Music rehearsal' })
  const target = await project.getAttribute('data-pid')
  expect(target).toBeTruthy()
  await project.click()
  await page.locator('#pjtl [data-cid=' + id + ']').click()
  return { workspace: 'timeline', project: target, clip: id }
}

async function context(page: Page) {
  await page.keyboard.press('Control+j')
  const input = page.locator('#assistant-panel textarea')
  await input.fill('What is selected?')
  const sending = page.waitForRequest('**/api/assistant')
  await input.press('Enter')
  return (await sending).postDataJSON().context
}

test('a late empty sample leaves the selected project clip attached to the assistant', async ({ page }) => {
  const sample = await hold(page, '**/api/sample')
  await page.goto('/')
  await sample.pending
  const target = await selectClip(page, 'c2')
  const loaded = page.waitForResponse('**/api/books')
  sample.release()
  await loaded
  await expect(page.locator('#pjname')).toBeVisible()
  expect(await context(page)).toMatchObject(target)
})

test('a late sample leaves Exports active', async ({ page }) => {
  const sample = await hold(page, '**/api/sample')
  await page.goto('/')
  await sample.pending
  await page.locator('#tab-exports').click()
  const loaded = page.waitForResponse('**/api/books')
  sample.release()
  await loaded
  await expect(page.locator('#tab-exports')).toHaveAttribute('aria-current', 'page')
  expect(await context(page)).toMatchObject({ workspace: 'exports' })
})

test('the saved chapter restores on launch but yields to an explicit project switch', async ({
  page,
  request,
}) => {
  const created = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'Turnstile.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# First stop\n\nThe track was clear.\n'),
      },
    },
  })
  await expect(created).toBeOK()
  const { id } = await created.json()
  const url = '/api/books/' + id
  try {
    await page.addInitScript((key) => localStorage.setItem('studio.bookch', key + ':1'), id)
    await page.goto('/')
    await expect(page.locator('#bookhead')).toContainText('First stop')
    const chapter = await hold(page, '**' + url + '/chapters/1')
    await page.reload()
    await chapter.pending
    const target = await selectClip(page, 'c3')
    const done = page.waitForResponse('**' + url + '/chapters/1')
    chapter.release()
    await (await done).finished()
    expect(await context(page)).toMatchObject(target)
  } finally {
    await request.delete(url)
  }
})

test('opening a personal chapter from the sidebar cannot override a later clip selection', async ({
  page,
  request,
}) => {
  const base = '/api/books/000000000000/chapters'
  const response = await request.post(base)
  await expect(response).toBeOK()
  const { added } = await response.json()
  const url = base + '/' + added
  try {
    await page.goto('/')
    const item = page.locator('.ownrow[data-n="' + added + '"]')
    await expect(item).toBeVisible()
    const chapter = await hold(page, '**' + url)
    await item.click()
    await chapter.pending
    const target = await selectClip(page, 'c1')
    const done = page.waitForResponse('**' + url)
    chapter.release()
    await (await done).finished()
    expect(await context(page)).toMatchObject(target)
  } finally {
    await request.delete(url)
  }
})
