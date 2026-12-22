'use client'

import { createElement, useCallback, useMemo, type ComponentProps, type ReactNode } from 'react'
import Link from 'next/link'
import ReactMarkdown, { defaultUrlTransform, type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { PluggableList } from 'unified'
import { Pencil } from 'lucide-react'
import { remarkWikilink } from './remarkWikilink'
import { remarkEntityLinks } from './remarkEntityLinks'
import { useLongPress } from '@/hooks/useLongPress'
import { t } from '@/lib/i18n'
import type { NovelAct } from '@/lib/api'
import { novelAssetUrl, resolveNovelAssetPath } from '@/lib/novelAsset'
import { BlockEditor, type BlockRange } from './MarkdownBlockEditor'

export type { BlockRange }

/** Minimal shape of the hast node react-markdown passes to custom components. */
type MdNode = {
  position?: { start: { line: number }; end: { line: number } }
}
type AnchorProps = ComponentProps<'a'> & { node?: unknown }
type BlockProps = { node?: MdNode; children?: ReactNode }

function rangeOf(node?: MdNode): BlockRange | null {
  const pos = node?.position
  return pos ? { start: pos.start.line, end: pos.end.line } : null
}

/**
 * Blank out leading YAML frontmatter so it is not rendered as a horizontal rule
 * plus a stray heading (markdown has no frontmatter concept without a plugin).
 *
 * The fence is replaced by the SAME number of newlines rather than removed:
 * every block's source-line range must keep pointing at the right line of the
 * real file, or block editing would splice into the wrong place. Fence
 * detection mirrors the backend's parse_frontmatter so both agree on what
 * counts as metadata.
 */
export function blankFrontmatter(content: string): string {
  if (!content.startsWith('---\n')) return content
  const end = content.indexOf('\n---', 4)
  if (end === -1) return content
  const fence = content.slice(0, end + 4)
  return '\n'.repeat((fence.match(/\n/g) ?? []).length) + content.slice(end + 4)
}

/**
 * Full-Markdown renderer for novel chapters (replaces the hand-rolled per-line
 * renderer). Contracts preserved from the old reader:
 *   1. `### 幕` headings keep `id="act-{index}"` so the TOC + progress restore
 *      (Reader's getElementById('act-N')) keep working. Mapped via the backend's
 *      0-based `acts[].line` against each heading node's 1-based source line.
 *   2. `[[wikilink]]` renders as a highlighted span (via remarkWikilink).
 *
 * Every top-level block carries `data-line-start`/`data-line-end` (1-based source
 * lines). When `editable`, right-click (desktop) / long-press (touch) on a block
 * opens an in-place raw editor for exactly that source range.
 */
export function MarkdownView({
  content,
  acts,
  editable = false,
  path = '',
  baseSha = '',
  editingRange = null,
  saving = false,
  onRequestEdit,
  onSaveBlock,
  onCancelEdit,
  entityNames,
  entityHrefFor,
}: {
  content: string
  acts: NovelAct[]
  editable?: boolean
  path?: string
  baseSha?: string
  editingRange?: BlockRange | null
  saving?: boolean
  onRequestEdit?: (range: BlockRange) => void
  onSaveBlock?: (range: BlockRange, text: string) => void
  onCancelEdit?: () => void
  // Recognized entity names become links to their cards (also while editable).
  entityNames?: string[]
  entityHrefFor?: (name: string) => string
}) {
  // backend acts[].line is 0-based; heading node position is 1-based.
  const lineToAct = useMemo(() => {
    const m = new Map<number, number>()
    for (const a of acts) m.set(a.line, a.index)
    return m
  }, [acts])

  // Both inline plugins only split text nodes; block `position` (hence
  // data-line-start/end and the edit ranges) is unchanged, so entity links are safe
  // in editable mode too.
  const remarkPlugins = useMemo(() => {
    const known = new Set(entityNames ?? [])
    const resolve = (name: string) =>
      entityHrefFor && known.has(name) ? entityHrefFor(name) : undefined
    const base: PluggableList = [remarkGfm, [remarkWikilink, resolve]]
    if (entityNames && entityNames.length > 0 && entityHrefFor) {
      base.push(remarkEntityLinks(entityNames, entityHrefFor))
    }
    return base
  }, [entityNames, entityHrefFor])

  // Rendered source has the frontmatter blanked; `lines` (the edit seed) stays
  // the real file, so a block's range maps back to the same text either way.
  const source = useMemo(() => blankFrontmatter(content), [content])
  const lines = useMemo(() => content.split('\n'), [content])
  const seedFor = useCallback(
    (r: BlockRange) => lines.slice(r.start - 1, r.end).join('\n'),
    [lines],
  )

  const components = useMemo<Components>(() => {
    const lineAttrs = (node?: MdNode): Record<string, number> => {
      const r = rangeOf(node)
      return r ? { 'data-line-start': r.start, 'data-line-end': r.end } : {}
    }

    const isEditing = (r: BlockRange | null) =>
      !!(r && editingRange && r.start === editingRange.start && r.end === editingRange.end)

    const editorFor = (r: BlockRange) => (
      <BlockEditor
        path={path}
        baseSha={baseSha}
        range={r}
        initialText={seedFor(r)}
        saving={saving}
        onSave={(rr, text) => onSaveBlock?.(rr, text)}
        onCancel={() => onCancelEdit?.()}
      />
    )

    const block = (tag: string) => {
      const Block = ({ node, children }: BlockProps) => {
        const r = rangeOf(node)
        if (editable && r && isEditing(r)) return editorFor(r)
        // hr is a void element — it can hold neither children nor the pencil.
        if (tag === 'hr') return createElement('hr', lineAttrs(node))
        return createElement(
          tag,
          lineAttrs(node),
          editable && r ? (
            <>
              {children}
              <button
                type="button"
                tabIndex={-1}
                aria-label={t('novels.editThisBlock')}
                title={t('novels.editThisBlock')}
                className="novel-block-pencil"
                onClick={(e) => {
                  e.preventDefault()
                  onRequestEdit?.(r)
                }}
              >
                <Pencil className="size-3" />
              </button>
            </>
          ) : (
            children
          ),
        )
      }
      Block.displayName = `MdBlock(${tag})`
      return Block
    }

    const heading = (tag: string) => {
      const Heading = ({ node, children }: BlockProps) => {
        const r = rangeOf(node)
        if (editable && r && isEditing(r)) return editorFor(r)
        const attrs: Record<string, string | number> = lineAttrs(node)
        if (r) {
          const actIndex = lineToAct.get(r.start - 1)
          if (actIndex !== undefined) attrs.id = `act-${actIndex}`
        }
        return createElement(tag, attrs, children)
      }
      Heading.displayName = `MdHeading(${tag})`
      return Heading
    }

    const Img = ({ src, alt }: { src?: string | Blob; alt?: string }) => {
      const resolved = typeof src === 'string' ? resolveNovelAssetPath(path, src) : null
      if (!resolved) return <span>{alt ?? ''}</span>
      return (
        <img
          src={novelAssetUrl(resolved)}
          alt={alt ?? ''}
          loading="lazy"
          style={{ maxWidth: '100%', height: 'auto' }}
        />
      )
    }
    // In-app paths navigate client-side; #fragments stay plain; the rest is external.
    // `node` (hast) is dropped so it never reaches the DOM.
    const Anchor = ({ node: _node, href, children, ...rest }: AnchorProps) => {
      void _node
      if (href && href.startsWith('/') && !href.startsWith('//')) {
        return (
          <Link href={href} {...rest}>
            {children}
          </Link>
        )
      }
      if (href?.startsWith('#')) {
        return (
          <a href={href} {...rest}>
            {children}
          </a>
        )
      }
      return (
        <a href={href} target="_blank" rel="noopener noreferrer" {...rest}>
          {children}
        </a>
      )
    }
    return {
      a: Anchor,
      img: Img,
      h1: heading('h1'),
      h2: heading('h2'),
      h3: heading('h3'),
      h4: heading('h4'),
      h5: heading('h5'),
      h6: heading('h6'),
      p: block('p'),
      ul: block('ul'),
      ol: block('ol'),
      blockquote: block('blockquote'),
      pre: block('pre'),
      table: block('table'),
      hr: block('hr'),
    } as Components
  }, [
    lineToAct,
    editable,
    editingRange,
    path,
    baseSha,
    saving,
    seedFor,
    onSaveBlock,
    onCancelEdit,
    onRequestEdit,
  ])

  // Right-click (desktop) + long-press (touch) on a block → request its edit.
  // Reuses the shared useLongPress hook (which also suppresses the synthetic
  // click that follows a long-press). Handlers are only wired when editable.
  const blockRangeFromEvent = useCallback((target: EventTarget | null): BlockRange | null => {
    if (!(target instanceof HTMLElement)) return null
    const el = target.closest('[data-line-start]')
    if (!(el instanceof HTMLElement)) return null
    const start = Number(el.dataset.lineStart)
    const end = Number(el.dataset.lineEnd)
    if (!start || !end) return null
    return { start, end }
  }, [])

  const longPress = useLongPress({
    onLongPress: (e) => {
      const r = blockRangeFromEvent(e.target)
      if (r) onRequestEdit?.(r)
    },
  })

  return (
    <div
      className={editable ? 'novel-markdown novel-editable' : 'novel-markdown'}
      {...(editable ? longPress : {})}
    >
      <ReactMarkdown
        remarkPlugins={remarkPlugins}
        components={components}
        urlTransform={(url, key) => (key === 'src' ? url : defaultUrlTransform(url))}
      >
        {source}
      </ReactMarkdown>
    </div>
  )
}
