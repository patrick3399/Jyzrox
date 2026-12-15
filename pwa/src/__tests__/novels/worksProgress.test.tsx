import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'

// Works list "continue reading" (novel UX P1, A7): per work, the most recent progress
// item whose path starts with `<work>/` becomes a sibling link (never nested in the
// card link) plus a muted "last read" line.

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
vi.mock('@/components/novels/RepoStatusBar', () => ({ RepoStatusBar: () => null }))
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
}))

type Item = { path: string; position: string; updated_at: string }
const h = vi.hoisted(() => ({
  items: [] as Item[],
  keys: [] as unknown[],
}))
vi.mock('swr', () => ({
  default: (key: unknown, fetcher?: () => unknown) => {
    h.keys.push(key)
    if (key === 'novel-works')
      return {
        data: {
          works: [
            { name: '作品A', chapter_count: 3 },
            { name: '作品B', chapter_count: 1 },
          ],
        },
        isLoading: false,
      }
    if (key === 'novel-progress-all') {
      fetcher?.()
      return { data: { items: h.items }, isLoading: false }
    }
    return { data: undefined, isLoading: false }
  },
  mutate: vi.fn(),
}))
vi.mock('@/lib/api', () => ({
  api: {
    novels: { listWorks: vi.fn(), listProgress: vi.fn().mockResolvedValue({ items: [] }) },
  },
}))

import NovelsPage from '@/app/novels/page'
import { api } from '@/lib/api'
import { novelChapterHref } from '@/lib/novels'

beforeEach(() => {
  vi.clearAllMocks()
  h.keys.length = 0
  // newest first, as the API returns them; 作品AB is a prefix-sibling of 作品A
  h.items = [
    { path: '作品AB/x.md', position: 'line:1|act:0|pct:1', updated_at: '2026-03-01T00:00:00Z' },
    {
      path: '作品A/第02章.md',
      position: 'line:4|act:0|pct:20',
      updated_at: '2026-02-01T00:00:00Z',
    },
    {
      path: '作品A/第01章.md',
      position: 'line:1|act:0|pct:100',
      updated_at: '2026-01-01T00:00:00Z',
    },
  ]
})

describe('works list continue-reading', () => {
  it('fetches all progress with key novel-progress-all and listProgress() (no work arg)', () => {
    render(<NovelsPage />)
    expect(h.keys).toContain('novel-progress-all')
    expect(api.novels.listProgress).toHaveBeenCalledWith()
  })

  it('continue-<work> links to the most recent item of THAT work (prefix-sibling work ignored)', () => {
    render(<NovelsPage />)
    const link = screen.getByTestId('continue-作品A')
    expect(link.getAttribute('href')).toBe(novelChapterHref('作品A', '第02章', '作品A/第02章.md'))
    expect(link.getAttribute('aria-label')).toBe('novels.continueReadingWork 作品A')
  })

  it('shows the last-read stem (file name without .md) in the card', () => {
    render(<NovelsPage />)
    expect(screen.getByText('novels.lastRead 第02章')).toBeInTheDocument()
  })

  it('a work with no progress has no continue link and no last-read line', () => {
    render(<NovelsPage />)
    expect(screen.queryByTestId('continue-作品B')).toBeNull()
    expect(screen.getAllByText(/^novels\.lastRead /)).toHaveLength(1)
  })

  it('the continue link is a sibling of the card link, never nested inside another <a>', () => {
    render(<NovelsPage />)
    const link = screen.getByTestId('continue-作品A')
    expect(link.parentElement?.closest('a')).toBeNull()
    const cardLink = document.querySelector(`a[href="/novels/${encodeURIComponent('作品A')}"]`)
    expect(cardLink).not.toBeNull()
    expect(cardLink?.contains(link)).toBe(false)
  })

  it('no progress at all: no continue links anywhere', () => {
    h.items = []
    render(<NovelsPage />)
    expect(screen.queryByTestId('continue-作品A')).toBeNull()
    expect(screen.queryByText(/^novels\.lastRead /)).toBeNull()
  })
})
