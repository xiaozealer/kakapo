import { test, expect } from '@playwright/test'

test('a new separator supplies the track choices and receives only the chosen tracks', async ({ page }) => {
  const model = (id: string, stems: string[], ready: boolean) => ({
    subject: { id, name: id },
    ready,
    tasks: [{ op: 'separate/1', state: 'expected', capabilities: { stems: { value: stems } } }],
  })
  await page.route('**/api/discovery?*', (route) =>
    route.fulfill({
      json: {
        models: [
          model('studio.duet', ['lead_violin', 'cello'], true),
          model('studio.other', ['flute'], false),
        ],
      },
    }),
  )
  await page.route('**/api/projects/*/run', (route) => route.fulfill({ json: {} }))
  await page.goto('/')
  await page.locator('#projlist .pj-item').filter({ hasText: 'Transcript practice' }).click()
  await page.locator('#pjtl .pj-clip').first().click({ button: 'right' })
  await page.locator('[data-do="split"]').first().click()
  const sheet = page.locator('#splitsheet')
  await expect(sheet.getByText('Lead violin')).toBeVisible()
  await sheet.locator('[value="studio.other"]').check()
  await expect(sheet.locator('#splitgo')).toBeDisabled()
  await expect(sheet.locator('#splitsetup')).toBeVisible()
  await sheet.locator('[value="studio.duet"]').check()
  await sheet.locator('#split-s-cello').uncheck()
  await sheet.locator('#split-s-lead_violin').uncheck()
  await expect(sheet.locator('#splitgo')).toBeDisabled()
  await sheet.locator('#split-s-lead_violin').check()
  await expect(sheet.locator('#split-mute')).toBeChecked()
  const sent = page.waitForRequest('**/api/projects/*/run')
  await sheet.locator('#splitgo').click()
  expect((await sent).postDataJSON().plan).toEqual([
    {
      op: 'separate/1',
      plugin: 'studio.duet',
      args: { stems: ['lead_violin'], original: 'mute' },
      clip: expect.any(String),
    },
  ])
})

test('overlaid clips stay selectable, tracks swap M and S, and a second song defaults to isolated playback', async ({
  page,
  request,
}) => {
  const title = 'Overlap check ' + 'long-name-'.repeat(10)
  const { id } = await (await request.post('/api/projects', { data: { name: title } })).json()
  const base = '/api/projects/' + id
  const buffer = await (await request.get('/audio?path=audition.wav')).body()
  const upload = async (track?: string) => {
    const r = await request.post(base + '/import', {
      multipart: {
        file: { name: title + '.wav', mimeType: 'audio/wav', buffer },
        start_s: '0',
        ...(track ? { track } : {}),
      },
    })
    expect(r.ok()).toBeTruthy()
  }
  await upload()
  await upload('t1')
  await upload()
  await page.route('**/api/discovery?*', (route) =>
    route.fulfill({
      json: {
        models: [
          {
            subject: { id: 'test.duet', name: title },
            ready: true,
            tasks: [
              {
                op: 'separate/1',
                state: 'expected',
                capabilities: { stems: { value: ['speech', 'music'] } },
              },
            ],
          },
        ],
      },
    }),
  )
  await page.route('**/api/projects/*/run', (route) => route.fulfill({ json: {} }))
  await page.goto('/')
  await page
    .locator('[data-pid="' + id + '"]')
    .first()
    .click()
  const track = page.locator('#pjtl .pj-row[data-tid=t1]')
  const clips = track.locator('.pj-clip')
  await expect(clips).toHaveCount(2)
  const [a, b] = await Promise.all([clips.first().boundingBox(), clips.last().boundingBox()])
  expect(a!.y + a!.height).toBeLessThanOrEqual(b!.y)
  await expect(clips.last().locator('.lb')).toHaveText(title + ' (2)')
  const mute = track.locator('.pj-ms').first(),
    solo = track.locator('.pj-ms.solo')
  const name = track.locator('.pj-tname')
  await expect(name).toHaveAttribute('title', title)
  const label = await name.boundingBox()
  expect(label!.x + label!.width).toBeLessThanOrEqual((await mute.boundingBox())!.x)
  await mute.click()
  await expect(mute).toHaveAttribute('aria-pressed', 'true')
  await solo.click()
  await expect(solo).toHaveAttribute('aria-pressed', 'true')
  await expect(mute).toHaveAttribute('aria-pressed', 'false')
  await mute.click()
  await expect(mute).toHaveAttribute('aria-pressed', 'true')
  await expect(solo).toHaveAttribute('aria-pressed', 'false')
  await clips.first().click({ button: 'right' })
  await page.locator('#pjctx [data-do=split]').click()
  await expect(page.locator('#split-solo')).toBeChecked()
  await page.locator('#split-mute').uncheck()
  await expect(page.locator('#split-solo')).toBeDisabled()
  await page.locator('#split-mute').check()
  const sent = page.waitForRequest('**/api/projects/*/run')
  await page.locator('#splitgo').click()
  expect((await sent).postDataJSON().plan[0].args).toEqual({
    stems: ['speech', 'music'],
    original: 'mute',
    solo: true,
  })
})
