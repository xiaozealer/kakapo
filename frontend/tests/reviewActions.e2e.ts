import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { chapter, type Item } from './reviewFixture'
import { frames, plan, resetModel, script as scriptModel } from './scriptedModel'

test.beforeEach(({ request }) => resetModel(request))
test.afterEach(({ request }) => resetModel(request))

test('script issues audition in place, open the affected line, or ask about exactly that line', async ({
  page,
  request,
}) => {
  await chapter(page, request, async () => {
    const inbox = page.locator('.inbox')
    const entry = inbox.locator('[data-row="1"]')
    await expect(inbox.locator('[data-row="2"] [data-prepare]')).toHaveCount(0)
    await expect(inbox.locator('[data-row="2"] [data-ignore]')).toHaveCount(0)
    const first = inbox.locator('[data-row="0"] .pick')
    await first.check()
    await entry.locator('[data-ignore]').click()
    await expect(entry).toHaveCount(0)
    await expect(first).toBeChecked()
    await inbox.locator('[data-changed]').click()
    await expect(inbox).toContainText('Reused 3')
    await inbox.getByRole('button', { name: /Ignored/ }).click()
    await entry.getByRole('button', { name: 'Reopen' }).click()
    await inbox.getByRole('button', { name: /Listen again/ }).click()
    const sent: object[] = []
    await page.route('**/api/assistant', (r) => {
      sent.push(r.request().postDataJSON())
      return r.fulfill({
        json: { turn: 'a', title: 'Inspect the reading', detail: '', scope: 'Line 2', used: 'rules' },
      })
    })
    await entry.locator('[data-ask-finding]').click()
    await expect(page.locator('#assistant-panel')).toContainText('Inspect the reading')
    expect(sent).toEqual([
      expect.objectContaining({
        message: expect.stringContaining('Wording mismatch'),
        context: expect.objectContaining({ chapter: 1, line: 2, workspace: 'review' }),
      }),
    ])
    await page.keyboard.press('Escape')
    await page.locator('button[data-workspace=script]').click()
    // The joined chapter includes the gap after the first 3-second take.
    await expect(page.locator('#ln1 .line-flag')).toHaveAttribute('data-at', '0:05.5')
    await expect(page.locator('#ln1 .line-flag')).toHaveAccessibleName(/0:05.5 in chapter/)
    await page.locator('.issues-toggle').click()
    const menu = page.locator('#script-issues')
    await expect(menu.locator('.quick-issue').nth(1)).toContainText('0:05.5 in chapter')
    // Audition is always relative to the affected take (1.85 s minus 350 ms).
    await menu.getByRole('button', { name: 'Listen to line 2' }).click()
    await expect
      .poll(() => menu.locator('audio').evaluate((a: HTMLAudioElement) => a.currentTime))
      .toBeGreaterThan(1.49)
    expect(await menu.locator('audio').evaluate((a: HTMLAudioElement) => a.currentTime)).toBeLessThan(3)
    await menu.locator('.quick-row .ib').first().click()
    await expect
      .poll(() => menu.locator('audio').evaluate((a: HTMLAudioElement) => a.currentTime))
      .toBeGreaterThan(0.48)
    await expect(page.locator('#ln1')).toHaveAttribute('aria-selected', 'true')
    await menu.locator('.quick-issue').first().click()
    await expect(page.locator('#ln0')).toHaveAttribute('aria-selected', 'true')
    await expect(page.locator('#line-review')).toContainText('Pronunciation notes')
    await page.locator('#ln2 .line-flag').click()
    await expect(page.locator('#line-review')).toContainText('locked or approved')
  })
})

