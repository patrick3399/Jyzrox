/**
 * Artists page source filter — its options come from the library.
 *
 * The list used to be hardcoded to Pixiv / E-Hentai / Twitter, so artists from
 * every other site could not be filtered.
 */
import { fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const state = vi.hoisted(() => ({
  search: '',
  sources: undefined as { sources: string[] } | undefined,
  useInfiniteArtists: vi.fn(),
}))

vi.mock('next/navigation', () => {
  const router = { push: vi.fn(), replace: vi.fn() }
  return {
    useRouter: () => router,
    useSearchParams: () => new URLSearchParams(state.search),
  }
})
vi.mock('@/lib/i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/i18n')>()),
  t: (key: string) => key,
}))
vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => ({ locale: 'en' }) }))
vi.mock('@/hooks/useArtists', () => ({
  useArtistSources: () => ({ data: state.sources }),
  useInfiniteArtists: state.useInfiniteArtists,
}))
vi.mock('@/hooks/useFollowedArtists', () => ({
  useInfiniteFollowedArtists: () => ({ artists: [], total: 0 }),
  useCheckArtistUpdates: () => ({ trigger: vi.fn(), isMutating: false }),
}))
vi.mock('@/components/VirtualGrid', () => ({ VirtualGrid: () => null }))

import ArtistsPage from '@/app/artists/page'

const sourceSelect = () =>
  screen.getByRole<HTMLSelectElement>('combobox', { name: 'library.source' })
const options = () =>
  within(sourceSelect())
    .getAllByRole<HTMLOptionElement>('option')
    .map((o) => [o.value, o.textContent])

describe('Artists source filter', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    state.search = ''
    state.sources = undefined
    state.useInfiniteArtists.mockReturnValue({ artists: [], loadMore: vi.fn() })
  })

  it('offers exactly the sites the library has artists from, with their display names', () => {
    state.sources = { sources: ['fanbox', 'instagram', 'local', 'xiuren7'] }
    render(<ArtistsPage />)

    expect(options()).toEqual([
      ['', 'common.all'],
      ['fanbox', 'Fanbox'],
      ['instagram', 'Instagram'],
      ['local', 'library.local'],
      ['xiuren7', 'Xiuren7'],
    ])
  })

  it('filters the artists by the chosen site', () => {
    state.sources = { sources: ['fanbox'] }
    render(<ArtistsPage />)

    fireEvent.change(sourceSelect(), { target: { value: 'fanbox' } })

    expect(state.useInfiniteArtists).toHaveBeenLastCalledWith(
      expect.objectContaining({ source: 'fanbox' }),
    )
  })

  it.each([
    ['while the list is loading', undefined],
    ['when the library no longer has that site', { sources: ['pixiv'] }],
  ])('keeps the site from the URL selected %s', (_when, sources) => {
    state.search = 'source=weibo'
    state.sources = sources
    render(<ArtistsPage />)

    expect(sourceSelect().value).toBe('weibo')
    expect(sourceSelect().selectedOptions[0].textContent).toBe('Weibo')
  })
})
