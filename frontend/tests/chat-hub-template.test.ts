import { readFileSync } from 'node:fs'
import { parse } from '@vue/compiler-sfc'
import { expect, test } from 'vitest'

// Each search result shows exactly one of: the snapshot's details, the inspect error, or "Checking compatibility…".
// An element placed between those branches takes over their v-else-if / v-else (as the runtime select once did),
// which left "Checking compatibility…" showing on installed and single-runtime rows.
type Prop = { type: number; name: string; exp?: { content: string } }
type Node = { type: number; props?: Prop[]; children?: Node[]; content?: { content?: string } }

function template(file: string) {
  const path = new URL(file, import.meta.url)
  return parse(readFileSync(path, 'utf8'), { filename: path.pathname }).descriptor.template!
    .ast as unknown as Node
}
function branch(node: Node) {
  const d = node.props?.find((p) => p.type === 7 && ['if', 'else-if', 'else'].includes(p.name))
  return d && { name: d.name, condition: d.exp?.content ?? '' }
}
/** The v-if chain of the element showing `{{ expression }}`, as Vue pairs it: element siblings back to the v-if. */
function chainOf(root: Node, expression: string) {
  let found: { name: string; condition: string }[] | undefined
  const walk = (node: Node) => {
    const elements = (node.children ?? []).filter((c) => c.type === 1)
    elements.forEach((el, i) => {
      if (!found && el.children?.some((c) => c.type === 5 && c.content?.content?.trim() === expression)) {
        const chain = []
        for (let j = i; j >= 0; j--) {
          const b = branch(elements[j])
          if (!b) break
          chain.unshift(b)
          if (b.name === 'if') break
        }
        found = chain
      }
    })
    ;(node.children ?? []).forEach(walk)
  }
  walk(root)
  return found
}

test('a result row shows its snapshot, its issue or that it is being checked, and nothing else in between', () => {
  const hub = template('../src/features/models/ChatHub.vue')
  expect(chainOf(hub, 'words.hubCheck')).toEqual([
    { name: 'if', condition: 'row.snapshot' },
    { name: 'else-if', condition: 'row.issue' },
    { name: 'else', condition: '' },
  ])
})
