import { readFileSync } from 'node:fs'
import { expect, test } from '@playwright/test'

test('review a linked plugin or a marketplace update and refresh the open book on install and removal', async ({
  page,
  request,
}) => {
  const item = {
    id: 'example.production',
    name: 'Example production',
    description: 'Prepare a chapter with music.',
    kind: 'workflow',
    version: '1.0.0',
    repository: 'https://github.com/example/production',
    sha256: 'a'.repeat(64),
    operations: [],
    backends: [],
    code_licence: 'AGPL-3.0-only',
  }
  const catalog = async () => (await request.get('/api/books/workflows')).json()
  let registryReads = 0
  const reviews: unknown[] = []
  // Keep network traffic local. Use real Studio validation, staging, confirmation and removal.
  await page.route('**/api/plugins/marketplace', async (route) => {
    registryReads++
    await route.fulfill({ json: { plugins: [item] } })
  })
  await page.route('**/api/plugins/add/link', async (route) => {
    const body = route.request().postDataJSON()
    reviews.push(body)
    const manifest = readFileSync('../tests/fixtures/book-workflow/plugin.toml', 'utf8')
    const result = await request.post('/api/plugins/add', {
      multipart: {
        paths: 'plugin.toml',
        files: {
          name: 'plugin.toml',
          mimeType: 'text/plain',
          buffer: Buffer.from(manifest.replace('1.0.0', item.version)),
        },
      },
    })
    await route.fulfill({
      json: {
        ...(await result.json()),
        source_url: item.repository + '/archive/main.zip',
        sha256: item.sha256,
        listed: !!body.id,
      },
    })
  })
  const book = await request.post('/api/books', {
    multipart: {
      file: {
        name: 'In the distance.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# A sound\n\nMusic filled the air.\n'),
      },
    },
  })
  const { id } = await book.json()
  try {
    await page.goto('/')
    await page.locator('[data-bid="' + id + '"]').click()
    const settings = page.locator('#setupsheet')
    const plugins = page.locator('#settings-nav [data-section=plugins]')
    const workflow = page.getByRole('button', { name: 'Example production…' })
    await page.locator('#studio-settings').click()
    await plugins.click()
    await expect(settings.getByText('Bundled with Kakapo', { exact: false })).toBeVisible()
    await settings.getByRole('button', { name: 'Add plugin…' }).click()
    await expect(page.locator('#pachoose')).toBeVisible()
    const input = page.locator('#palink')
    const preview = page.locator('#papreview')
    const confirm = page.locator('#pago')
    await input.fill('http://example.org/production.zip')
    await page.locator('#pacheck').click()
    await expect(page.locator('#pastatus')).toContainText('HTTPS')
    await input.fill(item.repository)
    await input.press('Enter')
    await expect(preview).toContainText('Direct download')
    expect(reviews).toEqual([{ url: item.repository }])
    await input.fill('https://example.org/another.zip')
    await expect(confirm).toBeDisabled()
    await expect(preview).toBeEmpty()
    await page.locator('#pacancel').click()
    expect(registryReads).toBe(0)
    await settings.getByRole('button', { name: 'Marketplace' }).click()
    const listing = settings.locator('[data-listing="example.production"]')
    const search = settings.getByRole('searchbox', { name: 'Search plugins' })
    await search.fill('missing')
    await expect(settings.getByText('No matching plugins.')).toBeVisible()
    await search.fill('book workflow')
    await listing.getByRole('button', { name: 'Install…' }).click()
    await expect(page.locator('#pachoose')).toBeHidden()
    await expect(preview).toContainText('Registry checksum matched')
    await expect(preview).toContainText(item.sha256)
    expect(reviews[1]).toEqual({ id: item.id, sha256: item.sha256 })
    expect(await catalog()).toEqual([])
    await confirm.click()
    await expect(listing).toContainText('Installed 1.0.0')
    expect(await catalog()).toMatchObject([{ id: item.id }])
    item.version = '1.1.0'
    item.sha256 = 'b'.repeat(64)
    await settings.getByRole('button', { name: 'Refresh' }).click()
    await listing.getByRole('button', { name: 'Update…' }).click()
    await expect(preview).toContainText('replaces')
    await confirm.click()
    await expect(listing).toContainText('Installed 1.1.0')
    await page.keyboard.press('Escape')
    await expect(workflow).toBeVisible()
    await page.locator('#studio-settings').click()
    await plugins.click()
    const installed = settings.locator('[data-installed="example.production"]')
    await expect(installed).toContainText('Ready')
    await installed.getByRole('button', { name: 'Remove…' }).click()
    await page.getByRole('button', { name: 'Remove', exact: true }).click()
    await expect(installed).toHaveCount(0)
    await page.keyboard.press('Escape')
    await expect(workflow).toHaveCount(0)
    expect(await catalog()).toEqual([])
  } finally {
    await request.delete('/api/books/' + id)
    await request.delete('/api/plugins/' + item.id)
  }
})

