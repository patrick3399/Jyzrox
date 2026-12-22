import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'

// Work page reading-progress UI (novel UX P1, A6): per-chapter read state and the
// "continue reading" button derived from api.novels.listProgress(work).

vi.mock('@/lib/i18n', () => ({
  t: (key: string, vars?: Record<string, string | number>) =>
    vars ? `${key} ${Object.values(vars).join(' ')}` : key,
}))
vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => 'en' }))
vi.mock('@/components/LoadingSpinner', () => ({
  LoadingSpinner: () => <span data-testid="loading-spinner" />,
}))
vi.mock('@/hooks/useScrollRestore', () => ({ useScrollRestore: () => {} }))
vi.mock('@/hooks/useProfile', () => ({ useProfile: () => ({ data: { role: 'admin' } }) }))
vi.mock('@/components/LazyDialogs', () => ({ LazyNovelCreateDialog: () => null }))
vi.mock('@/components/novels/WorkCategorySection', () => ({ WorkCategorySection: () => null }))
vi.mock('@/components/novels/OutlineSection', () => ({ OutlineSection: () => null }))
vi.mock('@/components/novels/ChapterSummaryEditor', () => ({ ChapterSummaryEditor: () => null }))
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
  usePathname: () => '/novels/%E4%BD%9C%E5%93%81A',
  useParams: () => ({ work: encodeURIComponent('作品A') }),
}))

type Item = { path: string; position: string; updated_at: string }
const h = vi.hoisted(() => ({
  chapters: [] as Array<{ name: string; path: string; title?: string; chars: number }>,
  items: [] as Item[],
  keys: [] as unknown[],
}))
vi.mock('swr', () => ({
  default: (key: unknown, fetcher?: (k: unknown) => unknown) => {
    h.keys.push(key)
    if (Array.isArray(key) && key[0] === 'novel-chapters')
      return { data: { chapters: h.chapters, categories: {} }, isLoading: false }
    if (Array.isArray(key) && key[0] === 'novel-progress') {
      fetcher?.(key)
      return { data: { items: h.items }, isLoading: false }
    }
    return { data: undefined, isLoading: false }
  },
  mutate: vi.fn(),
}))
vi.mock('@/lib/api', () => ({
  api: {
    novels: { listChapters: vi.fn(), listProgress: vi.fn().mockResolvedValue({ items: [] }) },
  },
}))

import NovelWorkPage from '@/app/novels/[work]/page'
import { api } from '@/lib/api'
import { novelChapterHref } from '@/lib/novels'

const ch = (n: string, title?: string) => ({
  name: `第0${n}章`,
  path: `作品A/第0${n}章.md`,
  title,
  chars: 100,
})
const item = (n: string, position: string, ts: string): Item => ({
  path: `作品A/第0${n}章.md`,
  position,
  updated_at: ts,
})
const hrefOf = (n: string) => novelChapterHref('作品A', `第0${n}章`, `作品A/第0${n}章.md`)

beforeEach(() => {
  vi.clearAllMocks()
  h.keys.length = 0
  h.chapters = [ch('1', '序'), ch('2'), ch('3')]
  h.items = []
})

describe('work page progress', () => {
  it('requests progress with the key [novel-progress, work] and listProgress(work)', () => {
    render(<NovelWorkPage />)
    expect(h.keys).toContainEqual(['novel-progress', '作品A'])
    expect(api.novels.listProgress).toHaveBeenCalledWith('作品A')
  })

  it('chapter rows show read / percent / started / nothing from each chapter item', () => {
    h.chapters = [ch('1'), ch('2'), ch('3'), ch('4')]
    h.items = [
      item('3', 'act:1|offset:30', '2026-01-03T00:00:00Z'),
      item('2', 'line:9|act:0|pct:42', '2026-01-02T00:00:00Z'),
      item('1', 'line:99|act:2|pct:100', '2026-01-01T00:00:00Z'),
    ]
    render(<NovelWorkPage />)
    expect(screen.getByTestId('chapter-progress-第01章').textContent).toContain(
      'novels.progressRead',
    )
    expect(screen.getByTestId('chapter-progress-第02章').textContent).toContain(
      'novels.progressPercent 42',
    )
    expect(screen.getByTestId('chapter-progress-第03章').textContent).toContain(
      'novels.progressStarted',
    )
    expect(screen.queryByTestId('chapter-progress-第04章')).toBeNull()
  })

  it('pct exactly 95 counts as read, pct 94 shows a percent', () => {
    h.items = [
      item('2', 'line:1|act:0|pct:95', '2026-01-02T00:00:00Z'),
      item('1', 'line:1|act:0|pct:94', '2026-01-01T00:00:00Z'),
    ]
    render(<NovelWorkPage />)
    expect(screen.getByTestId('chapter-progress-第02章').textContent).toContain(
      'novels.progressRead',
    )
    expect(screen.getByTestId('chapter-progress-第01章').textContent).toContain(
      'novels.progressPercent 94',
    )
  })
})

describe('work page continue-reading button', () => {
  it('latest item unfinished: links to that chapter, title attr = chapter title', () => {
    h.items = [
      item('1', 'line:5|act:0|pct:40', '2026-01-03T00:00:00Z'),
      item('3', 'line:5|act:0|pct:100', '2026-01-01T00:00:00Z'),
    ]
    render(<NovelWorkPage />)
    const a = screen.getByTestId('continue-reading')
    expect(a.tagName).toBe('A')
    expect(a.getAttribute('href')).toBe(hrefOf('1'))
    expect(a.getAttribute('title')).toBe('序')
    expect(a.textContent).toContain('novels.continueReading')
  })

  it('latest item has no pct (legacy): treated as unfinished, title attr falls back to the name', () => {
    h.items = [item('2', 'act:1|offset:30', '2026-01-03T00:00:00Z')]
    render(<NovelWorkPage />)
    const a = screen.getByTestId('continue-reading')
    expect(a.getAttribute('href')).toBe(hrefOf('2'))
    expect(a.getAttribute('title')).toBe('第02章')
  })

  it('latest item is done: links to the NEXT chapter', () => {
    h.items = [
      item('1', 'line:50|act:0|pct:100', '2026-01-03T00:00:00Z'),
      item('3', 'line:5|act:0|pct:10', '2026-01-01T00:00:00Z'),
    ]
    render(<NovelWorkPage />)
    expect(screen.getByTestId('continue-reading').getAttribute('href')).toBe(hrefOf('2'))
  })

  it('latest item is done on the LAST chapter: no continue button', () => {
    h.items = [
      item('3', 'line:50|act:0|pct:100', '2026-01-03T00:00:00Z'),
      item('1', 'line:5|act:0|pct:10', '2026-01-01T00:00:00Z'),
    ]
    render(<NovelWorkPage />)
    expect(screen.queryByTestId('continue-reading')).toBeNull()
  })

  it('no progress items: no continue button', () => {
    render(<NovelWorkPage />)
    expect(screen.queryByTestId('continue-reading')).toBeNull()
  })

  it('a newer item outside the main chapter list (e.g. an Extra file) is ignored for continue', () => {
    h.items = [
      {
        path: '作品A/Extra/番外1.md',
        position: 'line:1|act:0|pct:20',
        updated_at: '2026-02-01T00:00:00Z',
      },
      item('2', 'line:3|act:0|pct:30', '2026-01-01T00:00:00Z'),
    ]
    render(<NovelWorkPage />)
    expect(screen.getByTestId('continue-reading').getAttribute('href')).toBe(hrefOf('2'))
  })
})
