import { expect, test } from '@playwright/test'
import { writeFileSync } from 'node:fs'
import { chapter, script } from './reviewFixture'
import type { Context } from '../src/features/assistant/protocol'

// Observe only semantic keys from the same menu the user sees. The test server
// has disposable books, tone clips and no chat model. Nothing is executed.
test('real editor control menus bind to the live script, job, timeline and review', async ({
  page,
  request,
}) => {
  const menus: object[] = []
  const panel = page.locator('#assistant-panel')
  const input = panel.locator('textarea')
  await page.route('**/api/assistant', async (route) => {
    const { message } = route.request().postDataJSON()
    await route.fulfill({
      json: {
        action: 'discussion',
        title: 'Captured',
        detail: message,
        scope: 'Practice',
        used: 'rules',
        turn: message,
      },
    })
  })
  async function capture(name: string, ...expected: string[]) {
    if (!(await panel.isVisible())) await page.keyboard.press('Control+j')
    await input.fill(name)
    const response = page.waitForResponse(
      (r) => r.url().endsWith('/api/assistant') && r.request().method() === 'POST',
    )
    await input.press('Enter')
    const { controls, context }: { controls: string[]; context: Context } = (await response)
      .request()
      .postDataJSON()
    await expect(input).toBeEnabled()
    expect(controls).toContain('show_keyboard_shortcuts')
    for (const key of expected) expect(controls, name).toContain(key)
    expect(controls.every((id) => /^[a-z][a-z0-9_]{0,47}$/.test(id))).toBeTruthy()
    expect(controls).not.toContain('delete_project')
    expect(controls).not.toContain('apply_casting_pool')
    const { workspace, clip, line, project, book } = context
    if (name === 'chapter-review') expect(context.reviewSession).toBeGreaterThan(0)
    menus.push({
      name,
      workspace,
      line: !!line,
      book: !!book,
      clip: !!clip,
      project: !!project,
      reviewSession: !!context.reviewSession,
      controls: controls.sort(),
    })
  }

  await page.goto('/')
  await page.locator('#projlist .pj-item').filter({ hasText: 'Transcript practice' }).click()
  const first = page.locator('#pjtl .pj-clip').first()
  await expect(first).toBeVisible()
  await expect(page.locator('#project-workspace button[data-workspace=review]')).toBeEnabled()
  await capture('timeline', 'review_output', 'review_issues', 'show_review')
  // Simulate an in-flight render. The editor builds the job menu. No real
  // local job is launched or stopped by this test.
  await page.evaluate(() => {
    PJ.job = { id: 'disposable', project: PJ.id, what: ['Audition'], st: null, ended: 0 }
  })
  await capture('busy', 'open_project_job', 'cancel_project_job')
  await page.evaluate(() => {
    PJ.job = null
  })
  await first.click()
  await capture('selected', 'review_issues', 'review_output')
  await page.locator('#project-workspace button[data-workspace=review]').click()
  await expect(page.locator('#project-workspace button[data-workspace=review]')).toHaveAttribute(
    'aria-pressed',
    'true',
  )
  await expect(page.locator('#project-review [data-clip-review=c1][aria-pressed=true]')).toBeEnabled()
  await capture('project-review', 'show_timeline')
  await page.locator('#projlist .pj-item').filter({ hasText: 'Music rehearsal' }).click()
  await expect(page.locator('#pjtl [data-cid=c3]')).toBeVisible()
  for (const [i, role] of ['dialogue', 'music', 'effects'].entries()) {
    await page.locator('#pjtl [data-cid=c' + (i + 1) + ']').click()
    await capture(role, 'review_issues', 'review_output')
  }
  await script(page, request, async () => {
    await expect(page.locator('button[data-studio-command=toggle_script_issues]')).toBeVisible()
    await capture('script', 'toggle_script_issues', 'show_review')
    await page.locator('#ln1 .txt').click()
    await capture('line', 'compare_performances', 'estimate_performance')
  })
  // Seed the same local report used by the approval and undo tests. Only the
  // first two rows can be repaired. There is one measured words/minute rate.
  await chapter(page, request, async () => {
    await expect(page.locator('.inbox [data-prepare]')).toHaveCount(2)
    await expect(page.locator('.inbox .pace-box input')).toHaveValue('')
    await capture('chapter-review', 'show_script')
  })
  const output = process.env.STUDIO_CASE_CONTROLS
  if (output) writeFileSync(output, JSON.stringify(menus, null, 2) + '\n', { flag: 'wx' })
})

declare const PJ: { id: string; job: unknown }