test('previewing a group keeps failed takes unselectable, applies only chosen tickets and permits undo', async ({
  page,
  request,
}) => {
  await chapter(page, request, async (url, rows) => {
    const actions: string[] = []
    const read = async () => (await (await request.get(url)).json()).lines
    const initial = await read()
    await page.route('**' + url + '/review/repairs', async (route) => {
      const body = route.request().postDataJSON()
      actions.push(body.action)
      if (body.action === 'preview') {
        expect(body.items).toEqual(rows.slice(0, 2))
        return route.fulfill({
          json: {
            items: [
              { ...rows[0], state: 'ready', ticket: 'use-0', url: initial[2].res.url },
              {
                ...rows[1],
                state: 'failed',
                reason: 'failed_checks',
                url: initial[0].res.url,
                review: { issues: [{ code: 'voice', at_s: 1.5 }] },
              },
            ],
          },
        })
      }
      if (body.action === 'apply') {
        expect(body.tickets).toEqual(['use-0'])
        const lines = structuredClone(initial)
        lines[0].res = { path: 'inspector-0.wav', dur: 3 }
        await expect(await request.put(url + '/lines', { data: { lines } })).toBeOK()
        return route.fulfill({ json: { indices: [0], undo: 'undo-0' } })
      }
      expect(body).toEqual({ action: 'undo', undo: 'undo-0' })
      await expect(await request.put(url + '/lines', { data: { lines: initial } })).toBeOK()
      return route.fulfill({ json: { indices: [0] } })
    })
    const checkboxes = page.locator('.inbox .pick')
    await expect(checkboxes).toHaveCount(2)
    await checkboxes.first().check()
    await checkboxes.last().check()
    await page.locator('[data-batch]').click()
    const panel = page.getByRole('dialog', { name: 'Compare repairs' })
    const apply = panel.getByRole('button', { name: /Apply selected/ })
    await expect(apply).toBeDisabled()
    await panel.getByRole('button', { name: /Play · B/ }).click()
    await expect(panel.locator('audio').nth(1)).toHaveJSProperty('paused', false)
    await panel.getByRole('button', { name: 'Listen in context · A' }).click()
    await expect(panel.locator('audio').nth(1)).toHaveJSProperty('paused', true)
    await panel.getByRole('checkbox').check()
    await panel.getByRole('button', { name: 'Next preview' }).click()
    await expect(panel).toContainText('did not pass')
    await expect(panel.getByRole('checkbox')).toHaveCount(0)
    await panel.getByRole('button', { name: /B · Listen at 1.5/ }).click()
    await expect
      .poll(() =>
        panel
          .locator('audio')
          .nth(1)
          .evaluate((a: HTMLAudioElement) => a.currentTime),
      )
      .toBeGreaterThan(1.14)
    expect(actions).toEqual(['preview'])
    const rechecks: unknown[] = []
    page.on('request', (r) => {
      if (r.url().endsWith(url + '/review') && r.method() === 'POST') rechecks.push(r.postDataJSON())
    })
    await apply.click()
    await expect(panel).toContainText('Rechecked. Some findings still need a listen.')
    expect(rechecks).toEqual([{ changed_only: true }])
    expect((await read())[0].res.path).toEqual('inspector-0.wav')
    const adjacent = page.waitForRequest((r) => decodeURIComponent(r.url()).includes('inspector-0.wav'), {
      timeout: 4000,
    })
    await panel.getByRole('button', { name: 'Listen in context · B' }).click()
    await adjacent
    await panel.getByRole('button', { name: 'Undo' }).click()
    await expect(panel).toContainText('Originals restored')
    await expect(panel).toContainText('Rechecked. Some findings still need a listen.')
    expect(rechecks).toEqual([{ changed_only: true }, { changed_only: true }])
    expect((await read())[0].res.path).toEqual(initial[0].res.path)
    await panel.getByRole('button', { name: 'Close' }).click()
    expect(actions).toEqual(['preview', 'apply', 'undo'])
  })
})

