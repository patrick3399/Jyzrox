import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen } from '@testing-library/react'

// The bug this guards: on iOS (black-translucent status bar) the sticky chapter bar
// sticks at top: var(--sat), leaving the status-bar strip above it uncovered, so the
// chapter text scrolled through behind the clock. Once stuck it must paint a cover.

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

const nav = () => screen.getByTestId('chapter-nav-top')
const cover = () => screen.queryByTestId('chapter-nav-status-cover')

function stickTo(top: number) {
  const sentinel = screen.getByTestId('chapter-nav-sentinel')
  sentinel.getBoundingClientRect = () => ({ top }) as DOMRect
  act(() => {
    window.dispatchEvent(new Event('scroll'))
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  h.search = 'path=' + encodeURIComponent('作品A/第02章.md')
  vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
    cb(0)
    return 0
  })
})

describe('chapter nav status-bar cover', () => {
  it('paints no cover while the bar sits in its natural position (not stuck)', () => {
    render(<NovelChapterPage />)
    stickTo(40)
    expect(nav().hasAttribute('data-stuck')).toBe(false)
    expect(cover()).toBeNull()
  })

  it('covers the status-bar strip above the bar once scrolled past and stuck', () => {
    render(<NovelChapterPage />)
    stickTo(-200)
    expect(nav().getAttribute('data-stuck')).toBe('true')
    const el = cover()
    expect(el).not.toBeNull()
    // The cover lives inside the sticky bar, directly above it, sized to the safe area.
    expect(nav().contains(el)).toBe(true)
    expect(el?.className).toContain('bottom-full')
    expect(el?.className).toContain('h-[var(--sat)]')
    expect(el?.className).toContain('bg-vault-bg')
  })

  it('removes the cover again when scrolled back above the bar', () => {
    render(<NovelChapterPage />)
    stickTo(-200)
    expect(cover()).not.toBeNull()
    stickTo(40)
    expect(cover()).toBeNull()
  })
})
