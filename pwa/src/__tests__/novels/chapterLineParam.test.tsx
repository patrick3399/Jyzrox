import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, within } from '@testing-library/react'

// Search hit -> exact line: the chapter page reads ?line=N, hands it to Reader as the
// numeric `targetLine` prop, and must NOT carry it onto prev/next/select links.

vi.mock('@/lib/i18n', () => ({ t: (key: string) => key }))
vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => 'en' }))

const h = vi.hoisted(() => ({
  search: '',
  push: vi.fn(),
  readerProps: [] as Array<Record<string, unknown>>,
  chapters: [
    { name: '第01章', path: '作品A/第01章.md' },
    { name: '第02章', path: '作品A/第02章.md' },
    { name: '第03章', path: '作品A/第03章.md' },
  ],
}))
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: h.push, replace: vi.fn(), back: vi.fn() }),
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
vi.mock('@/components/novels/Reader', () => ({
  Reader: (props: Record<string, unknown>) => {
    h.readerProps.push(props)
    return <div data-testid="reader" />
  },
}))
vi.mock('@/components/novels/Editor', () => ({ Editor: () => <div /> }))
vi.mock('@/components/novels/HistoryPanel', () => ({ HistoryPanel: () => <div /> }))
vi.mock('@/components/novels/FormatPanel', () => ({ FormatPanel: () => <div /> }))

import NovelChapterPage from '@/app/novels/[work]/[chapter]/page'

const q = (p: string) => 'path=' + encodeURIComponent(p)

beforeEach(() => {
  vi.clearAllMocks()
  h.readerProps.length = 0
  h.search = ''
})

describe('chapter page ?line=', () => {
  it('?line=12 is passed to Reader as the number targetLine=12', () => {
    h.search = q('作品A/第02章.md') + '&line=12'
    render(<NovelChapterPage />)
    const last = h.readerProps[h.readerProps.length - 1]
    expect(last.targetLine).toBe(12)
  })

  it('no ?line= leaves targetLine undefined', () => {
    h.search = q('作品A/第02章.md')
    render(<NovelChapterPage />)
    expect(h.readerProps[h.readerProps.length - 1].targetLine).toBeUndefined()
  })

  it('non-positive or junk ?line= values give no targetLine', () => {
    for (const bad of ['0', '-4', 'abc', '']) {
      h.readerProps.length = 0
      h.search = q('作品A/第02章.md') + '&line=' + bad
      const { unmount } = render(<NovelChapterPage />)
      expect(h.readerProps[h.readerProps.length - 1].targetLine).toBeUndefined()
      unmount()
    }
  })

  it('prev/next links and the jump-select do not carry line= forward', () => {
    h.search = q('作品A/第02章.md') + '&line=12'
    const { container } = render(<NovelChapterPage />)
    const nav = within(screen.getByTestId('chapter-nav-top'))
    expect(
      nav.getByRole('link', { name: 'novels.prevChapter' }).getAttribute('href'),
    ).not.toContain('line=')
    expect(
      nav.getByRole('link', { name: 'novels.nextChapter' }).getAttribute('href'),
    ).not.toContain('line=')
    const hrefs = Array.from(container.querySelectorAll('a')).map((a) => a.getAttribute('href'))
    expect(hrefs.filter((x) => x?.includes('line='))).toEqual([])
  })
})
