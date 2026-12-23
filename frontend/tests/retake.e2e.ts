import { expect, test, type Route } from '@playwright/test'

test('a delayed retake only replaces the saved request when its own audio arrives', async ({
  page,
  request,
}) => {
  const text = 'There is still time.'
  const voice = 'NARRATOR'
  const upload = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'retake.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Crossing\n\n' + text + '\n'),
      },
    },
  })
  expect(upload.ok()).toBe(true)
  const { id } = await upload.json()
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  const read = async () => (await (await request.get(url)).json()).lines
  const first = { path: 'retake-1.wav', dur: 4 }
  const second = { path: 'retake-2.wav', dur: 5 }
  const pending: Route[] = []
  const inspector = page.locator('#inspector')
  const regenerate = inspector.getByRole('button', { name: 'Regenerate', exact: true })
  async function start() {
    await regenerate.click()
    await expect.poll(() => pending.length).toBe(1)
    return pending.shift()!
  }
  try {
    const lines = [
      { text, voice, label: voice, take: 1, req: { text, voice, take: 1 }, res: first },
      { text: 'We can walk.', voice, label: voice },
    ]
    expect((await request.put(url + '/lines', { data: { lines } })).ok()).toBe(true)
    const original = (await read())[0]
    await page.route('**/api/info', async (route) => {
      const response = await route.fetch()
      const info = await response.json()
      info.facts.takes = true
      await route.fulfill({ response, json: info })
    })
    await page.route('**/api/tts', (route) => {
      pending.push(route)
    })
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    const cancelled = await start()
    expect(cancelled.request().postDataJSON()).toMatchObject({ take: 2, replaces: first.path })

    // Another line forces a real chapter autosave before the request finishes.
    await page.getByLabel('Text of line 2').fill('We can run.')
    await expect.poll(async () => (await read())[1].text).toBe('We can run.')
    expect((await read())[0]).toMatchObject({ key: original.key, take: 1, res: first })
    await page.locator('#ln0 .txt').click()
    await inspector.getByRole('button', { name: 'Stop', exact: true }).click()
    await cancelled.fulfill({ status: 409, json: { detail: 'cancelled' } })
    await expect(regenerate).toBeVisible()

    const failure = await start()
    expect(failure.request().postDataJSON()).toMatchObject({ take: 2, mood: null, replaces: first.path })
    await failure.fulfill({ status: 500, json: { detail: 'Failed to synthesize' } })
    await expect(regenerate).toBeVisible()

    const success = await start()
    expect(success.request().postDataJSON()).toMatchObject({ take: 2, replaces: first.path })
    await success.fulfill({ json: second })
    await expect.poll(async () => (await read())[0]).toMatchObject({ take: 2, res: second })
    await page.getByRole('button', { name: 'Compare takes' }).click()
    const sheet = page.getByRole('dialog', { name: /Compare takes/ })
    await expect(sheet.locator('audio')).toHaveCount(2)
    await sheet.getByRole('button', { name: 'Close' }).click()

    const late = await start()
    await page.getByLabel('Text of line 1').fill('The ferry has gone.')
    await late.fulfill({ json: { path: 'retake-0.wav', dur: 3 } })
    await expect(regenerate).toBeVisible()
    await expect
      .poll(async () => (await read())[0])
      .toMatchObject({
        text: 'The ferry has gone.',
        take: 2,
        res: null,
      })

    // Even with no audio yet, a changed speaker invalidates the in-flight request.
    const recast = await start()
    await page.getByLabel('Voice of line 1').selectOption('阿明')
    await recast.fulfill({ json: first })
    await expect(regenerate).toBeVisible()
    await expect.poll(async () => (await read())[0]).toMatchObject({ voice: '阿明', take: 2, res: null })
  } finally {
    await request.delete(base)
  }
})
