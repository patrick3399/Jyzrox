import { describe, it, expect } from 'vitest'
import { unified } from 'unified'
import remarkParse from 'remark-parse'
import { visit } from 'unist-util-visit'
import type { Root } from 'mdast'
import { remarkWikilink } from '@/components/novels/remarkWikilink'

// remarkWikilink(resolve?) — resolved names become <a href>, the rest stay <span>.

type Resolver = (name: string) => string | undefined
const run = (resolve?: Resolver) => {
  const tree = unified().use(remarkParse).parse('see [[A]] and [[B]].') as Root
  const transformer = (remarkWikilink as unknown as (r?: Resolver) => (t: Root) => void)(resolve)
  transformer(tree)
  const out: { name: string; hName: string; href?: string }[] = []
  visit(tree, 'text', (n) => {
    const d = (n as { data?: { hName?: string; hProperties?: Record<string, unknown> } }).data
    if (d?.hName) {
      out.push({
        name: String(d.hProperties?.['data-wikilink']),
        hName: d.hName,
        href: d.hProperties?.href as string | undefined,
      })
    }
  })
  return out
}

describe('remarkWikilink resolver', () => {
  it('a name the resolver maps to an href emits an <a> with that href; unmapped names stay spans', () => {
    const out = run((n) => (n === 'A' ? '/novels/note/x/A' : undefined))
    expect(out).toEqual([
      { name: 'A', hName: 'a', href: '/novels/note/x/A' },
      { name: 'B', hName: 'span', href: undefined },
    ])
  })

  it('with no resolver every wikilink is still a span (legacy behaviour)', () => {
    const out = run()
    expect(out.map((o) => o.hName)).toEqual(['span', 'span'])
    expect(out.every((o) => o.href === undefined)).toBe(true)
  })
})
