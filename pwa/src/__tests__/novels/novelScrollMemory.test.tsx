import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'

// The bug this guards: novel pages forgot where you were. Leaving a list/chapter and
// coming back (or reloading) reset scroll, the search query, the notes filter, the
// chapter view and the opened category sections. State now lives in the URL and
// sessionStorage (`novel-scroll:*`, `novel-category-open:*`) via the real
// useScrollRestore(persist).

vi.mock('@/lib/i18n', () => ({ t: (key: string) => key }))
vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => 'en' }))
vi.mock('@/components/LoadingSpinner', () => ({
  LoadingSpinner: () => <span data-testid="loading-spinner" />,
}))

const h = vi.hoisted(() => ({
  search: '',
  pathname: '/novels',
  params: {} as Record<string, string>,
  replace: vi.fn(),
  push: vi.fn(),
  search_fn: vi.fn(),
  notes_fn: vi.fn(),
  hits: [] as Array<{ path: string; line: number; text: string; category?: string }>,
}))
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: h.push, replace: h.replace, back: vi.fn() }),
  usePathname: () => h.pathname,
  useParams: () => h.params,
  useSearchParams: () => new URLSearchParams(h.search),
}))

vi.mock('swr', () => ({
  default: (key: unknown, fetcher?: (k: unknown) => unknown) => {
    if (key && fetcher) {
      try {
        fetcher(key)
      } catch {
        // fetcher result is irrelevant
      }
    }
    const k0 = Array.isArray(key) ? key[0] : key
    let data: unknown
    if (k0 === 'novel-works')
      data = { works: [{ name: '作品A', chapter_count: 1, updated_at: null }] }
    else if (k0 === 'novel-chapters')
      data = {
        chapters: [{ name: '第01章', path: '作品A/第01章.md', title: null, chars: 10, mtime: 0 }],
        categories: {},
      }
    else if (k0 === 'novel-search') data = { hits: h.hits }
    else if (k0 === 'novel-notes')
      data = {
        notes: [{ path: '作品A/Setting/張三.md', title: '張三', note_type: 'character' }],
      }
    else if (k0 === 'novel-files')
      data = {
        files: [
          { path: '作品A/Draft/初稿.md', name: '初稿', chars: 5, mtime: 0, category: 'draft' },
        ],
      }
    return { data, isLoading: false }
  },
  mutate: vi.fn(),
}))
vi.mock('@/hooks/useProfile', () => ({ useProfile: () => ({ data: { role: 'admin' } }) }))
vi.mock('@/lib/api', () => ({
  api: {
    novels: {
      listWorks: vi.fn(),
      listChapters: vi.fn(),
      listWorkFiles: vi.fn(),
      readFile: vi.fn(),
      get search() {
        return h.search_fn
      },
      get notes() {
        return h.notes_fn
      },
    },
  },
}))
vi.mock('@/components/novels/RepoStatusBar', () => ({ RepoStatusBar: () => <div /> }))
vi.mock('@/components/novels/Reader', () => ({ Reader: () => <div data-testid="reader" /> }))
vi.mock('@/components/novels/Editor', () => ({ Editor: () => <div /> }))
vi.mock('@/components/novels/HistoryPanel', () => ({
  HistoryPanel: () => <div data-testid="history-panel" />,
}))
vi.mock('@/components/novels/FormatPanel', () => ({ FormatPanel: () => <div /> }))

import NovelsPage from '@/app/novels/page'
import NovelWorkPage from '@/app/novels/[work]/page'
import NovelNotesPage from '@/app/novels/notes/page'
import NovelSearchPage from '@/app/novels/search/page'
import NovelChapterPage from '@/app/novels/[work]/[chapter]/page'
import { WorkCategorySection } from '@/components/novels/WorkCategorySection'

let scrollTo: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
  h.search = ''
  h.params = {}
  h.hits = []
  scrollTo = vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
    cb(0)
    return 0
  })
})
afterEach(() => vi.restoreAllMocks())

const store = (key: string, scrollY: number) =>
  sessionStorage.setItem(key, JSON.stringify({ scrollY }))

