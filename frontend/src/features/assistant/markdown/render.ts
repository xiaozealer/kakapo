// Markdown syntax trees (mdast) as Vue VNodes. The node mapping follows DeepSeek Harness's render.tsx (MIT, see
// ./LICENSE-deepseek-harness), ported from React to Vue's h() and narrowed to what a reply in this panel needs.
//
// Every piece of text is a text node: no HTML in a reply is ever interpreted (no v-html, raw HTML shows as text).
// Links show as text that never navigates, and images as their description: nothing a reply says loads or opens
// anything.
import type * as Md from 'mdast'
import { h, type VNodeChild } from 'vue'

export interface RenderContext {
  /** Link reference definitions by normalized identifier, so `[text][label]` shows like `[text](url)`. */
  definitions: Map<string, Md.Definition>
  inBlockquote?: boolean
}

export function collectDefinitions(
  nodes: readonly Md.RootContent[],
  into = new Map<string, Md.Definition>(),
) {
  for (const node of nodes) {
    if (node.type === 'definition') {
      const id = node.identifier.toUpperCase()
      if (!into.has(id)) into.set(id, node)
    } else if ('children' in node) collectDefinitions(node.children as Md.RootContent[], into)
  }
  return into
}

// Headings sit below the panel's own and the card's headings: # is h4, deeper levels stop at h6.
const headingTag = (depth: number) => `h${Math.min(6, depth + 3)}`

export function renderNodes(nodes: readonly Md.RootContent[], context: RenderContext): VNodeChild[] {
  return nodes.map((node, index) => renderNode(node, index, context))
}

export function renderNode(node: Md.RootContent, key: PropertyKey, context: RenderContext): VNodeChild {
  switch (node.type) {
    case 'text':
      return node.value
    case 'paragraph':
      return h('p', { key, class: 'md-p' }, renderNodes(node.children, context))
    case 'heading':
      return h(
        headingTag(node.depth),
        { key, class: ['md-h', `md-h${node.depth}`] },
        renderNodes(node.children, context),
      )
    case 'blockquote':
      return h(
        'blockquote',
        { key, class: 'md-quote' },
        renderNodes(node.children, { ...context, inBlockquote: true }),
      )
    case 'thematicBreak':
      return h('hr', { key, class: 'md-rule' })
    case 'break':
      return h('br', { key })
    case 'strong':
      return h('strong', { key }, renderNodes(node.children, context))
    case 'emphasis':
      return h('em', { key }, renderNodes(node.children, context))
    case 'delete':
      return h('del', { key }, renderNodes(node.children, context))
    case 'inlineCode':
      return h('code', { key, class: 'md-code-inline' }, node.value)
    case 'code':
      return h('pre', { key, class: 'md-code', 'data-lang': node.lang || undefined }, [
        h('code', node.value),
      ])
    case 'html':
      return node.value // literal text: no HTML parser ever sees a reply
    case 'list':
      return renderList(node, key, context)
    case 'listItem':
      return renderListItem(node, listItemLoose(node), key, context)
    case 'table':
      return renderTable(node, key, context)
    case 'link':
      return link(node.url, renderNodes(node.children, context), key)
    case 'linkReference': {
      const definition = context.definitions.get(node.identifier.toUpperCase())
      const children = renderNodes(node.children, context)
      // Without its definition (not written yet while streaming), show the source as it was typed.
      return definition ? link(definition.url, children, key) : ['[', ...children, referenceSuffix(node)]
    }
    case 'image':
      return node.alt ?? ''
    case 'imageReference':
      return node.alt ?? ''
    case 'footnoteReference':
      return h('sup', { key, class: 'md-footnote-ref' }, `[${node.label ?? node.identifier}]`)
    case 'footnoteDefinition':
      return h('div', { key, class: 'md-footnote' }, [
        h('sup', `[${node.label ?? node.identifier}]`),
        ' ',
        ...renderNodes(node.children, context),
      ])
    case 'definition':
      return null
    default:
      // Node types without a mapping (a row or cell outside its table, future grammar additions) show nothing.
      return null
  }
}

function link(url: string, children: VNodeChild[], key: PropertyKey) {
  return h('span', { key, class: 'md-link', title: url }, children)
}

function referenceSuffix(node: Md.LinkReference) {
  if (node.referenceType === 'collapsed') return '][]'
  if (node.referenceType === 'full') return `][${node.label ?? node.identifier}]`
  return ']'
}

function listLoose(list: Md.List) {
  return (list.spread ?? false) || list.children.some(listItemLoose)
}

function listItemLoose(item: Md.ListItem) {
  return item.spread ?? item.children.length > 1
}

function renderList(node: Md.List, key: PropertyKey, context: RenderContext) {
  const loose = listLoose(node)
  const tasks = node.children.some((item) => typeof item.checked === 'boolean')
  return h(
    node.ordered ? 'ol' : 'ul',
    {
      key,
      class: ['md-list', tasks && 'md-tasks'],
      start: node.ordered && typeof node.start === 'number' && node.start !== 1 ? node.start : undefined,
    },
    node.children.map((item, index) => renderListItem(item, loose, index, context)),
  )
}

// A tight list shows its items' paragraphs inline; a loose one keeps them as paragraphs.
function renderListItem(item: Md.ListItem, loose: boolean, key: PropertyKey, context: RenderContext) {
  const parts: VNodeChild[] = item.children.map((child, index) =>
    child.type === 'paragraph' && !loose
      ? renderNodes(child.children, context)
      : renderNode(child, index, context),
  )
  const task = typeof item.checked === 'boolean'
  if (task)
    parts.unshift(
      h('input', {
        type: 'checkbox',
        checked: item.checked === true,
        disabled: true,
        'aria-hidden': 'true',
      }),
      ' ',
    )
  return h('li', task ? { key, class: 'md-task' } : { key }, parts)
}

function renderTable(node: Md.Table, key: PropertyKey, context: RenderContext) {
  const align = node.align ?? null
  const [head, ...body] = node.children
  const columns = align?.length ?? head?.children.length ?? 0
  const row = (cells: Md.TableRow, tag: 'th' | 'td', index: number) =>
    h(
      'tr',
      { key: index },
      // With column alignment present, every row has exactly one cell per column.
      Array.from({ length: align ? columns : cells.children.length }, (_, column) =>
        h(
          tag,
          align?.[column] ? { key: column, style: { textAlign: align[column] } } : { key: column },
          cells.children[column] ? renderNodes(cells.children[column].children, context) : [],
        ),
      ),
    )
  // A table scrolls on its own when it is wider than the panel, so the prose around it never does.
  // A wide one can be reached from the keyboard to scroll it.
  return h(
    'div',
    { key, class: 'md-table', tabindex: columns >= 4 && !context.inBlockquote ? 0 : undefined },
    [
      h('table', [
        head ? h('thead', [row(head, 'th', 0)]) : null,
        body.length
          ? h(
              'tbody',
              body.map((cells, index) => row(cells, 'td', index + 1)),
            )
          : null,
      ]),
    ],
  )
}