test('a wording finding opens the script term in the correct character’s pronunciation notes', async ({
  page,
  request,
}) => {
  await chapter(page, request, async (url) => {
    const before = (await (await request.get(url)).json()).lines
    const issue = page.locator('.inbox [data-row="1"]')
    await expect(issue.locator('.issue')).toContainText('0:05.5 in chapter')
    await issue.getByRole('button', { name: 'Show in Script' }).click()
    await expect(page.locator('#ln1')).toHaveAttribute('aria-selected', 'true')
    await page.locator('#ln1 .line-flag').click()
    const inspector = page.locator('#line-review')
    await inspector.getByRole('button', { name: /0:05.5 in chapter/ }).click()
    await expect
      .poll(() => inspector.locator('audio').evaluate((a: HTMLAudioElement) => a.currentTime))
      .toBeGreaterThan(1.49)
    await inspector.getByRole('button', { name: 'Pronunciation notes' }).click()
    const memory = page.getByRole('dialog', { name: 'Book memory' })
    await expect(memory.getByLabel('Cast')).toHaveValue('Lee')
    const kind = memory.getByRole('combobox', { name: 'Direction notes' })
    await expect(kind).toHaveValue('pronunciation')
    const term = memory.getByLabel('Term (optional)')
    await expect(term).toHaveValue('bell')
    await expect(memory.locator('textarea')).toHaveValue('')
    expect((await (await request.get(url + '/memory')).json()).notes).toEqual([])
    await memory.locator('textarea').fill('Keep the last consonant audible.')
    await memory.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(memory).toHaveCount(0)
    const data = await (await request.get(url + '/memory')).json()
    expect(data.notes).toEqual([
      expect.objectContaining({ speaker: 'Lee', kind: 'pronunciation', subject: 'bell' }),
    ])
    expect((await (await request.get(url)).json()).lines).toEqual(before)
    await page.getByRole('button', { name: 'Book memory' }).click()
    await expect(kind).toHaveValue('performance')
    await page.keyboard.press('Escape')
    // The fixture's other expected term ("light") is absent from this line.
    await page.locator('#ln0 .line-flag').click()
    await inspector.getByRole('button', { name: 'Pronunciation notes' }).click()
    await expect(kind).toHaveValue('pronunciation')
    await expect(term).toHaveValue('')
    await expect(term).toBeFocused()
  })
})

async function applyOne(
  page: Page,
  request: APIRequestContext,
  url: string,
  rows: Item[],
  expired = false,
) {
  const actions: string[] = []
  const read = async () => (await (await request.get(url)).json()).lines
  const initial = await read()
  await page.route('**' + url + '/review/repairs', async (route) => {
    const body = route.request().postDataJSON()
    actions.push(body.action)
    if (body.action === 'undo') {
      expect(body).toEqual({ action: 'undo', undo: 'undo-0' })
      if (expired) return route.continue() // Let the real server reject an unknown receipt.
      await expect(await request.put(url + '/lines', { data: { lines: initial } })).toBeOK()
      return route.fulfill({ json: { indices: [0] } })
    }
    if (body.action === 'preview') {
      expect(body.items).toEqual(rows.slice(0, 2))
      return route.fulfill({
        json: {
          items: rows.slice(0, 2).map((row) => ({
            ...row,
            state: 'ready',
            ticket: 'take-' + row.index,
            url: initial[2].res.url,
          })),
        },
      })
    }
    expect(body).toEqual({ action: 'apply', tickets: ['take-0'] })
    const lines = structuredClone(initial)
    lines[0].res = { path: 'inspector-0.wav', dur: 3 }
    await expect(await request.put(url + '/lines', { data: { lines } })).toBeOK()
    return route.fulfill({ json: { indices: [0], undo: 'undo-0' } })
  })
  const picks = page.locator('.inbox .pick')
  await picks.first().check()
  await picks.last().check()
  await page.locator('[data-batch]').click()
  const panel = page.getByRole('dialog', { name: 'Compare repairs' })
  await panel.getByRole('checkbox').check()
  await panel.getByRole('button', { name: /Apply selected/ }).click()
  await expect(panel).toContainText('Rechecked.')
  await panel.getByRole('button', { name: 'Close' }).click()
  await expect(panel).toHaveCount(0)
  return { actions, read, initial, picks, panel }
}

