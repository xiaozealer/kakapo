import { test, expect } from '@playwright/test'
import { mkdtempSync, writeFileSync, readFileSync, renameSync, rmSync, readdirSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

// A tiny model-shaped fixture for the real API, registry and library. No runtime or weights are downloaded.
test('Studio registers an external checkpoint, persists it, relocates it and only forgets the entry', async ({
  page,
}) => {
  const root = mkdtempSync(join(tmpdir(), 'kakapo-vits-'))
  const moved = root + '-moved'
  const name = 'Fixture voice'
  const header = Buffer.from(
    JSON.stringify({
      'text_encoder.embed_tokens.weight': { dtype: 'F32', shape: [1], data_offsets: [0, 4] },
      'decoder.conv_pre.weight': { dtype: 'F32', shape: [1], data_offsets: [4, 8] },
    }),
  )
  const size = Buffer.alloc(8)
  size.writeBigUInt64LE(BigInt(header.length))
  const files: Record<string, Buffer> = {
    'config.json': Buffer.from(
      JSON.stringify({ model_type: 'vits', architectures: ['VitsModel'], sampling_rate: 22050 }),
    ),
    'tokenizer_config.json': Buffer.from('{"phonemize":true}'),
    'vocab.json': Buffer.from('{"a":1}'),
    'model.safetensors': Buffer.concat([size, header, Buffer.alloc(8)]),
  }
  try {
    for (const [k, v] of Object.entries(files)) writeFileSync(join(root, k), v)
    await page.goto('/')
    const sheet = page.locator('#setupsheet')
    const open = () => page.locator('#studio-shortcuts').getByText('Models').click()
    await open()
    await sheet.getByRole('button', { name: 'Add model', exact: true }).click()
    await sheet.getByRole('button', { name: /Use local files/ }).click()
    const panel = sheet.locator('.import-local')
    await panel.getByLabel('Model folder').fill(root)
    await panel.getByRole('button', { name: 'Check folder' }).click()
    await panel.getByLabel('Library name').fill(name, { timeout: 6000 })
    await panel.getByRole('button', { name: 'Add to library' }).click()
    const row = sheet.locator('[data-plugin^="local."]').filter({ hasText: name })
    await expect(row).toBeVisible()
    await expect(row.getByRole('button', { name: 'Download' })).toHaveCount(0)
    renameSync(root, moved)
    await page.reload()
    await open()
    await row.getByRole('button', { name: 'Locate folder…' }).click()
    await row.getByLabel('Model folder').fill(moved)
    await row.getByRole('button', { name: 'Check and reconnect' }).click()
    await expect(row.getByText('Files checked.')).toBeVisible()
    await row.getByRole('button', { name: 'Remove from Kakapo…' }).click()
    await row.getByRole('button', { name: 'Remove from Kakapo', exact: true }).click()
    await expect(row).toHaveCount(0)
    expect(readdirSync(moved).sort()).toEqual(Object.keys(files).sort())
    for (const [k, v] of Object.entries(files)) expect(readFileSync(join(moved, k))).toEqual(v)
  } finally {
    for (const p of [root, moved]) rmSync(p, { recursive: true, force: true })
  }
})
