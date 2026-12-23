// Markdown in the assistant's replies: GitHub-flavoured Markdown parsed by micromark, with DeepSeek Harness's
// incremental streaming parser and CJK-friendly emphasis (./LICENSE-deepseek-harness), drawn as Vue VNodes.
// While a reply streams, only its last blocks are parsed again; finished blocks keep their node objects and keys,
// so they never re-render and nothing above the text being written moves.
import type * as Md from 'mdast'
import { defineComponent, h, type PropType, type VNode } from 'vue'
import { IncrementalMarkdownParser } from './incremental'
import { parseGfm } from './parse'
import { collectDefinitions, renderNode, renderNodes } from './render'

export { parseGfm } from './parse'
export { IncrementalMarkdownParser } from './incremental'

export interface Block {
  /** The block's start in the source: stable while the text grows, so a block keeps its component. */
  key: number
  node: Md.RootContent
}
export type Definitions = Map<string, Md.Definition>

const positioned = (nodes: readonly Md.RootContent[]): Block[] =>
  nodes.map((node, index) => ({ node, key: node.position?.start.offset ?? -(index + 1) }))

/** The whole text's blocks, parsed once. */
export function markdownBlocks(text: string): Block[] {
  return positioned(parseGfm(text).children)
}

/**
 * One reply's blocks as they change. A streaming reply is parsed incrementally; a finished one in full. The
 * definitions map keeps its identity while its entries do not change, so finished blocks do not re-render.
 */
export function markdownView() {
  let parser = new IncrementalMarkdownParser(parseGfm)
  let definitions: Definitions = new Map()
  let signature = ''
  return (text: string, streaming: boolean) => {
    let blocks: Block[]
    if (streaming) {
      const update = parser.update(text)
      blocks = [...update.frozen, ...update.tail]
    } else {
      parser = new IncrementalMarkdownParser(parseGfm)
      blocks = markdownBlocks(text)
    }
    const next = collectDefinitions(blocks.map((block) => block.node))
    const nextSignature = [...next].map(([id, node]) => `${id}\u0000${node.url}`).join('\u0001')
    if (nextSignature !== signature) [definitions, signature] = [next, nextSignature]
    return { blocks, definitions }
  }
}

export const MarkdownBlock = defineComponent({
  name: 'MarkdownBlock',
  props: {
    node: { type: Object as PropType<Md.RootContent>, required: true },
    definitions: { type: Object as PropType<Definitions>, required: true },
  },
  setup(props) {
    return () => renderNode(props.node, 0, { definitions: props.definitions })
  },
})

/** A whole text as VNodes (tests and one-off rendering). */
export function renderMarkdown(text: string): VNode[] {
  const root = parseGfm(text)
  const definitions = collectDefinitions(root.children)
  return root.children.map((node, index) => h(MarkdownBlock, { key: index, node, definitions }))
}

/**
 * One line of text with inline Markdown (emphasis, code, links): a row of a result list. A line that would parse
 * as anything but a paragraph (it starts like a list item or a heading) is shown as it was written, never as a block.
 */
export const MarkdownInline = defineComponent({
  name: 'MarkdownInline',
  props: { text: { type: String, required: true } },
  setup(props) {
    return () => {
      const root = parseGfm(props.text)
      const only = root.children.length === 1 ? root.children[0] : undefined
      const definitions = collectDefinitions(root.children)
      return h(
        'span',
        { class: 'md-inline' },
        only?.type === 'paragraph' ? renderNodes(only.children, { definitions }) : props.text,
      )
    }
  },
})
