import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'

vi.mock('@/lib/i18n', () => ({
  t: (key: string, vars?: Record<string, string | number>) =>
    vars ? `${key} ${Object.values(vars).join(' ')}` : key,
}))
vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => 'en' }))
vi.mock('@/components/LoadingSpinner', () => ({
  LoadingSpinner: () => <span data-testid="spin" />,
}))
const nav = vi.hoisted(() => ({ search: '', replace: vi.fn() }))
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: nav.replace }),
  usePathname: () => '/novels/notes',
  useSearchParams: () => new URLSearchParams(nav.search),
}))

const h = vi.hoisted(() => ({
  keys: [] as unknown[],
  data: {
    notes: [
      {
        path: '作品A/Setting/角色-張三.md',
        title: '張三',
        note_type: 'character',
        frontmatter: {},
      },
    ],
  },
}))

vi.mock('swr', () => ({
  default: (key: unknown) => {
    h.keys.push(key)
    return { data: h.data, isLoading: false }
  },
}))

import NovelNotesPage from '@/app/novels/notes/page'

describe('NovelNotesPage', () => {
  beforeEach(() => {
    h.keys.length = 0
    nav.search = ''
    nav.replace.mockClear()
  })

  it('lists each note by its file name, with the work and heading below', () => {
    render(<NovelNotesPage />)
    expect(screen.getByText('角色-張三')).toBeTruthy()
    expect(screen.getByText('作品A · 張三')).toBeTruthy()
  })

  it('the event type in the URL requests the story_order sort (plot timeline)', () => {
    nav.search = 'type=event'
    render(<NovelNotesPage />)
    const last = h.keys[h.keys.length - 1] as unknown[]
    expect(last).toContain('event')
    expect(last).toContain('story_order')
  })

  it('selecting the event type writes it to the URL', () => {
    render(<NovelNotesPage />)
    fireEvent.change(screen.getByLabelText('novels.filterByType'), { target: { value: 'event' } })
    expect(nav.replace).toHaveBeenCalledWith('/novels/notes?type=event')
  })
})