test('partial approval preserves selection through Ask and a later Undo from Script', async ({
  page,
  request,
}) => {
  await chapter(page, request, async (url, rows) => {
    const { picks, read, initial, panel, actions } = await applyOne(page, request, url, rows)
    await expect(picks.last()).toBeChecked()
    await expect(picks.first()).not.toBeChecked()
    await expect(page.locator('.inbox .repair-picker')).toContainText('Selected 1 / 12')
    const sent: object[] = []
    await page.route('**/api/assistant', (route) => {
      sent.push(route.request().postDataJSON())
      return route.fulfill({
        json: { turn: 's', title: 'Still selected', detail: '', scope: 'Line 2', used: 'rules' },
      })
    })
    await page.locator('.inbox [data-row="1"] [data-ask-finding]').click()
    await expect(page.locator('#assistant-panel')).toContainText('Still selected')
    expect(sent).toEqual([
      expect.objectContaining({
        context: expect.objectContaining({ line: 2, chapter: 1, workspace: 'review' }),
      }),
    ])
    expect((await read())[1]).toEqual(initial[1])
    await page.keyboard.press('Escape')
    await page.locator('button[data-workspace=script]').click()
    const undo = page.getByRole('button', { name: 'Undo repair…' })
    await undo.click()
    await expect(panel).toContainText('Affected lines · 1')
    await expect(panel.getByRole('button', { name: 'Next preview' })).toHaveCount(0)
    await expect(panel.getByRole('checkbox')).toHaveCount(0)
    await expect(panel.locator('audio').first()).toHaveAttribute('src', initial[0].res.url)
    await expect(panel.locator('audio').last()).toHaveAttribute('src', (await read())[0].res.url)
    await panel.getByRole('button', { name: /Play · B/ }).click()
    const playing = await panel.locator('audio').last().elementHandle()
    await expect(panel.locator('audio').last()).toHaveJSProperty('paused', false)
    await page.keyboard.press('Escape')
    await expect(panel).toHaveCount(0)
    expect(await playing?.evaluate((a: HTMLAudioElement) => a.paused)).toBe(true)
    expect((await read())[0].res.path).toBe('inspector-0.wav')
    await undo.click()
    expect(actions).toEqual(['preview', 'apply'])
    await panel.getByRole('button', { name: 'Undo', exact: true }).click()
    await expect(panel).toContainText('Originals restored.')
    await expect(panel).toContainText('Rechecked.')
    await panel.getByRole('button', { name: 'Close' }).click()
    await expect(undo).toHaveCount(0)
    await expect(page.locator('#ln1')).toHaveAttribute('aria-selected', 'true')
    expect(actions).toEqual(['preview', 'apply', 'undo'])
    expect(await read()).toEqual(initial)
  })
})

test('Undo from Review checks the receipt on the server and retains later edits on conflict', async ({
  page,
  request,
}) => {
  await chapter(page, request, async (url, rows) => {
    const { panel, actions, read } = await applyOne(page, request, url, rows, true)
    const lines = await read()
    lines[0].res = { path: 'inspector-1.wav', dur: 4 }
    await expect(await request.put(url + '/lines', { data: { lines } })).toBeOK()
    const edited = await read()
    const undo = page.getByRole('button', { name: 'Undo repair…' })
    await undo.click()
    await panel.getByRole('button', { name: 'Undo', exact: true }).click()
    await expect(panel.getByRole('alert')).toContainText('changed')
    await expect(panel).not.toContainText('Originals restored')
    await expect(panel.getByRole('button', { name: 'Undo', exact: true })).toHaveCount(0)
    await panel.getByRole('button', { name: 'Close' }).click()
    await expect(undo).toHaveCount(0)
    expect(actions).toEqual(['preview', 'apply', 'undo'])
    expect(await read()).toEqual(edited)
  })
})

