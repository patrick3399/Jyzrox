import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'

// Novel UX P1, D: notes list and graph climb to /novels (toParent); a note card opened
// from a chapter's entity link must go BACK in history (smartBack), not push a parent,
// and offers a work breadcrumb link.

vi.mock('@/lib/i18n', () => ({
  t: (key: string, vars?: Record<string, string | number>) =>
    vars ? `${key} ${Object.values(vars).join(' ')}` : key,
}))
vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => 'en' }))
vi.mock('@/components/LoadingSpinner', () => ({
  LoadingSpinner: () => <span data-testid="loading-spinner" />,
}))
vi.mock('@/components/novels/KnowledgeGraph', () => ({ KnowledgeGraph: () => <div /> }))
vi.mock('@/hooks/useScrollRestore', () => ({ useScrollRestore: () => {} }))

const nav = vi.hoisted(() => ({ push: vi.fn(), back: vi.fn(), replace: vi.fn() }))
vi.mock('next/navigation', () => ({
  useRouter: () => nav,
  usePathname: () => '/novels/x',
  useSearchParams: () => new URLSearchParams(''),
  useParams: () => ({ path: ['作品A', 'Setting', '設定-甲v1.md'].map(encodeURIComponent) }),
}))

vi.mock('swr', () => ({
  default: (key: unknown) => {
    if (Array.isArray(key) && key[0] === 'novel-note')
      return {
        data: { path: '作品A/Setting/設定-甲v1.md', content: '甲的設定', acts: [], editable: true },
        isLoading: false,
      }
    return { data: { notes: [], nodes: [], links: [], appearances: [] }, isLoading: false }
  },
  mutate: vi.fn(),
}))
vi.mock('@/lib/api', () => ({
  api: {
    novels: { notes: vi.fn(), graph: vi.fn(), readFile: vi.fn(), appearances: vi.fn() },
  },
}))

import NovelNotesPage from '@/app/novels/notes/page'
import NovelGraphPage from '@/app/novels/graph/page'
import NovelNotePage from '@/app/novels/note/[...path]/page'

const backFab = () => screen.getByRole('button', { name: /common\.back/i })

beforeEach(() => {
  vi.clearAllMocks()
  Object.defineProperty(window.history, 'length', { value: 3, configurable: true })
  try {
    sessionStorage.clear()
  } catch {
    // ignore
  }
})

describe('novel knowledge pages back navigation', () => {
  it('notes list: the back FAB pushes /novels (toParent), not history back', () => {
    render(<NovelNotesPage />)
    fireEvent.click(backFab())
    expect(nav.push).toHaveBeenCalledWith('/novels')
    expect(nav.back).not.toHaveBeenCalled()
  })

  it('graph page: the back FAB pushes /novels (toParent), not history back', () => {
    render(<NovelGraphPage />)
    fireEvent.click(backFab())
    expect(nav.push).toHaveBeenCalledWith('/novels')
    expect(nav.back).not.toHaveBeenCalled()
  })

  it('note page opened with history (length > 1): the back FAB calls router.back, never push to a parent', () => {
    render(<NovelNotePage />)
    fireEvent.click(backFab())
    expect(nav.back).toHaveBeenCalledTimes(1)
    expect(nav.push).not.toHaveBeenCalled()
  })

  it('note page with no history (length 1): the back FAB falls back to pushing /novels/notes', () => {
    Object.defineProperty(window.history, 'length', { value: 1, configurable: true })
    render(<NovelNotePage />)
    fireEvent.click(backFab())
    expect(nav.push).toHaveBeenCalledWith('/novels/notes')
    expect(nav.back).not.toHaveBeenCalled()
  })

  it('note page has a work breadcrumb link to /novels/<encoded work> showing the work name', () => {
    render(<NovelNotePage />)
    const link = screen.getByTestId('note-work-link')
    expect(link.tagName).toBe('A')
    expect(link.getAttribute('href')).toBe(`/novels/${encodeURIComponent('作品A')}`)
    expect(link.textContent).toContain('作品A')
  })
})
