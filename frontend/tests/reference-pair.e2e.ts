import { expect, test } from '@playwright/test'

test('pin a supporting performance to one line, reload and revert it', async ({ page, request }) => {
  const upload = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'two-clips.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# In the library\n\nQuiet now.\n'),
      },
    },
  })
  expect(upload.ok()).toBe(true)
  const { id } = await upload.json()
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  const read = async () => (await (await request.get(url)).json()).lines
  const voice = 'NARRATOR'
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  let capacity = 3
  try {
    // The model-free server normally offers a single-reference speech plugin.
    await page.route('**/api/info', async (route) => {
      const response = await route.fetch()
      const info = await response.json()
      info.facts.refs = 5
      info.facts.reference_pair = true
      info.ref_clips = capacity
      await route.fulfill({ response, json: info })
    })
    await page.route('**/api/refs?*', async (route) => {
      const query = new URL(route.request().url()).searchParams
      const refs = [
        { id: 'n1', text: 'Good evening.' },
        { id: 'n2', text: 'Stay close.' },
        { id: 'n3', text: 'Keep going.' },
      ]
      await route.fulfill({
        json: query.has('removed')
          ? []
          : refs.map((r) => ({ ...r, dur: 4, url: '/clip.wav', emotion: 'neutral' })),
      })
    })
    const lines = ['Quiet now.', 'Leave it open.'].map((text) => ({
      text,
      voice,
      label: voice,
      req: { text, voice },
    }))
    expect((await request.put(url + '/lines', { data: { lines } })).ok()).toBe(true)
    const ref = page.locator('#lines [data-act="ref"]').first()
    const select = page.getByLabel('Second clip for this line')
    async function open() {
      await page.goto('/')
      await page.locator('[data-bid="' + id + '"]').click()
      await ref.click()
      await expect(select).toBeVisible()
    }
    await open()
    await expect(select.locator('option')).toHaveCount(3)
    await expect(select.locator('option[value="n1"]')).toHaveCount(0)
    await select.selectOption('n2')
    await expect(ref).toContainText('two clips')
    await expect.poll(async () => (await read())[0].req.support_ref_id).toBe('n2')
    const saved = await read()
    expect(saved[0]).toMatchObject({ ref_id: 'n1', support_ref_id: 'n2', req: { ref_id: 'n1' } })
    expect(saved[1].req).not.toHaveProperty('support_ref_id')
    await open()
    await expect(select).toHaveValue('n2')
    await select.selectOption('n3')
    await expect.poll(async () => (await read())[0].req.support_ref_id).toBe('n3')
    // Even after lowering the clip limit, the saved choice must be visible and clearable.
    capacity = 1
    await open()
    await expect(select).toHaveValue('n3')
    await expect(page.locator('#mpairhelp')).toContainText('unavailable')
    await select.selectOption('')
    await expect.poll(async () => (await read())[0].req.support_ref_id).toBeUndefined()
    expect((await read())[0].ref_id).toBe('n1')
    await ref.click()
    await expect(page.locator('#refsheet')).toBeVisible()
    await expect(select).toBeHidden()
    expect(errors).toEqual([])
  } finally {
    await request.delete(base)
  }
})
