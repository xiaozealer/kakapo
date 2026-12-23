import { expect, test } from '@playwright/test'

for (const zh of [false, true]) {
  const unit = zh ? 'han' : 'words'
  const rate = zh ? 211.2 : 165.3
  const goal = zh ? 235 : 184
  const measured = zh ? 235.6 : 184.8
  const text = zh ? '他走到船头，看着远处的灯光。' : 'The moon was still visible above the harbor.'
  const ui = (en: string, cn: string) => (zh ? cn : en)
  test(`narration pace is opt-in, measured and reversible in ${unit}`, async ({ page, request }) => {
    const chapters = '/api/books/000000000000/chapters'
    const { added } = await (await request.post(chapters)).json()
    const url = chapters + '/' + added
    const read = async () => (await (await request.get(url)).json()).lines[0]
    const fasterTake = 'pace-' + unit + '-0.wav'
    const save = async (candidate: boolean) => {
      const req = { text, voice: 'NARRATOR', take: candidate ? 1 : 0 }
      const res = candidate ? { path: fasterTake, dur: 3 } : { path: 'pace-' + unit + '-1.wav', dur: 4 }
      const lines = [{ ...req, req, id: (await read())?.id, label: req.voice, res }]
      expect((await request.put(url + '/lines', { data: { lines, text } })).ok()).toBe(true)
      return read()
    }
    try {
      const original = await save(false)
      // Stand in for the local listening workers. Exercise the actual chapter
      // report, audio playback, saved-take reload and undo through the UI.
      const checked = (speed: number) => ({
        status: 'pass',
        checked: ['signal', 'speaker', 'transcript'],
        missing: {},
        models: {},
        heard: text,
        issues: [],
        review: { evidence: { pace: { unit, rate: speed, units: 8, seconds: 480 / speed, at_s: 0.2 } } },
      })
      let slowing = false
      let enabled = false,
        estimated = false
      let preview: 'error' | 'short' | 'uncleared' | 'pass' = 'error'
      const writes: string[] = []
      await page.route('**' + url + '/listen', async (route) => {
        const body = route.request().postDataJSON()
        const line = await read()
        expect([body.index, body.key, body.path]).toEqual([0, line.key, line.res.path])
        if (slowing) {
          const common = checked(rate)
          if (body.choice === 'review') {
            expect(body.narration_targets).toBeUndefined()
            return route.fulfill({
              json: {
                ...common,
                status: 'check',
                issues: [{ code: 'rushed', at_s: 0.1 }],
                repair: { ticket: 'slow', action: 'pace', rate, unit, goal: rate - 10, factor: 0.88 },
              },
            })
          }
          expect(body.choice).toBe('preview_repair')
          expect(body.ticket).toBe('slow')
          return route.fulfill({
            json: {
              review: checked(preview === 'short' ? rate - 9.99 : rate - 18),
              url: original.res.url,
              ticket: 'pick',
            },
          })
        }
        if (body.choice === 'review') {
          expect(body.narration_targets).toEqual(enabled ? { [unit]: goal } : undefined)
          if (body.with_emotion) estimated = true
          return route.fulfill({
            json: {
              ...checked(rate),
              emotion_deferred: !body.with_emotion,
              repair: enabled
                ? { ticket: 'offer', action: 'pace', rate, unit, goal, factor: 1.12 }
                : undefined,
            },
          })
        }
        expect(Object.keys(body).sort()).toEqual(['choice', 'index', 'key', 'path', 'ticket'])
        if (body.choice === 'preview_repair') {
          expect(body.ticket).toBe('offer')
          if (preview === 'error')
            return route.fulfill({ status: 409, json: { detail: 'Preview unavailable' } })
          return route.fulfill({
            json: {
              review: checked(preview === 'short' ? goal - 0.01 : measured + 0.012345),
              url: original.res.url.replace(original.res.path, fasterTake),
              ticket: preview === 'pass' ? 'pick' : null,
            },
          })
        }
        expect(body.choice).toBe('select_repair')
        expect(['pick', 'undo']).toContain(body.ticket)
        writes.push(body.ticket)
        const saved = await save(body.ticket === 'pick')
        return route.fulfill({
          json: { key: saved.key, path: saved.res.path, ticket: body.ticket === 'pick' ? 'undo' : null },
        })
      })
      await page.goto('/')
      await page.locator('.ownrow[data-n="' + added + '"]').click()
      await expect(page.locator('#ln0 .txt')).toHaveText(text)
      if (zh) await page.locator('#langsw button[lang="zh-CN"]').click()
      const panel = page.getByRole('dialog', { name: /Review take|检查录音/ })
      const open = async () => {
        await page.locator('#review-line-tab').click()
        await page
          .locator('#line-review')
          .getByRole('button', { name: ui('Review take', '检查录音') })
          .click()
        await expect(panel).toBeVisible()
      }
      const button = (name: string) => panel.getByRole('button', { name, exact: true })
      const close = async () => {
        await button(ui('Close', '关闭')).click()
        await expect(panel).toHaveCount(0)
      }
      const setGoal = async (on: boolean) => {
        await page.locator('#chapter-tools [data-workspace=review]').click()
        await page.locator('.pace-box summary').click()
        const field = page.locator('.pace-box input')
        await field.fill(on ? String(goal) : '')
        // Repaint the inbox before blur, as a late editor snapshot can.
        // A programmatic click keeps focus on the draft minimum.
        await page
          .locator('.inbox .groups button[aria-pressed=false]')
          .first()
          .evaluate((button: HTMLButtonElement) => button.click())
        await expect(field).toHaveValue(on ? String(goal) : '')
        await field.press('Tab')
        enabled = on
        await page.locator('#chapter-tools [data-workspace=script]').click()
      }
      await open()
      const faster = button(ui('Preview faster take', '试听加速版'))
      const select = button(ui('Use this take', '使用此版本'))
      await expect(faster).toHaveCount(0)
      await close()
      await setGoal(true)
      await open()
      await button(ui('Estimate mood', '估算情绪')).click()
      await expect(button(ui('Estimate mood', '估算情绪'))).toHaveCount(0)
      expect(estimated).toBe(true)
      const offer = panel.locator('[data-narration-pace]')
      await expect(offer).toContainText(String(goal))
      await expect(offer).toContainText('1.12')
      await expect(offer).toContainText(ui('pitch preserved', '音高不变'))
      await expect(offer).toContainText(ui('later dialogue earlier', '后续台词会提前'))
      await expect(offer).toContainText(ui('Fixed music and sound effects', '固定时间的配乐和音效'))
      await faster.click()
      await expect(panel).toContainText(ui('original recording is unchanged', '原录音未更改'))
      await close()
      for (const outcome of ['short', 'uncleared'] as const) {
        preview = outcome
        await open()
        await faster.click()
        await expect(panel.locator('.decision')).toContainText(
          outcome === 'short'
            ? ui('below your minimum', '低于语速下限')
            : ui('could not be verified', '未通过复查'),
        )
        await expect(select).toHaveCount(0)
        if (outcome === 'short')
          await expect(panel.locator('.take-audio').last()).toContainText('< ' + goal)
        await close()
      }
      preview = 'pass'
      estimated = false
      await page.locator('#ln0 .txt').click()
      await page.keyboard.press('Control+k')
      const menu = page.locator('dialog.palette')
      await menu.getByRole('combobox').fill('estimate performance')
      await menu.getByRole('option', { name: zh ? /检查表演与情绪/ : /Review delivery/ }).click()
      await expect(panel).toBeVisible()
      expect(estimated).toBe(true)
      await faster.click()
      const players = panel.locator('.auditions .take-audio')
      const suffix = ui('words/min', '字/分钟')
      await expect(players.first()).toContainText(rate + ' ' + suffix)
      await expect(players.nth(1)).toContainText(measured + ' ' + suffix)
      await players.nth(1).locator('button').click()
      const b = players.nth(1).locator('audio')
      await expect.poll(() => b.evaluate((a: HTMLAudioElement) => a.currentTime)).toBeGreaterThan(0.02)
      await expect(b).toHaveJSProperty('playbackRate', 1)
      expect(writes).toEqual([])
      await select.click()
      await expect(b).toHaveJSProperty('paused', true)
      await button(ui('Undo', '撤销')).click()
      await expect(panel).toContainText(ui('Original restored', '已恢复原录音'))
      await close()
      expect(writes).toEqual(['pick', 'undo'])
      expect((await read()).res.path).toBe(original.res.path)
      await setGoal(false)
      await open()
      await expect(faster).toHaveCount(0)
      await close()

      // A rushed take can be auditioned even with the narration minimum off.
      // A stale server ticket cannot make an insufficient slowdown selectable.
      slowing = true
      for (const result of ['short', 'pass'] as const) {
        preview = result
        await open()
        await expect(faster).toHaveCount(0)
        await expect(offer).toContainText(ui('dialogue back', '台词会推迟'))
        await button(ui('Preview slower take', '试听放慢版')).click()
        await expect(panel.locator('.decision')).toContainText(
          result === 'short'
            ? ui('did not clear', '未通过复查')
            : ui('cleared the pace check', '通过语速复查'),
        )
        await expect(select).toHaveCount(result === 'pass' ? 1 : 0)
        await close()
      }
      expect(writes).toEqual(['pick', 'undo'])
    } finally {
      await request.delete(url)
    }
  })
}
