import { expect, test } from '@playwright/test'

// The model decision is scripted. Control discovery, invocation, the chapter
// picker and the selection are the real Studio running on the disposable shelf.
test('book queue opens the real chooser, cannot launch a job or retarget one line', async ({
  page,
  request,
}) => {
  const uploaded = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'Radio logs.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Hilltop\n\nThe storm moved east.\n\n# 山间\n\n我们正在下山。\n'),
      },
    },
  })
  await expect(uploaded).toBeOK()
  const { id } = await uploaded.json()
  const base = '/api/books/' + id
  try {
    await expect(
      await request.put(base + '/chapters/1/lines', {
        data: {
          lines: [
            { voice: 'NARRATOR', label: 'NARRATOR', text: 'The storm moved east.' },
            { voice: '阿明', label: 'Sam', text: 'Keep the lights on.' },
          ],
        },
      }),
    ).toBeOK()
    let jobs = 0
    page.on('request', (r) => {
      if (r.url().endsWith('/api/books/run')) jobs++
    })
    const controls: string[][] = []
    await page.route('**/api/assistant', async (route) => {
      const sent = route.request().postDataJSON()
      controls.push(sent.controls ?? [])
      await route.fulfill({
        json: {
          title: 'Choose chapters',
          detail: 'Review the queue.',
          scope: 'Book',
          turn: 'q' + controls.length,
          used: 'model',
          action: 'control',
          command: 'queue_book_chapters',
        },
      })
    })
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    await expect(page.locator('#ln1')).toBeVisible()
    await page.keyboard.press('Control+j')
    const prompt = page.locator('#assistant-panel textarea')
    await prompt.fill('Choose chapters for the next run')
    await prompt.press('Enter')
    const review = page.locator('#assistant-panel .assistant-actions .primary')
    await expect(review).toBeVisible()
    expect(controls[0]).toContain('queue_book_chapters')
    expect(controls[0]).not.toContain('regenerate_all_lines')
    await expect(page.locator('#pksheet')).not.toBeVisible()
    await review.click()
    await expect(page.locator('#pksheet')).toBeVisible()
    await expect(page.locator('#pk-list input')).toHaveCount(2)
    await page.locator('#pk-cancel').click()
    await page.locator('#ln1').focus()
    await prompt.fill('给这一行排队')
    await prompt.press('Enter')
    await expect.poll(() => controls.length).toBe(2)
    expect(controls[1]).not.toContain('queue_book_chapters')
    expect(controls[1]).not.toContain('generate_missing_lines')
    await expect(review).toHaveCount(0)
    expect(jobs).toBe(0)
  } finally {
    await request.delete(base)
  }
})

test('Studio Actions preselects only requested untouched chapters and rechecks on Generate', async ({
  page,
  request,
}) => {
  const uploaded = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'Turning tides.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from(
          '# Dusk\n\nWe crossed at low tide.\n\n# 入夜\n\n渔船靠岸了。\n\n# Lanterns\n\nLights drifted out to sea.\n',
        ),
      },
    },
  })
  await expect(uploaded).toBeOK()
  const { id } = await uploaded.json()
  const base = '/api/books/' + id
  let runs = 0
  // The chooser must not start a background job if the proposed chapter has changed.
  await page.route('**/api/books/run', async (route) => {
    runs++
    await route.abort()
  })
  try {
    await expect(
      await request.put(base + '/chapters/1/lines', {
        data: { lines: [{ voice: 'NARRATOR', label: 'NARRATOR', text: 'We crossed at low tide.' }] },
      }),
    ).toBeOK()
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    await expect(page.locator('#ln0')).toBeVisible()
    await page.keyboard.press('Control+k')
    const palette = page.locator('dialog.palette')
    await palette.getByRole('combobox').fill('Plan chapter queue')
    await palette.getByRole('option').filter({ hasText: 'Plan chapter queue' }).first().click()
    const chapters = palette.getByLabel('Chapters', { exact: true })
    await chapters.fill('2')
    await chapters.press('Enter')
    await chapters.press('3')
    await expect(chapters).toHaveValue('2\n3')
    await palette.getByRole('button', { name: 'Preview in Studio' }).click()
    const panel = page.locator('#assistant-panel')
    await panel.getByRole('button', { name: 'Review chapters to generate…' }).click()
    await expect(page.locator('#pk-list input')).toHaveCount(2)
    await expect(page.locator('#pk-list input:checked')).toHaveCount(2)
    await expect(page.locator('#pk-list')).not.toContainText('Dusk')
    await expect(page.locator('#pk-list')).toContainText('入夜')
    expect(runs).toBe(0)
    await expect(
      await request.put(base + '/chapters/2/lines', {
        data: { lines: [{ voice: 'NARRATOR', label: 'NARRATOR', text: '保留这句录音。' }] },
      }),
    ).toBeOK()
    await page.locator('#pk-go').click()
    await expect(page.locator('#pksheet')).not.toBeVisible()
    await expect(page.getByText('The chapter list changed. Review the queue again.')).toBeVisible()
    expect(runs).toBe(0)
  } finally {
    await request.delete(base)
  }
})