test('leaving the chapter discards the in-memory receipt even on return', async ({ page, request }) => {
  await chapter(page, request, async (url, rows) => {
    const { actions } = await applyOne(page, request, url, rows)
    const undo = page.getByRole('button', { name: 'Undo repair…' })
    await expect(undo).toBeVisible()
    expect(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]))).not.toContain(
      'undo-0',
    )
    const own = page.locator('#projlist .ownrow').first()
    await own.click()
    await expect(own).toHaveAttribute('aria-current', 'page')
    await expect(undo).toHaveCount(0)
    await page.locator('[data-bid="' + url.split('/')[3] + '"] + .children [data-n="1"]').click()
    await expect(page.locator('#ln2')).toContainText('Leave a light on.')
    await expect(undo).toHaveCount(0)
    expect(actions).toEqual(['preview', 'apply'])
  })
})

test('Ask AI Kakapo reaches the live book handler in either language for both narration and dialogue', async ({
  page,
  request,
}) => {
  await chapter(page, request, async (url) => {
    const initial = (await (await request.get(url)).json()).lines
    for (const lang of ['en', 'zh']) {
      if (lang === 'zh') await page.locator('#langsw button[lang="zh-CN"]').click()
      for (const index of [1, 0]) {
        // The finding reaches the model as a message bound to its line. The model picks the repair.
        await resetModel(request)
        await scriptModel(request, [plan({ op: 'repair' })])
        const response = page.waitForResponse(
          (r) => r.url().endsWith('/api/assistant') && r.request().method() === 'POST',
        )
        await page.locator('.inbox [data-row="' + index + '"] [data-ask-finding]').click()
        const reply = await response
        const body = reply.request().postDataJSON()
        expect(body.context).toMatchObject({ line: index + 1, lang })
        const [offered] = (await frames(request)).frames
        expect(offered.user).toBe(body.message)
        expect(offered.selection).toMatchObject({ line: index + 1 })
        const proposal = await reply.json()
        expect(proposal, JSON.stringify({ message: body.message, proposal })).toMatchObject({
          action: 'book-repair',
          token: expect.any(String),
        })
        await page.keyboard.press('Escape')
      }
    }
    expect((await (await request.get(url)).json()).lines).toEqual(initial)
  })
})

test('a stale or cross-line candidate is rejected and never becomes selectable', async ({
  page,
  request,
}) => {
  await chapter(page, request, async (url, rows) => {
    await page.route('**' + url + '/review/repairs', async (route) => {
      expect(route.request().postDataJSON().items).toEqual([rows[0]])
      return route.fulfill({
        json: {
          items: [{ ...rows[1], state: 'ready', ticket: 'wrong', url: '/audio?path=workbench-1.wav' }],
        },
      })
    })
    await page.locator('.inbox [data-row="0"] [data-prepare]').click()
    const panel = page.getByRole('dialog', { name: 'Compare repairs' })
    await expect(panel.getByRole('alert')).toContainText('changed')
    await expect(panel.getByRole('checkbox')).toHaveCount(0)
    await expect(panel.locator('audio')).toHaveCount(0)
  })
})

async function choose(page: Page, text: string) {
  await page.keyboard.press('Control+k')
  const palette = page.locator('dialog.palette')
  await palette.getByRole('combobox').fill(text)
  await palette.getByRole('option').first().click()
  return palette
}

test('chapter review actions update one pace goal and restore the original report on undo', async ({
  page,
  request,
}) => {
  await chapter(page, request, async (url) => {
    const before = (await (await request.get(url)).json()).lines
    const panel = page.locator('#assistant-panel')
    const input = page.locator('.inbox .pace-box input')
    const palette = await choose(page, 'set_review_pace')
    await palette.getByLabel('Unit *').selectOption('words')
    await palette.getByLabel('Minimum', { exact: true }).fill('105')
    await palette.getByRole('button', { name: 'Preview in Studio' }).click()
    const apply = panel.getByRole('button', { name: /Set minimum/ })
    await expect(apply).toBeVisible()
    await expect(input).toHaveValue('')
    await apply.click()
    await expect(input).toHaveValue('105')
    const undo = panel.getByRole('button', { name: 'Undo', exact: true })
    await undo.click()
    await expect(input).toHaveValue('')
    await choose(page, 'forget_review')
    await palette.getByRole('button', { name: 'Preview in Studio' }).click()
    await panel.getByRole('button', { name: 'Remove report', exact: true }).click()
    await expect(page.locator('.inbox article')).toHaveCount(0)
    await undo.click()
    await expect(page.locator('.inbox article')).toHaveCount(3)
    expect((await (await request.get(url)).json()).lines).toEqual(before)
  })
})