test('Plugins owns packages and links to the exact model without duplicating setup', async ({
  page,
  request,
}) => {
  const catalog = await (await request.get('/api/plugins')).json()
  const worker = {
    id: 'example.compressor',
    name: 'Room compressor',
    source: 'installed',
    version: '1.2.3',
    operations: ['apply_effect/1'],
    variant: { download_mb: 0, memory_gb: 0 },
    state: { runs_here: true, environment: { makes: true } },
  }
  const model = {
    ...worker,
    id: 'example.transform',
    name: 'Transform model',
    operations: ['enhance/1'],
    task: 'cleaning',
    variant: { download_mb: 340, memory_gb: 4 },
  }
  catalog.plugins.push(worker, model)
  catalog.problems = [
    { id: 'bad.plugin', folder: '/bad/plugin', problem: '/bad/plugin/plugin.toml missing' },
  ]
  await page.route('**/api/plugins', (route) => route.fulfill({ json: catalog }))
  await page.goto('/')
  await page.locator('#studio-settings').click()
  const settings = page.locator('#setupsheet')
  const nav = page.locator('#settings-nav')
  const plugins = nav.locator('[data-section=plugins]')
  await nav.locator('[data-section=library]').click()
  await settings.getByRole('button', { name: 'Add model', exact: true }).click()
  await expect(settings.getByRole('button', { name: /Add plugin/i })).toHaveCount(0)
  await expect(settings.locator('[data-plugin="example.compressor"]')).toHaveCount(0)
  await expect(settings.getByText('bad.plugin', { exact: false })).toHaveCount(0)
  const filter = settings.getByRole('searchbox', { name: /Filter this library/ })
  await filter.fill('not a match')
  await plugins.click()
  const tools = settings.locator('[data-installed="example.compressor"]')
  const provider = settings.locator('[data-installed="example.transform"]')
  await expect(tools.getByRole('button', { name: 'Set up' })).toBeVisible()
  await expect(tools.getByRole('button', { name: 'View model' })).toHaveCount(0)
  await expect(settings.getByRole('alert')).toContainText('plugin.toml missing')
  await expect(settings.getByRole('alert')).not.toContainText('/bad/plugin/')
  catalog.problems = []
  await settings.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(settings.getByRole('alert')).toHaveCount(0)
  await expect(provider.getByRole('button', { name: /Set up|Download/ })).toHaveCount(0)
  await provider.getByRole('button', { name: 'View model' }).click()
  const row = settings.locator('[data-plugin="example.transform"]')
  await expect(row).toBeFocused()
  await expect(row.getByRole('button', { name: 'Set Up' })).toBeVisible()
  await expect(row.getByRole('button', { name: /Remove/ })).toHaveCount(0)
  await row.getByRole('button', { name: 'Manage plugin' }).click()
  await expect(provider).toBeFocused()
  await expect(provider.getByRole('button', { name: 'Remove…' })).toBeVisible()
  const director = settings.locator('[data-installed="kakapo.director-2b"]')
  await director.getByRole('button', { name: 'View model' }).click()
  const exact = settings.locator('[data-plugin="kakapo.director-2b"]')
  await expect(exact).toBeFocused()
  await expect(exact.getByRole('button', { name: 'Download' })).toBeVisible()
})
