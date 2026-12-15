import { describe, it, expect, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'

vi.mock('@/lib/i18n', () => ({ t: (key: string) => key }))
vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => 'en' }))
vi.mock('@/components/LoadingSpinner', () => ({
  LoadingSpinner: () => <span data-testid="loading-spinner" />,
}))
// The query now lives in the URL (?q=), so the results render for the URL's q.
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
  usePathname: () => '/novels/search',
  useSearchParams: () => new URLSearchParams('q=%E6%AD%A3%E6%96%87'),
}))

const h = vi.hoisted(() => ({
  current: null as {
    hits: Array<{ path: string; line: number; text: string; category?: string }>
  } | null,
  hits: {
    hits: [{ path: '作品A/第01章.md', line: 4, text: '正文一段' }],
  },
  categoryHits: {
    hits: [
      { path: '作品A/設定/角色卡.md', line: 0, text: '設定筆記內容', category: 'setting' },
      { path: '作品A/廢案/舊稿.md', line: 0, text: '廢案內容', category: 'scrap' },
    ],
  },
}))
h.current = h.hits

vi.mock('swr', () => ({
  default: (key: unknown) =>
    key ? { data: h.current, isLoading: false } : { data: undefined, isLoading: false },
}))
vi.mock('@/lib/api', () => ({ api: { novels: { search: vi.fn() } } }))

import NovelSearchPage from '@/app/novels/search/page'

describe('NovelSearchPage', () => {
  it('renders search hits for the query in the URL', () => {
    render(<NovelSearchPage />)
    expect(screen.getByText('正文一段')).toBeInTheDocument()
    const link = screen.getByRole('link', { name: /正文一段/ })
    expect(link.getAttribute('href')).toContain('/novels/')
    expect(link.getAttribute('href')).toContain('path=')
  })

  it('shows a category badge only for a scrap hit, not for a setting hit', () => {
    h.current = h.categoryHits
    render(<NovelSearchPage />)

    const settingItem = screen.getByText('設定筆記內容').closest('li')
    const scrapItem = screen.getByText('廢案內容').closest('li')
    expect(settingItem).not.toBeNull()
    expect(scrapItem).not.toBeNull()

    expect(
      within(settingItem as HTMLElement).queryByText(/^novels\.category/),
    ).not.toBeInTheDocument()
    expect(within(scrapItem as HTMLElement).getByText('novels.categoryScrap')).toBeInTheDocument()
  })
})

describe('NovelSearchPage hit links carry the exact line', () => {
  it('a hit with 0-based line 4 links with &line=5 (hit.line + 1)', () => {
    h.current = h.hits
    render(<NovelSearchPage />)
    const link = screen.getByRole('link', { name: /正文一段/ })
    expect(link.getAttribute('href')).toContain('&line=5')
  })

  it('a hit on 0-based line 0 links with &line=1 and keeps &cat= before it', () => {
    h.current = h.categoryHits
    render(<NovelSearchPage />)
    const link = screen.getByText('廢案內容').closest('a')
    const href = link?.getAttribute('href') ?? ''
    expect(href).toContain('&cat=scrap&line=1')
  })
})