describe('novel scroll restore', () => {
  it('works list restores novel-scroll:works when stored scrollY is 640', () => {
    store('novel-scroll:works', 640)
    render(<NovelsPage />)
    expect(scrollTo).toHaveBeenCalledWith(0, 640)
  })

  it('work page restores novel-scroll:work:<work> when stored scrollY is 640', () => {
    h.params = { work: encodeURIComponent('作品A') }
    store('novel-scroll:work:作品A', 640)
    render(<NovelWorkPage />)
    expect(scrollTo).toHaveBeenCalledWith(0, 640)
  })

  it('notes page restores novel-scroll:notes: (all types) when stored scrollY is 640', () => {
    store('novel-scroll:notes:', 640)
    render(<NovelNotesPage />)
    expect(scrollTo).toHaveBeenCalledWith(0, 640)
  })

  it('search page restores novel-scroll:search:<q> when the URL carries ?q=', () => {
    h.search = 'q=' + encodeURIComponent('龍')
    store('novel-scroll:search:龍', 640)
    render(<NovelSearchPage />)
    expect(scrollTo).toHaveBeenCalledWith(0, 640)
  })
})

describe('notes type filter lives in the URL', () => {
  it('?type=event preselects event and queries the notes api with type event', () => {
    h.search = 'type=event'
    render(<NovelNotesPage />)
    expect((screen.getByLabelText('novels.filterByType') as HTMLSelectElement).value).toBe('event')
    expect(h.notes_fn).toHaveBeenCalledWith(expect.objectContaining({ type: 'event' }))
  })

  it('changing the type select replaces the URL with ?type=character', () => {
    render(<NovelNotesPage />)
    fireEvent.change(screen.getByLabelText('novels.filterByType'), {
      target: { value: 'character' },
    })
    expect(h.replace).toHaveBeenCalledWith('/novels/notes?type=character')
  })
})

describe('search query lives in the URL', () => {
  it('?q=龍 fills the input and runs the search with 龍', () => {
    h.search = 'q=' + encodeURIComponent('龍')
    render(<NovelSearchPage />)
    expect(
      (screen.getByPlaceholderText('novels.searchPlaceholder') as HTMLInputElement).value,
    ).toBe('龍')
    expect(h.search_fn).toHaveBeenCalledWith('龍')
  })

  it('submitting a new query replaces the URL with the encoded ?q=', () => {
    render(<NovelSearchPage />)
    fireEvent.change(screen.getByPlaceholderText('novels.searchPlaceholder'), {
      target: { value: '鳳 凰' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'novels.search' }))
    expect(h.replace).toHaveBeenCalledWith('/novels/search?q=' + encodeURIComponent('鳳 凰'))
  })

  it('a draft-category hit links with &cat=draft', () => {
    h.search = 'q=' + encodeURIComponent('初')
    h.hits = [{ path: '作品A/Draft/初稿.md', line: 0, text: '初稿內容', category: 'draft' }]
    render(<NovelSearchPage />)
    expect(screen.getByRole('link', { name: /初稿內容/ }).getAttribute('href')).toContain(
      '&cat=draft',
    )
  })
})

describe('chapter page view lives in the URL', () => {
  beforeEach(() => {
    h.params = { work: encodeURIComponent('作品A'), chapter: encodeURIComponent('第01章') }
    h.pathname = '/novels/%E4%BD%9C%E5%93%81A/%E7%AC%AC01%E7%AB%A0'
  })

  it('clicking History replaces the URL with view=history and keeps the path param', () => {
    h.search = 'path=' + encodeURIComponent('作品A/第01章.md')
    render(<NovelChapterPage />)
    fireEvent.click(screen.getByRole('button', { name: /novels\.history/ }))
    expect(h.replace).toHaveBeenCalledTimes(1)
    const url = h.replace.mock.calls[0][0] as string
    expect(url).toContain('view=history')
    expect(url).toContain('path=' + encodeURIComponent('作品A/第01章.md'))
  })

  it('?view=history renders the HistoryPanel instead of the Reader', () => {
    h.search = 'path=' + encodeURIComponent('作品A/第01章.md') + '&view=history'
    render(<NovelChapterPage />)
    expect(screen.getByTestId('history-panel')).toBeInTheDocument()
    expect(screen.queryByTestId('reader')).toBeNull()
  })
})

describe('WorkCategorySection open state persists', () => {
  it('renders open on first render when novel-category-open:<work>:<cat> is 1, and closing clears it', () => {
    sessionStorage.setItem('novel-category-open:作品A:draft', '1')
    render(<WorkCategorySection work="作品A" category="draft" count={1} />)
    expect(screen.getByText('初稿')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button'))
    expect(screen.queryByText('初稿')).toBeNull()
    expect(sessionStorage.getItem('novel-category-open:作品A:draft')).toBeNull()
  })
})
