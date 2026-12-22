import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act, within } from '@testing-library/react'

// Novel UX P2 Reader contract:
//  1. act TOC: mobile <details> above the article (collapsed, closes on pick), sticky
//     desktop nav, aria-current="location" follows the act heading above the read line
//  2. reader settings popover (line height / width), legacy prefs defaults, full-bleed article
//  3. linked notes (backlinks chips + [[wikilinks]] in the body) link to the note card

vi.mock('@/lib/i18n', () => ({
  t: (key: string, vars?: Record<string, string | number>) =>
    vars ? `${key} ${Object.values(vars).join(' ')}` : key,
}))
vi.mock('@/components/LoadingSpinner', () => ({
  LoadingSpinner: () => <span data-testid="loading-spinner" />,
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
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

const h = vi.hoisted(() => {
  const mockFile = {
    path: '作品A/第01章.md',
    // line 1 h1 | 3 h3(act-0) | 5 p | 7 h3(act-1) | 9 p
    content: '# 第一章\n\n### 幕一\n\n正文一 [[張三]] 與 [[路人]]。\n\n### 幕二\n\n正文二。\n',
    base_sha: 'abc1234',
    acts: [
      { index: 0, title: '幕一', line: 2 },
      { index: 1, title: '幕二', line: 6 },
    ],
    backlinks: ['張三', '路人'],
  }
  return {
    mockFile,
    notes: [] as unknown[],
    getProgress: vi.fn(),
    putPrefs: vi.fn(),
    actTop: { 'act-0': 200, 'act-1': 900 } as Record<string, number>,
  }
})

vi.mock('swr', () => ({
  default: (key: unknown) => {
    if (Array.isArray(key) && key[0] === 'novel-file') return { data: h.mockFile, isLoading: false }
    return { data: { notes: h.notes }, isLoading: false }
  },
  mutate: vi.fn(),
}))

vi.mock('@/lib/api', () => ({
  api: {
    novels: {
      readFile: vi.fn(),
      notes: vi.fn().mockResolvedValue({ notes: [] }),
      getPrefs: vi.fn().mockResolvedValue({ preferences: {} }),
      putPrefs: h.putPrefs,
      getProgress: h.getProgress,
      putProgress: vi.fn().mockResolvedValue({ ok: true }),
    },
  },
}))

import { Reader } from '@/components/novels/Reader'
import { novelNoteHref } from '@/lib/novels'

const PATH = '作品A/第01章.md'
const origRect = Element.prototype.getBoundingClientRect
const origRaf = window.requestAnimationFrame

async function flush() {
  await act(async () => {
    await new Promise((r) => setTimeout(r, 20))
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  window.localStorage.clear()
  h.notes = []
  h.actTop = { 'act-0': 200, 'act-1': 900 }
  h.putPrefs.mockResolvedValue({ ok: true })
  h.getProgress.mockResolvedValue({ path: PATH, position: null })
  Element.prototype.getBoundingClientRect = function (this: Element) {
    const top = h.actTop[(this as HTMLElement).id] ?? 0
    return {
      top,
      bottom: top + 40,
      left: 0,
      right: 800,
      width: 800,
      height: 40,
      x: 0,
      y: top,
    } as DOMRect
  }
  // run rAF synchronously so the throttled scroll handler updates the current act at once
  window.requestAnimationFrame = ((cb: FrameRequestCallback) => {
    cb(0)
    return 1
  }) as typeof window.requestAnimationFrame
})

afterEach(() => {
  Element.prototype.getBoundingClientRect = origRect
  window.requestAnimationFrame = origRaf
})

describe('Reader act TOC', () => {
  it('mobile TOC <details> precedes the article in DOM order and is collapsed by default', async () => {
    render(<Reader path={PATH} />)
    await flush()
    const details = screen.getByTestId('reader-toc-mobile') as HTMLDetailsElement
    expect(details.tagName).toBe('DETAILS')
    expect(details.open).toBe(false)
    const article = screen.getByTestId('reader-content')
    expect(details.compareDocumentPosition(article) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('clicking an entry in the mobile TOC closes the <details>', async () => {
    render(<Reader path={PATH} />)
    await flush()
    const details = screen.getByTestId('reader-toc-mobile') as HTMLDetailsElement
    act(() => {
      details.open = true
    })
    expect(details.open).toBe(true)
    fireEvent.click(within(details).getByText('幕二'))
    expect(details.open).toBe(false)
  })

  it('desktop TOC nav is sticky (lg:sticky + lg:self-start) and hidden below lg', async () => {
    render(<Reader path={PATH} />)
    await flush()
    const nav = screen.getByTestId('reader-toc')
    expect(nav.className).toContain('lg:sticky')
    expect(nav.className).toContain('lg:self-start')
    expect(nav.className).toContain('hidden')
    expect(nav.className).toContain('lg:block')
  })

  it('aria-current="location" is on act 0 before any heading passes the read line, then moves to act 1 once #act-1 top < 120', async () => {
    render(<Reader path={PATH} />)
    await flush() // restore step done: scroll handling is unlocked
    const current = (testId: string) =>
      Array.from(screen.getByTestId(testId).querySelectorAll('[aria-current="location"]')).map(
        (e) => e.getAttribute('href'),
      )
    expect(current('reader-toc')).toEqual(['#act-0'])
    expect(current('reader-toc-mobile')).toEqual(['#act-0'])

    h.actTop = { 'act-0': -400, 'act-1': 50 }
    act(() => {
      window.dispatchEvent(new Event('scroll'))
    })
    expect(current('reader-toc')).toEqual(['#act-1'])
    expect(current('reader-toc-mobile')).toEqual(['#act-1'])
  })
})

describe('Reader settings popover', () => {
  it('font size and theme controls are hidden until the readerSettings trigger is clicked', async () => {
    render(<Reader path={PATH} />)
    await flush()
    expect(screen.queryByTestId('reader-font-size')).toBeNull()
    expect(screen.queryByRole('button', { name: 'novels.themeLight' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'novels.readerSettings' }))
    expect(await screen.findByTestId('reader-font-size')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'novels.themeLight' })).toBeInTheDocument()
  })

  it('line height 2.0 applies style.lineHeight "2" to the article and persists lineHeight', async () => {
    render(<Reader path={PATH} />)
    await flush()
    fireEvent.click(screen.getByRole('button', { name: 'novels.readerSettings' }))
    const group = await screen.findByRole('group', { name: 'novels.lineHeight' })
    fireEvent.click(within(group).getByRole('button', { name: '2.0' }))
    expect(screen.getByTestId('reader-content').style.lineHeight).toBe('2')
    expect(h.putPrefs).toHaveBeenCalledWith(expect.objectContaining({ lineHeight: 2 }))
  })

  it('width narrow applies style.maxWidth "36rem" and persists width "narrow"', async () => {
    render(<Reader path={PATH} />)
    await flush()
    fireEvent.click(screen.getByRole('button', { name: 'novels.readerSettings' }))
    const group = await screen.findByRole('group', { name: 'novels.readingWidth' })
    fireEvent.click(within(group).getByRole('button', { name: 'novels.widthNarrow' }))
    expect(screen.getByTestId('reader-content').style.maxWidth).toBe('36rem')
    expect(h.putPrefs).toHaveBeenCalledWith(expect.objectContaining({ width: 'narrow' }))
  })

  it('legacy cached prefs without lineHeight/width default to 1.8 and medium (44rem)', async () => {
    window.localStorage.setItem('novel:prefs', JSON.stringify({ fontSize: 20, theme: 'sepia' }))
    render(<Reader path={PATH} />)
    await flush()
    const article = screen.getByTestId('reader-content')
    expect(article.style.lineHeight).toBe('1.8')
    expect(article.style.maxWidth).toBe('44rem')
    expect(article.style.fontSize).toBe('20px')
    expect(article.getAttribute('data-theme')).toBe('sepia')
  })

  it('the article is full-bleed on mobile: -mx-4 and rounded-none', async () => {
    render(<Reader path={PATH} />)
    await flush()
    const cls = screen.getByTestId('reader-content').className.split(/\s+/)
    expect(cls).toContain('-mx-4')
    expect(cls).toContain('rounded-none')
  })
})

describe('Reader linked notes', () => {
  const note = {
    path: '作品A/Setting/設定-張三.md',
    title: '設定-張三',
    note_type: null,
    aliases: ['張三'],
    frontmatter: {},
  }

  it('a backlink resolving in the entity index is a link to the note; an unresolved one is not', async () => {
    h.notes = [note]
    render(<Reader path={PATH} />)
    await flush()
    const chip = screen.getByTestId('linked-note-張三')
    expect(chip.tagName).toBe('A')
    expect(chip.getAttribute('href')).toBe(novelNoteHref(note.path))
    expect(screen.queryByTestId('linked-note-路人')).toBeNull()
    for (const el of screen.getAllByText('路人')) expect(el.closest('a')).toBeNull()
  })

  it('[[Name]] in the body is an <a data-wikilink> when resolvable and a <span data-wikilink> otherwise', async () => {
    h.notes = [note]
    const { container } = render(<Reader path={PATH} />)
    await flush()
    const resolved = container.querySelector(
      '[data-testid="reader-content"] [data-wikilink="張三"]',
    )
    const unresolved = container.querySelector(
      '[data-testid="reader-content"] [data-wikilink="路人"]',
    )
    expect(resolved?.tagName).toBe('A')
    expect(resolved?.getAttribute('href')).toBe(novelNoteHref(note.path))
    expect(unresolved?.tagName).toBe('SPAN')
  })
})
