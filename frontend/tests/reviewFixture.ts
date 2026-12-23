import { expect, type APIRequestContext, type Page } from '@playwright/test'

export type Item = { index: number; key: string | null; path: string; revision: string }
type Line = { id: string; key?: string; res: { path: string; url: string } }
type Scenario = (url: string, rows: Item[]) => Promise<void>

export async function chapter(page: Page, request: APIRequestContext, run: Scenario) {
  await script(page, request, async (url, rows) => {
    await page.locator('button[data-workspace=review]').click()
    await page.locator('[data-scan]').click()
    await expect(page.locator('.inbox article')).toHaveCount(3)
    await run(url, rows)
  })
}

// The shared Studio identifies takes by audio digest. Keep these recordings
// paired with the same words and cast for Script and Review.
export async function script(page: Page, request: APIRequestContext, run: Scenario) {
  page.on('pageerror', (e) => {
    throw e
  })
  const added = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'ReviewBench.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# A late encore\n\nThe curtain rises.\n'),
      },
    },
  })
  await expect(added).toBeOK()
  const { id } = await added.json()
  const base = '/api/books/' + id
  const url = base + '/chapters/1'
  try {
    const lines = ['The curtain rises.', 'The bell rings early.', 'Leave a light on.'].map((text, i) => ({
      text,
      voice: i === 1 ? '阿明' : 'NARRATOR',
      label: i === 1 ? 'Lee' : 'NARRATOR',
      res: { path: 'workbench-' + i + '.wav', dur: i + 3 },
    }))
    await expect(await request.put(url + '/lines', { data: { lines } })).toBeOK()
    const before: Line[] = (await (await request.get(url)).json()).lines
    const rows = before.map((line, index) => ({
      index,
      key: line.key ?? null,
      path: line.res.path,
      revision: 'rev-' + index,
    }))
    const ignored = new Set<number>()
    await page.route('**' + url + '/review', async (route) => {
      const body = route.request().postData()
      if (body) expect(JSON.parse(body)).toEqual({ changed_only: true })
      const saved: Line[] = body ? (await (await request.get(url)).json()).lines : before
      const events = rows.map((row) => ({
        ...row,
        id: saved[row.index].id,
        key: saved[row.index].key ?? null,
        path: saved[row.index].res.path,
        state: 'checked',
        complete: true,
        ignored: ignored.has(row.index),
        locked: row.index === 2,
        reused: !!body,
        pace: row.index === 0 ? { unit: 'words', units: 3, seconds: 3, rate: 60, at_s: 0 } : null,
        issues: [{ code: row.index === 2 ? 'ambiguous_cast' : 'words', at_s: 0.85 + row.index }],
        differences: [{ kind: 'delete', expected: [row.index === 1 ? 'bell' : 'light'], heard: [] }],
      }))
      return route.fulfill({
        contentType: 'application/x-ndjson',
        body: [{ state: 'start', total: 3 }, ...events, { state: 'complete' }]
          .map((e) => JSON.stringify(e))
          .join('\n'),
      })
    })
    await page.route('**' + url + '/listen', (route) => {
      const { choice, ...item } = route.request().postDataJSON()
      expect(item).toEqual(rows[item.index])
      expect(['ignore', 'reopen']).toContain(choice)
      if (choice === 'ignore') ignored.add(item.index)
      else ignored.delete(item.index)
      return route.fulfill({ json: { ignored: ignored.has(item.index), revision: item.revision } })
    })
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    await expect(page.locator('#ln2')).toBeVisible()
    await run(url, rows)
  } finally {
    await request.delete(base)
  }
}
