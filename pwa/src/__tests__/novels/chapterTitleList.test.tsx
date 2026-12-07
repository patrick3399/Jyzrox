import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'

vi.mock('@/lib/i18n', () => ({
  t: (key: string, vars?: Record<string, string | number>) =>
    vars ? `${key} ${Object.values(vars).join(' ')}` : key,
}))
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useParams: () => ({ work: 'W' }),
  useSearchParams: () => new URLSearchParams(),
}))
vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => 'en' }))
vi.mock('@/components/BackButton', () => ({ BackButton: () => null }))
vi.mock('@/components/LazyDialogs', () => ({ LazyNovelCreateDialog: () => null }))
vi.mock('@/components/novels/WorkCategorySection', () => ({ WorkCategorySection: () => null }))
vi.mock('swr', () => ({
  default: () => ({
    data: {
      chapters: [
        { path: 'W/01.md', name: '01', title: '第一章：異常的氣味', chars: 5, mtime: 0 },
        { path: 'W/02.md', name: '02', title: null, chars: 5, mtime: 0 },
      ],
      categories: { extra: 0, draft: 0, reference: 0, scrap: 0 },
    },
    isLoading: false,
  }),
  mutate: vi.fn(),
}))
vi.mock('@/hooks/useProfile', () => ({ useProfile: () => ({ data: { role: 'viewer' } }) }))
vi.mock('@/lib/api', () => ({ api: { novels: { listChapters: vi.fn(), lintWork: vi.fn() } } }))

import NovelWorkPage from '@/app/novels/[work]/page'

describe('work page chapter list', () => {
  it('shows the title as primary label with the stem secondary; falls back to the stem', () => {
    render(<NovelWorkPage />)
    expect(screen.getByText('第一章：異常的氣味')).toBeInTheDocument()
    expect(screen.getByTestId('chapter-stem-01').textContent).toBe('01')
    expect(screen.getByText('02')).toBeInTheDocument()
    expect(screen.queryByTestId('chapter-stem-02')).toBeNull()
  })
})