test('the assistant never follows a changed repair selection or previews a protected line', async ({
  page,
  request,
}) => {
  await chapter(page, request, async (url, rows) => {
    const panel = page.locator('#assistant-panel')
    const picks = page.locator('.inbox .pick')
    await picks.first().check()
    let opened = 0
    await page.route('**/api/assistant', (route) => {
      expect(route.request().postDataJSON().controls).toContain('preview_selected_repairs')
      return route.fulfill({
        json: {
          action: 'control',
          command: 'preview_selected_repairs',
          turn: 'line-check',
          title: 'Compare',
          detail: '',
          scope: 'Review',
          used: 'model',
        },
      })
    })
    await page.route('**' + url + '/review/repairs', (route) => {
      opened++
      expect(route.request().postDataJSON().items).toEqual(rows.slice(0, 2))
      return route.fulfill({
        json: { items: rows.slice(0, 2).map((row) => ({ ...row, state: 'unavailable' })) },
      })
    })
    await page.locator('.assistant-trigger:visible').click()
    await panel.locator('textarea').fill('Compare the repairs I picked.')
    await panel.locator('textarea').press('Enter')
    const action = panel.getByRole('button', { name: 'Preview selected repairs' })
    await expect(action).toBeVisible()
    await picks.last().check()
    await action.click()
    await expect(panel).toContainText('That control changed')
    expect(opened).toBe(0)
    const select = async (lines: string) => {
      const palette = await choose(page, 'preview_repairs')
      await palette.getByLabel('Lines', { exact: true }).fill(lines)
      await palette.getByRole('button', { name: 'Preview in Studio' }).click()
    }
    await select('1\n3')
    await expect(panel).toContainText('Kept, ignored and locked lines stay unchanged.')
    await expect(panel.getByRole('button', { name: /Preview repairs/ })).toHaveCount(0)
    expect(opened).toBe(0)
    await select('1\n2')
    await panel.getByRole('button', { name: /Preview repairs/ }).click()
    await expect(page.getByRole('dialog', { name: 'Compare repairs' })).toBeVisible()
    await expect.poll(() => opened).toBe(1)
  })
})

test('review tabs and the chapter issue list are reachable through Studio Actions', async ({
  page,
  request,
}) => {
  await chapter(page, request, async () => {
    await choose(page, 'Show script')
    await expect(page.locator('button[data-workspace=script]')).toHaveAttribute('aria-pressed', 'true')
    await choose(page, 'Toggle script issues')
    await expect(page.locator('#script-issues')).toBeVisible()
    await page.keyboard.press('Escape')
    await page.locator('#projlist .pj-item').filter({ hasText: 'Music rehearsal' }).click()
    await expect(page.locator('#pjtl [data-cid=c3]')).toBeVisible()
    await expect(page.locator('#project-workspace button[data-workspace=review]')).toBeEnabled()
    await choose(page, 'Review output')
    await expect(page.locator('button[data-studio-command=review_output]')).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    await expect(page.locator('#project-review select[name=output]')).toBeEnabled()
    await choose(page, 'Review issues')
    await expect(page.locator('button[data-studio-command=review_issues]')).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    // Review selects a recording after the scan. Open the next menu for that selection.
    await expect(page.locator('#project-review [data-clip-review=c1][aria-pressed=true]')).toBeEnabled()
    await choose(page, 'Show timeline')
    await expect(page.locator('button[data-workspace=timeline]')).toHaveAttribute('aria-pressed', 'true')
  })
})
