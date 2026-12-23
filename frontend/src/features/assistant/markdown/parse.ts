// The assistant's Markdown grammar: GitHub-flavoured Markdown (tables, task lists, strikethrough, autolinks,
// footnotes) through micromark, plus DeepSeek Harness's CJK-friendly strong emphasis, so **加粗**。 closes before
// Chinese punctuation. Adapted from DeepSeek Harness's parse.ts (MIT, see ./LICENSE-deepseek-harness) without its
// math, local-image and Windows-path extensions, which this panel does not render.
import type { Root } from 'mdast'
import { fromMarkdown } from 'mdast-util-from-markdown'
import { gfmFromMarkdown } from 'mdast-util-gfm'
import { gfm } from 'micromark-extension-gfm'
import { cjkFriendlyStrong } from './cjkFriendlyStrong'

/** GFM strikethrough requires `~~`; a single `~` stays literal, as in ranges such as `10~20`. */
const gfmOptions = { singleTilde: false }

export function parseGfm(text: string): Root {
  return fromMarkdown(text, {
    extensions: [gfm(gfmOptions), cjkFriendlyStrong()],
    mdastExtensions: [gfmFromMarkdown()],
  })
}
