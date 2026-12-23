import { describe, expect, it } from 'vitest'
import { createSSRApp, h, type VNode } from 'vue'
import { renderToString } from 'vue/server-renderer'
import {
  MarkdownBlock,
  MarkdownInline,
  markdownView,
  renderMarkdown,
  type Block,
  type Definitions,
} from './markdown'

const serialize = (nodes: () => VNode[]) =>
  renderToString(createSSRApp({ render: () => h('div', nodes()) })).then((out) =>
    out.replace(/<!--\[-->|<!--]-->|<!---->/g, ''),
  )
const html = (text: string) => serialize(() => renderMarkdown(text))
const blocksHtml = (blocks: Block[], definitions: Definitions) =>
  serialize(() =>
    blocks.map((block) => h(MarkdownBlock, { key: block.key, node: block.node, definitions })),
  )
const inline = (text: string) => serialize(() => [h(MarkdownInline, { text })])

describe('render', () => {
  it('escapes HTML instead of interpreting it', async () => {
    const out = await html('<script>alert(1)</script>\n\nA <img src=x onerror=alert(1)> **<b>x</b>**')
    expect(out).not.toContain('<script>')
    expect(out).not.toContain('<img')
    expect(out).not.toContain('<b>')
    expect(out).toContain('&lt;script&gt;')
    expect(out).toContain('<strong>&lt;b&gt;x&lt;/b&gt;</strong>')
  })

  it('shows links as text that cannot navigate, also bare URLs and references', async () => {
    const out = await html(
      '[click](javascript:alert(1)) https://example.com [ref][r]\n\n[r]: https://r.example',
    )
    expect(out).not.toContain('<a')
    expect(out).not.toContain('href')
    expect(out).toContain('<span class="md-link" title="javascript:alert(1)">click</span>')
    expect(out).toContain('<span class="md-link" title="https://example.com">https://example.com</span>')
    expect(out).toContain('<span class="md-link" title="https://r.example">ref</span>')
  })

  it('shows an image as its description, never loading it', async () => {
    const out = await html('![a waveform](https://example.com/x.png)')
    expect(out).toContain('<p class="md-p">a waveform</p>')
    expect(out).not.toContain('example.com')
  })

  it('renders paragraphs, lists and code for CJK and mixed text', async () => {
    const out = await html(
      '先留一拍空白。\n\n让铁轨的余音慢慢消失。<em>静默</em>\n\n- 风铃 wind chime\n- 雨声\n\n```\ncode <b>\n```',
    )
    expect(out).toContain('<p class="md-p">先留一拍空白。</p>')
    expect(out).toContain('<p class="md-p">让铁轨的余音慢慢消失。&lt;em&gt;静默&lt;/em&gt;</p>')
    expect(out).toContain('<ul class="md-list"><li>风铃 wind chime</li><li>雨声</li></ul>')
    expect(out).toContain('<pre class="md-code"><code>code &lt;b&gt;</code></pre>')
  })

  it('closes strong emphasis next to CJK punctuation', async () => {
    expect(await html('已经**完成**。下一步是**“混音”**处理')).toContain(
      '已经<strong>完成</strong>。下一步是<strong>“混音”</strong>处理',
    )
  })

  it('renders GitHub tables with their column alignment', async () => {
    const out = await html('| Setting | Range |\n|---|--:|\n| Tempo (BPM) | 30–300 |\n| Key | **A–G#** |')
    expect(out).toContain(
      '<div class="md-table"><table><thead><tr><th>Setting</th><th style="text-align:right;">Range</th></tr></thead>' +
        '<tbody><tr><td>Tempo (BPM)</td><td style="text-align:right;">30–300</td></tr>' +
        '<tr><td>Key</td><td style="text-align:right;"><strong>A–G#</strong></td></tr></tbody></table></div>',
    )
  })

  it('renders strikethrough, task lists and footnotes; a single tilde stays literal', async () => {
    const out = await html('~~old~~ 10~20\n\n- [x] mixed\n- [ ] mastered\n\nSee[^1].\n\n[^1]: The note.')
    expect(out).toContain('<del>old</del> 10~20')
    expect(out).toContain(
      '<ul class="md-list md-tasks"><li class="md-task"><input type="checkbox" checked disabled',
    )
    expect(out).toContain('<sup class="md-footnote-ref">[1]</sup>')
    expect(out).toContain('The note.')
  })

  it('renders headings below the panel and card headings', async () => {
    expect(await html('# Title\n### Small')).toContain(
      '<h4 class="md-h md-h1">Title</h4><h6 class="md-h md-h3">Small</h6>',
    )
  })

  it('numbers ordered lists from their first item and nests indented items', async () => {
    const out = await html('3. three\n4. four\n   - detail')
    expect(out).toContain(
      '<ol class="md-list" start="3"><li>three</li><li>four<ul class="md-list"><li>detail</li></ul></li></ol>',
    )
  })

  it('keeps prose that only looks like a numbered item inside a paragraph', async () => {
    expect(await html('We met in\n2024. It rained.')).toContain(
      '<p class="md-p">We met in\n2024. It rained.</p>',
    )
  })
})

describe('streaming', () => {
  const doc = [
    '## Plan',
    '',
    'First **listen** to the `take`, then:',
    '',
    '1. trim the start',
    '2. lower the music',
    '',
    '| Step | Time |',
    '|---|---|',
    '| mix | 2 s |',
    '',
    '```js',
    'const x = 1',
    '```',
    '',
    '> 先听一遍，再**调整**。',
    '',
    'Done.',
  ].join('\n')

  it('shows the same thing at every point of a stream as a fresh parse of the text so far', async () => {
    for (const size of [1, 3, 7, 16]) {
      const view = markdownView()
      for (let end = size; end < doc.length + size; end += size) {
        const text = doc.slice(0, end)
        const { blocks, definitions } = view(text, true)
        expect(await blocksHtml(blocks, definitions)).toBe(await html(text))
      }
    }
  })

  it('keeps finished blocks as they were while the text grows', () => {
    const view = markdownView()
    const first = view(doc.slice(0, 60), true)
    const later = view(doc, true)
    expect(later.blocks[0]).toBe(first.blocks[0]) // the same object: its component does not render again
    expect(later.definitions).toBe(first.definitions)
  })

  it('shows an unclosed fence as code so far', async () => {
    const view = markdownView()
    const { blocks, definitions } = view('```\nhalf', true)
    expect(await blocksHtml(blocks, definitions)).toContain('<pre class="md-code"><code>half</code></pre>')
  })
})

describe('result rows', () => {
  it('renders inline Markdown in one line', async () => {
    expect(await inline('**mlx** · `16 GB` · ~~old~~')).toBe(
      '<div><span class="md-inline"><strong>mlx</strong> · <code class="md-code-inline">16 GB</code> · <del>old</del></span></div>',
    )
  })

  it('shows a line that would be a block (a list item, a heading) as it was written', async () => {
    expect(await inline('3. Chapter three')).toBe(
      '<div><span class="md-inline">3. Chapter three</span></div>',
    )
    expect(await inline('# 1 take')).toBe('<div><span class="md-inline"># 1 take</span></div>')
    expect(await inline('→ trimmed')).toBe('<div><span class="md-inline">→ trimmed</span></div>')
  })
})
