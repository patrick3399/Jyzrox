import { describe, it, expect, vi } from 'vitest'
import { render, fireEvent } from '@testing-library/react'

// MarkdownView link handling (novel UX P1, C): in-app hrefs go through next/link
// (client navigation, not a full reload), external links open in a new tab safely,
// and entity links also work in editable mode without opening the block editor.

vi.mock('@/lib/i18n', () => ({
  t: (key: string, vars?: Record<string, string | number>) =>
    vars ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

// Marker mock: anything rendered through next/link carries data-next-link.
vi.mock('next/link', () => ({
  default: ({
    href,
    children,
    ...rest
  }: {
    href: string
    children?: React.ReactNode
    [k: string]: unknown
  }) => (
    <a
      href={href}
      data-next-link="true"
      onClick={(e) => e.preventDefault()}
      {...(rest as Record<string, unknown>)}
    >
      {children}
    </a>
  ),
}))

import { MarkdownView } from '@/components/novels/MarkdownView'

const entityProps = {
  entityNames: ['張三'],
  entityHrefFor: () => '/novels/note/x',
}

function linkWithText(container: HTMLElement, text: string): HTMLAnchorElement {
  const a = Array.from(container.querySelectorAll('a')).find((el) => el.textContent === text)
  expect(a, `link "${text}" should exist`).toBeTruthy()
  return a as HTMLAnchorElement
}

describe('MarkdownView links', () => {
  it('an entity link to /novels/note/x renders through next/link (client navigation)', () => {
    const { container } = render(
      <MarkdownView content={'張三走進來。'} acts={[]} {...entityProps} />,
    )
    const a = linkWithText(container, '張三')
    expect(a.getAttribute('href')).toBe('/novels/note/x')
    expect(a.getAttribute('data-next-link')).toBe('true')
    expect(a.getAttribute('target')).toBeNull()
  })

  it('a markdown link with an absolute in-app path uses next/link', () => {
    const { container } = render(<MarkdownView content={'[卡片](/novels/note/y)'} acts={[]} />)
    expect(linkWithText(container, '卡片').getAttribute('data-next-link')).toBe('true')
  })

  it('an external https link opens in a new tab with rel noopener noreferrer and no next/link', () => {
    const { container } = render(
      <MarkdownView content={'[外部](https://example.com/a)'} acts={[]} />,
    )
    const a = linkWithText(container, '外部')
    expect(a.getAttribute('href')).toBe('https://example.com/a')
    expect(a.getAttribute('target')).toBe('_blank')
    expect(a.getAttribute('rel')).toBe('noopener noreferrer')
    expect(a.getAttribute('data-next-link')).toBeNull()
  })

  it('a protocol-relative //host link is external (target=_blank), not an in-app next/link', () => {
    const { container } = render(<MarkdownView content={'[怪](//evil.example/x)'} acts={[]} />)
    const a = linkWithText(container, '怪')
    expect(a.getAttribute('data-next-link')).toBeNull()
    expect(a.getAttribute('target')).toBe('_blank')
  })

  it('a #fragment link stays a plain anchor (no target, no next/link)', () => {
    const { container } = render(<MarkdownView content={'[跳](#act-1)'} acts={[]} />)
    const a = linkWithText(container, '跳')
    expect(a.getAttribute('href')).toBe('#act-1')
    expect(a.getAttribute('data-next-link')).toBeNull()
    expect(a.getAttribute('target')).toBeNull()
  })
})

describe('MarkdownView entity links in editable mode', () => {
  it('entity links ARE rendered when editable=true', () => {
    const { container } = render(
      <MarkdownView content={'張三走進來。'} acts={[]} editable {...entityProps} />,
    )
    const a = linkWithText(container, '張三')
    expect(a.getAttribute('href')).toBe('/novels/note/x')
  })

  it('clicking an entity link in editable mode does not request a block edit', () => {
    const onRequestEdit = vi.fn()
    const { container } = render(
      <MarkdownView
        content={'張三走進來。'}
        acts={[]}
        editable
        onRequestEdit={onRequestEdit}
        {...entityProps}
      />,
    )
    fireEvent.click(linkWithText(container, '張三'))
    expect(onRequestEdit).not.toHaveBeenCalled()
  })

  it('turning entity links on does not change any block data-line-start / data-line-end', () => {
    const content = '# 標題\n\n張三走進來。\n\n- 張三\n- 李四\n\n> 張三說話\n'
    const attrs = (root: HTMLElement) =>
      Array.from(root.querySelectorAll('[data-line-start]')).map(
        (el) =>
          `${el.tagName}:${el.getAttribute('data-line-start')}-${el.getAttribute('data-line-end')}`,
      )
    const plain = render(<MarkdownView content={content} acts={[]} editable />)
    const before = attrs(plain.container)
    plain.unmount()
    const linked = render(<MarkdownView content={content} acts={[]} editable {...entityProps} />)
    expect(linked.container.querySelector('a')).not.toBeNull()
    expect(attrs(linked.container)).toEqual(before)
    expect(before.length).toBeGreaterThan(3)
  })
})
