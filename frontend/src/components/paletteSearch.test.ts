import { describe, expect, it } from 'vitest'
import { search } from './paletteSearch'

describe('palette search', () => {
  const models = {
    title: 'Models',
    names: ['models', 'models'],
    keywords: 'Open models. Use switch_model to change one.',
  }
  const switchModel = {
    title: 'Switch model',
    names: ['switch_model', 'switch model'],
    keywords: 'Change the role model.',
  }
  const rename = { title: 'Rename clip', names: ['rename_clip'], keywords: 'Give the clip a new name.' }

  it("ranks a name or title match above a match in another item's description", () => {
    expect(search([models, switchModel], 'switch_model')).toEqual([switchModel, models])
    expect(search([models, switchModel], 'switch model')[0]).toBe(switchModel)
  })

  it('keeps every item whose words appear anywhere, in the original order within a rank', () => {
    expect(search([models, switchModel, rename], 'model')).toEqual([models, switchModel])
    expect(search([rename, models], 'new name')).toEqual([rename])
    expect(search([models, rename], '')).toEqual([models, rename])
  })
})
