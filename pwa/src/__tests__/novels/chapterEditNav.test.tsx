import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'

// While editing (?view=edit) the top chapter bar and the bottom prev/next row must not
// render, so a stray tap cannot navigate away from unsaved text. Other views keep them.

vi.mock('@/lib/i18n', () => ({ t: (key: string) => key }))
vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => 'en' }))

const h = vi.hoisted(() => ({
  search: '',
  chapters: [
    { name: '第01章', path: '作品A/第01章.md' },
    { name: '第02章', path: '作品A/第02章.md' },
    { name: '第03章', path: '作品A/第03章.md' },
  ],
}))
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
  usePathname: () => '/novels/作品A/x',
  useParams: () => ({ work: '作品A', chapter: 'x' }),
  useSearchParams: () => new URLSearchParams(h.search),
}))
vi.mock('swr', () => ({
  default: (key: unknown) => {
    if (Array.isArray(key) && key[0] === 'novel-chapters')
      return { data: { chapters: h.chapters }, isLoading: false }
    return { data: undefined, isLoading: false }
  },
  mutate: vi.fn(),
}))
vi.mock('@/hooks/useProfile', () => ({ useProfile: () => ({ data: { role: 'admin' } }) }))
vi.mock('@/lib/api', () => ({
  api: { novels: { listChapters: vi.fn(), readFile: vi.fn(), listWorkFiles: vi.fn() } },
}))
vi.mock('@/components/novels/Reader', () => ({ Reader: () => <div data-testid="reader" /> }))
vi.mock('@/components/novels/Editor', () => ({ Editor: () => <div data-testid="editor" /> }))
vi.mock('@/components/novels/HistoryPanel', () => ({ HistoryPanel: () => <div /> }))
vi.mock('@/components/novels/FormatPanel', () => ({ FormatPanel: () => <div /> }))

import NovelChapterPage from '@/app/novels/[work]/[chapter]/page'

const PATH = 'path=' + encodeURIComponent('作品A/第02章.md')

beforeEach(() => {
  vi.clearAllMocks()
})

describe('chapter page in edit view', () => {
  it('?view=edit renders the editor but no top bar, sentinel or bottom prev/next row', () => {
    h.search = PATH + '&view=edit'
    render(<NovelChapterPage />)
    expect(screen.getByTestId('editor')).toBeInTheDocument()
    expect(screen.queryByTestId('chapter-nav-top')).toBeNull()
    expect(screen.queryByTestId('chapter-nav-sentinel')).toBeNull()
    expect(screen.queryByTestId('chapter-nav-bottom')).toBeNull()
  })

  it('?view=history keeps both the top bar and the bottom row', () => {
    h.search = PATH + '&view=history'
    render(<NovelChapterPage />)
    expect(screen.getByTestId('chapter-nav-top')).toBeInTheDocument()
    expect(screen.getByTestId('chapter-nav-bottom')).toBeInTheDocument()
  })
})
