import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'

// The bug this guards: prev/next chapter links only existed at the very bottom of a
// long chapter. A sticky top bar (prev / jump select / next) must exist, work for
// category files (?cat=) and stay present in every view.

vi.mock('@/lib/i18n', () => ({ t: (key: string) => key }))
vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => 'en' }))

const h = vi.hoisted(() => ({
  search: '',
  push: vi.fn(),
  replace: vi.fn(),
  chapters: [
    { name: '第01章', path: '作品A/第01章.md', title: '序' },
    { name: '第02章', path: '作品A/第02章.md' },
    { name: '第03章', path: '作品A/第03章.md', title: '終' },
  ],
  files: [
    { path: '作品A/Extra/番外1.md', name: '番外1', chars: 1, mtime: 0, category: 'extra' },
    { path: '作品A/Extra/番外2.md', name: '番外2', chars: 1, mtime: 0, category: 'extra' },
    { path: '作品A/Extra/番外3.md', name: '番外3', chars: 1, mtime: 0, category: 'extra' },
  ],
}))
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: h.push, replace: h.replace, back: vi.fn() }),
  usePathname: () => '/novels/作品A/x',
  useParams: () => ({ work: '作品A', chapter: 'x' }),
  useSearchParams: () => new URLSearchParams(h.search),
}))
vi.mock('swr', () => ({
  default: (key: unknown) => {
    if (Array.isArray(key) && key[0] === 'novel-chapters')
      return { data: { chapters: h.chapters }, isLoading: false }
    if (Array.isArray(key) && key[0] === 'novel-files')
      return { data: { files: h.files }, isLoading: false }
    return { data: undefined, isLoading: false }
  },
  mutate: vi.fn(),
}))
vi.mock('@/hooks/useProfile', () => ({ useProfile: () => ({ data: { role: 'admin' } }) }))
vi.mock('@/lib/api', () => ({
  api: { novels: { listChapters: vi.fn(), readFile: vi.fn(), listWorkFiles: vi.fn() } },
}))
vi.mock('@/components/novels/Reader', () => ({ Reader: () => <div data-testid="reader" /> }))
vi.mock('@/components/novels/Editor', () => ({ Editor: () => <div /> }))
vi.mock('@/components/novels/HistoryPanel', () => ({ HistoryPanel: () => <div /> }))
vi.mock('@/components/novels/FormatPanel', () => ({ FormatPanel: () => <div /> }))

import NovelChapterPage from '@/app/novels/[work]/[chapter]/page'
import { novelChapterHref } from '@/lib/novels'

const topNav = () => screen.getByTestId('chapter-nav-top')

beforeEach(() => {
  vi.clearAllMocks()
  h.search = ''
})

describe('chapter page top nav', () => {
  it('middle chapter: prev/next links and the jump select point at the neighbours', () => {
    h.search = 'path=' + encodeURIComponent('作品A/第02章.md')
    render(<NovelChapterPage />)
    const nav = within(topNav())
    expect(nav.getByRole('link', { name: 'novels.prevChapter' }).getAttribute('href')).toBe(
      novelChapterHref('作品A', '第01章', '作品A/第01章.md'),
    )
    expect(nav.getByRole('link', { name: 'novels.nextChapter' }).getAttribute('href')).toBe(
      novelChapterHref('作品A', '第03章', '作品A/第03章.md'),
    )
    const select = nav.getByRole('combobox', { name: 'novels.jumpToChapter' }) as HTMLSelectElement
    expect(select.value).toBe('作品A/第02章.md')
    expect(select.options).toHaveLength(3)
  })

  it('first chapter: no prev link in the top nav (aria-disabled placeholder), next present', () => {
    h.search = 'path=' + encodeURIComponent('作品A/第01章.md')
    render(<NovelChapterPage />)
    const nav = within(topNav())
    expect(nav.queryByRole('link', { name: 'novels.prevChapter' })).toBeNull()
    expect(topNav().querySelector('[aria-disabled="true"]')).not.toBeNull()
    expect(nav.getByRole('link', { name: 'novels.nextChapter' })).toBeInTheDocument()
  })

  it('changing the jump select pushes the chosen chapter href', () => {
    h.search = 'path=' + encodeURIComponent('作品A/第02章.md')
    render(<NovelChapterPage />)
    fireEvent.change(within(topNav()).getByRole('combobox', { name: 'novels.jumpToChapter' }), {
      target: { value: '作品A/第03章.md' },
    })
    expect(h.push).toHaveBeenCalledWith(novelChapterHref('作品A', '第03章', '作品A/第03章.md'))
  })

  it('cat=extra: neighbours come from the category file list and hrefs carry &cat=extra', () => {
    h.search = 'path=' + encodeURIComponent('作品A/Extra/番外2.md') + '&cat=extra'
    render(<NovelChapterPage />)
    const nav = within(topNav())
    const prev = nav.getByRole('link', { name: 'novels.prevChapter' }).getAttribute('href')
    const next = nav.getByRole('link', { name: 'novels.nextChapter' }).getAttribute('href')
    expect(prev).toBe(novelChapterHref('作品A', '番外1', '作品A/Extra/番外1.md', 'extra'))
    expect(next).toBe(novelChapterHref('作品A', '番外3', '作品A/Extra/番外3.md', 'extra'))
    expect(prev).toContain('&cat=extra')
    expect(next).toContain('&cat=extra')
  })

  it('the top nav is still present while view=history', () => {
    h.search = 'path=' + encodeURIComponent('作品A/第02章.md') + '&view=history'
    render(<NovelChapterPage />)
    expect(screen.getByTestId('chapter-nav-top')).toBeInTheDocument()
  })
})

describe('novelChapterHref category param', () => {
  it('3-arg output is unchanged', () => {
    expect(novelChapterHref('作品A', '第01章', '作品A/第01章.md')).toBe(
      `/novels/${encodeURIComponent('作品A')}/${encodeURIComponent('第01章')}?path=${encodeURIComponent('作品A/第01章.md')}`,
    )
  })
  it("'main' or undefined category adds nothing", () => {
    const base = novelChapterHref('w', 'c', 'w/c.md')
    expect(novelChapterHref('w', 'c', 'w/c.md', undefined)).toBe(base)
    expect(novelChapterHref('w', 'c', 'w/c.md', 'main')).toBe(base)
  })
  it("'extra' appends &cat=extra", () => {
    expect(novelChapterHref('w', 'c', 'w/c.md', 'extra')).toBe(
      novelChapterHref('w', 'c', 'w/c.md') + '&cat=extra',
    )
  })
})
