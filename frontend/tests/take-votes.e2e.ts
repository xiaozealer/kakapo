import { expect, test } from '@playwright/test'

test('a single-take choice binds fresh speech and reopened audio to the displayed line', async ({
  page,
  request,
}) => {
  const text = 'The first lantern came on.'
  const upload = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'single-vote.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Lamps\n\n' + text + '\n'),
      },
    },
  })
  const { id } = await upload.json()
  const book = '/api/books/' + id
  const chapter = book + '/chapters/1'
  const reviewer = page.locator('#line-review')
  const errors: string[] = []
  const decisions: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  page.on('request', (r) => {
    if (r.url().endsWith('/listen')) decisions.push(r.postDataJSON().choice)
  })
  async function open() {
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    await page.getByRole('button', { name: 'Reviewer', exact: true }).click()
  }
  async function vote(button: string) {
    const response = page.waitForResponse('**/listen')
    await reviewer.getByRole('button', { name: button, exact: true }).click()
    const reply = await response
    expect(reply.ok()).toBe(true)
    const body = reply.request().postDataJSON()
    expect(body.ticket).toMatch(/^[a-f0-9]{64}$/)
    expect((await reply.json()).logged).toBe(true)
    expect((await request.post(chapter + '/listen', { data: body })).status()).toBe(409)
    return body.ticket
  }
  try {
    const initial = await request.put(chapter + '/lines', {
      data: { lines: [{ text, voice: 'NARRATOR', label: 'NARRATOR' }] },
    })
    expect(initial.ok()).toBe(true)
    const [lineId] = (await initial.json()).ids
    await open()
    const generated = page.waitForResponse('**/api/tts')
    await reviewer.getByRole('button', { name: 'Generate', exact: true }).click()
    const digest = (await (await generated).json()).audio_sha256
    expect(digest).toMatch(/^[a-f0-9]{64}$/)
    await expect(reviewer).toContainText('Likes and dislikes stay in the workspace log')
    const first = await vote('Like take')
    const next = (await (await request.get(chapter)).json()).take_choices[lineId]
    expect(next.take).toBe(digest)
    expect(next.ticket).not.toBe(first)
    await open()
    expect(await vote('Dislike take')).toBe(next.ticket)

    // The generation response and autosave disagree about which audio lived
    // at the cache path. The latest ticket must not relabel the player.
    await page.route('**/api/tts', async (route) => {
      const response = await route.fetch()
      const json = await response.json()
      await route.fulfill({ response, json: { ...json, audio_sha256: '0'.repeat(64) } })
    })
    await page.getByRole('button', { name: 'Director', exact: true }).click()
    const done = page.waitForResponse('**/api/tts')
    await page.locator('#inspector').getByRole('button', { name: 'Regenerate', exact: true }).click()
    await done
    await page.getByRole('button', { name: 'Reviewer', exact: true }).click()
    await reviewer.getByRole('button', { name: 'Like take', exact: true }).click()
    await expect(page.getByText('The recording changed. Listen to the current take first.')).toBeVisible()
    expect(decisions).toEqual(['accept', 'reject'])

    // A cached response from an older server cannot authorize a fresh choice.
    await page.route('**' + chapter, async (route) => {
      const response = await route.fetch()
      const json = await response.json()
      delete json.take_choices
      await route.fulfill({ response, json })
    })
    await open()
    await reviewer.getByRole('button', { name: 'Like take', exact: true }).click()
    await expect(page.getByText('The recording changed. Listen to the current take first.')).toBeVisible()
    expect(decisions).toEqual(['accept', 'reject'])
    expect(errors).toEqual([])
  } finally {
    await request.delete(book)
  }
})
