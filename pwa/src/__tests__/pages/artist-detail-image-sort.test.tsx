/**
 * Artist page — the shared order controls (galleries grid, images grid, reader).
 *
 * The page offered newest/oldest and opened the reader without any order, while
 * the reader loaded its own hard-coded one, so a clicked thumbnail could open a
 * different image. The order is also remembered in localStorage.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useEffect } from 'react'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { hydrateRoot } from 'react-dom/client'
import { renderToString } from 'react-dom/server'

import ArtistDetailPage from '@/app/artists/[artistId]/page'

const STORAGE_KEY = 'artist_images_order'

const h = vi.hoisted(() => ({
  push: vi.fn(),
  useArtistImages: vi.fn(),
  useInfiniteLibraryGalleries: vi.fn(),
  gridMounts: vi.fn(),
}))

vi.mock('next/navigation', () => ({
  useRouter: () => ({ back: vi.fn(), push: h.push, replace: vi.fn() }),
  useParams: () => ({ artistId: 'pixiv%3A42' }),
}))

vi.mock('@/lib/i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/i18n')>()),
  t: (key: string) => key,
}))

vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => undefined }))
vi.mock('@/components/BackButton', () => ({ BackButton: () => null }))
vi.mock('@/components/VirtualGrid', () => ({
  VirtualGrid: function VirtualGridStub() {
    useEffect(() => {
      h.gridMounts()
    }, [])
    return <div data-testid="gallery-grid" />
  },
}))
vi.mock('@/components/AppImage', () => ({ AppImage: () => null }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

vi.mock('@/hooks/useArtists', () => ({
  useArtistSummary: () => ({ data: undefined, isLoading: false }),
  useArtistImages: h.useArtistImages,
}))
vi.mock('@/hooks/useGalleries', () => ({
  useInfiniteLibraryGalleries: h.useInfiniteLibraryGalleries,
}))
vi.mock('@/hooks/useFollowedArtists', () => ({
  useFollowedArtists: () => ({ data: undefined }),
  useFollowArtist: () => ({ trigger: vi.fn(), isMutating: false }),
  useUnfollowArtist: () => ({ trigger: vi.fn(), isMutating: false }),
  usePatchFollow: () => ({ trigger: vi.fn() }),
}))

const imagesResponse = {
  images: [1, 2, 3].map((n) => ({
    id: n,
    gallery_id: 1,
    page_num: n,
    thumb_path: null,
    filename: `${n}.jpg`,
    gallery_title: `Gallery ${n}`,
    gallery_source: 'pixiv',
    gallery_source_id: '1',
  })),
  total: 100,
  page: 0,
  has_next: true,
}

const galleriesResponse = {
  galleries: [1, 2, 3].map((n) => ({
    id: n,
    source: 'pixiv',
    source_id: String(n),
    title: `Gallery ${n}`,
    pages: n,
    cover_thumb: null,
  })),
  isLoading: false,
  isLoadingMore: false,
  isReachingEnd: true,
  loadMore: vi.fn(),
}

const lastParams = () => h.useArtistImages.mock.calls.at(-1)?.[1]
const lastGalleryParams = () => h.useInfiniteLibraryGalleries.mock.calls.at(-1)?.[0]

const pressKey = (key: string, target: Element | Window = document.body) =>
  fireEvent.keyDown(target, { key })

const sortSelect = () => screen.getByRole('combobox') as HTMLSelectElement
const directionButton = () => screen.getByRole('button', { name: 'library.sortDirection' })

function openImagesTab() {
  fireEvent.click(screen.getByRole('button', { name: 'artists.viewImages' }))
}

function renderImagesTab() {
  const view = render(<ArtistDetailPage />)
  openImagesTab()
  return view
}

function goToSecondImagePage() {
  fireEvent.click(screen.getByText('2', { selector: 'button' }))
  expect(lastParams()).toMatchObject({ page: 1 })
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  h.useInfiniteLibraryGalleries.mockReturnValue(galleriesResponse)
  h.useArtistImages.mockReturnValue({
    data: imagesResponse,
    isLoading: false,
    isValidating: false,
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('artist order controls', () => {
  it('offers posted date, title and date added, defaulting to posted date newest first', () => {
    renderImagesTab()

    expect(Array.from(sortSelect().options, (o) => [o.value, o.textContent])).toEqual([
      ['posted_at', 'artists.sortPostedDate'],
      ['title', 'artists.sortTitle'],
      ['added_at', 'artists.sortDateAdded'],
    ])
    expect(sortSelect().value).toBe('posted_at')
    expect(directionButton()).toHaveTextContent('↓')
    expect(directionButton()).toHaveAttribute('title', 'library.sortDescending')
    expect(lastParams()).toEqual({ page: 0, limit: 40, sort: 'posted_at', dir: 'desc' })
  })

  it('is shown on the default galleries tab and orders that grid by default', () => {
    render(<ArtistDetailPage />)

    expect(screen.getByTestId('gallery-grid')).toBeInTheDocument()
    expect(sortSelect().value).toBe('posted_at')
    expect(directionButton()).toHaveTextContent('↓')
    expect(lastGalleryParams()).toEqual({
      artist: 'pixiv:42',
      limit: 48,
      sort: 'posted_at',
      dir: 'desc',
    })
  })

  it('sits on the same row as the tab switcher', () => {
    render(<ArtistDetailPage />)

    const tab = screen.getByRole('button', { name: 'artists.viewImages' })
    const row = tab.parentElement?.parentElement

    expect(row).toContainElement(sortSelect())
    expect(row).toContainElement(directionButton())
    expect(row).toHaveClass('flex', 'flex-wrap')
  })

  it('renders a single control after switching tabs', () => {
    renderImagesTab()

    expect(screen.getAllByRole('combobox')).toHaveLength(1)
    expect(screen.getAllByRole('button', { name: 'library.sortDirection' })).toHaveLength(1)
  })

  it('requests the galleries again in the order chosen on the galleries tab', () => {
    render(<ArtistDetailPage />)

    fireEvent.change(sortSelect(), { target: { value: 'title' } })

    expect(lastGalleryParams()).toMatchObject({ sort: 'title', dir: 'asc' })

    fireEvent.click(directionButton())

    expect(lastGalleryParams()).toMatchObject({ sort: 'title', dir: 'desc' })
  })

  it.each([
    ['title', 'asc'],
    ['added_at', 'desc'],
    ['posted_at', 'desc'],
  ])('resets the direction to the default of %s when the sort changes', (sort, dir) => {
    renderImagesTab()
    fireEvent.change(sortSelect(), { target: { value: sort === 'title' ? 'added_at' : 'title' } })
    // Leave the previous sort on the opposite of the new sort's default.
    if (lastParams().dir === dir) fireEvent.click(directionButton())

    fireEvent.change(sortSelect(), { target: { value: sort } })

    expect(lastParams()).toMatchObject({ sort, dir })
    expect(lastGalleryParams()).toMatchObject({ sort, dir })
  })

  it('returns to the first image page when the sort changes', () => {
    renderImagesTab()
    goToSecondImagePage()

    fireEvent.change(sortSelect(), { target: { value: 'title' } })

    expect(lastParams()).toEqual({ page: 0, limit: 40, sort: 'title', dir: 'asc' })
  })

  it('returns to the first image page when the order is changed from the galleries tab', () => {
    renderImagesTab()
    goToSecondImagePage()
    fireEvent.click(screen.getByRole('button', { name: 'artists.viewGalleries' }))

    fireEvent.click(directionButton())
    openImagesTab()

    expect(lastParams()).toMatchObject({ page: 0, dir: 'asc' })
  })

  it('toggles the direction and returns to the first image page', () => {
    renderImagesTab()
    goToSecondImagePage()

    fireEvent.click(directionButton())

    expect(lastParams()).toEqual({ page: 0, limit: 40, sort: 'posted_at', dir: 'asc' })
    expect(directionButton()).toHaveTextContent('↑')
    expect(directionButton()).toHaveAttribute('title', 'library.sortAscending')

    fireEvent.click(directionButton())

    expect(lastParams()).toMatchObject({ dir: 'desc' })
  })

  it('mounts a fresh grid for a new order, so its load-more gate starts open', () => {
    // VirtualGrid fires onLoadMore once per item count. A cached order with the
    // same count would otherwise inherit the closed gate and never load more.
    render(<ArtistDetailPage />)
    expect(h.gridMounts).toHaveBeenCalledTimes(1)

    fireEvent.click(directionButton())

    expect(h.gridMounts).toHaveBeenCalledTimes(2)
  })
})

describe('artist galleries keyboard focus', () => {
  it('opens the focused gallery with Enter', () => {
    render(<ArtistDetailPage />)
    pressKey('ArrowRight')
    pressKey('ArrowRight')

    pressKey('Enter')

    expect(h.push).toHaveBeenCalledWith('/library/pixiv/2')
  })

  it.each([
    ['the sort', () => fireEvent.change(sortSelect(), { target: { value: 'title' } })],
    ['the direction', () => fireEvent.click(directionButton())],
  ])('drops the focused position after changing %s', (_label, changeOrder) => {
    render(<ArtistDetailPage />)
    pressKey('ArrowRight')
    pressKey('ArrowRight')

    changeOrder()
    pressKey('Enter')

    expect(h.push).not.toHaveBeenCalled()
  })

  it('does not open a gallery when Enter is pressed on the order controls', () => {
    render(<ArtistDetailPage />)
    pressKey('ArrowRight')

    pressKey('Enter', directionButton())
    pressKey('Enter', sortSelect())

    expect(h.push).not.toHaveBeenCalled()
  })

  it.each(['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'])(
    'leaves %s on the sort select to the browser',
    (key) => {
      render(<ArtistDetailPage />)

      // fireEvent returns false when something called preventDefault.
      expect(pressKey(key, sortSelect())).toBe(true)
    },
  )
})

describe('artist page reader links', () => {
  it('Read all carries the default order', () => {
    render(<ArtistDetailPage />)

    fireEvent.click(screen.getByRole('button', { name: 'artists.readAll' }))

    expect(h.push).toHaveBeenCalledWith('/reader/artist/pixiv%3A42?sort=posted_at&dir=desc')
  })

  it('Read all from the galleries tab carries the selected order', () => {
    render(<ArtistDetailPage />)
    fireEvent.change(sortSelect(), { target: { value: 'title' } })
    fireEvent.click(directionButton())

    fireEvent.click(screen.getByRole('button', { name: 'artists.readAll' }))

    expect(h.push).toHaveBeenCalledWith('/reader/artist/pixiv%3A42?sort=title&dir=desc')
  })

  it('a thumbnail carries the same order plus its position across image pages', () => {
    renderImagesTab()
    fireEvent.change(sortSelect(), { target: { value: 'added_at' } })
    fireEvent.click(directionButton())
    goToSecondImagePage()

    fireEvent.click(screen.getAllByTitle('artists.fromGallery')[2])

    expect(h.push).toHaveBeenCalledWith('/reader/artist/pixiv%3A42?sort=added_at&dir=asc&start=43')
  })
})

describe('artist images order persistence', () => {
  it('remembers the chosen order across visits', () => {
    const first = renderImagesTab()
    fireEvent.change(sortSelect(), { target: { value: 'title' } })
    fireEvent.click(directionButton())
    first.unmount()

    renderImagesTab()

    expect(sortSelect().value).toBe('title')
    expect(directionButton()).toHaveTextContent('↓')
    expect(lastParams()).toMatchObject({ sort: 'title', dir: 'desc' })
    expect(lastGalleryParams()).toMatchObject({ sort: 'title', dir: 'desc' })
  })

  it.each([
    ['title', 'asc'],
    ['added_at', 'desc'],
    ['posted_at', 'desc'],
  ])('uses the default direction of a stored %s sort whose dir is invalid', (sort, dir) => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ sort, dir: 'sideways' }))

    render(<ArtistDetailPage />)

    expect(lastGalleryParams()).toMatchObject({ sort, dir })
  })

  it.each([
    ['unparsable text', 'not json'],
    ['a JSON null', 'null'],
    ['a bare string', '"title"'],
    ['unknown values', JSON.stringify({ sort: 'newest', dir: 'sideways' })],
  ])('ignores a stored value holding %s', (_label, stored) => {
    localStorage.setItem(STORAGE_KEY, stored)

    renderImagesTab()

    expect(sortSelect().value).toBe('posted_at')
    expect(lastParams()).toMatchObject({ sort: 'posted_at', dir: 'desc' })
  })

  it('still works when reading and writing localStorage both throw', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('SecurityError')
    })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('QuotaExceededError')
    })

    renderImagesTab()
    fireEvent.change(sortSelect(), { target: { value: 'title' } })
    fireEvent.click(directionButton())

    expect(sortSelect().value).toBe('title')
    expect(lastParams()).toMatchObject({ sort: 'title', dir: 'desc' })
  })

  it('hydrates the server HTML without a mismatch, then applies the stored order', async () => {
    const serverHtml = renderToString(<ArtistDetailPage />)
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ sort: 'title', dir: 'desc' }))
    const container = document.createElement('div')
    container.innerHTML = serverHtml
    document.body.appendChild(container)
    const recoverableErrors: unknown[] = []
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {})
    h.useArtistImages.mockClear()

    let root: ReturnType<typeof hydrateRoot> | undefined
    await act(async () => {
      root = hydrateRoot(container, <ArtistDetailPage />, {
        onRecoverableError: (error) => recoverableErrors.push(error),
      })
    })

    // The hydration pass must match the server, which cannot see localStorage.
    expect(h.useArtistImages.mock.calls[0][1]).toMatchObject({ sort: 'posted_at', dir: 'desc' })
    expect(lastParams()).toMatchObject({ sort: 'title', dir: 'desc' })
    expect(recoverableErrors).toEqual([])
    expect(consoleError).not.toHaveBeenCalled()

    act(() => root?.unmount())
    container.remove()
  })
})
