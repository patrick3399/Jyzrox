/**
 * Artist continuous reading — the reader route.
 *
 * 1. It hard-coded `sort: 'newest'`, so with another order selected on the
 *    artist page a clicked thumbnail opened a different image. The order now
 *    travels in the URL and applies to every page request.
 * 2. Data bug: Reader hides a page in its own `hiddenPages` set and never
 *    renumbers `images`, but the page filtered its lookup array after each hide.
 *    From the second hide on, any later page resolved to its neighbour.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen } from '@testing-library/react'

import ArtistReaderPage from '@/app/reader/artist/[artistId]/page'

const h = vi.hoisted(() => ({
  search: '',
  readerProps: null as null | {
    images: Array<{ id: number; page_num: number }>
    initialPage?: number
    onHideImage?: (pageNum: number) => Promise<void>
  },
  getArtistImages: vi.fn(),
  hideImage: vi.fn(),
  deleteImage: vi.fn(),
}))

vi.mock('next/navigation', () => ({
  useRouter: () => ({ back: vi.fn(), push: vi.fn(), replace: vi.fn() }),
  useParams: () => ({ artistId: 'pixiv%3A42' }),
  useSearchParams: () => new URLSearchParams(h.search),
}))

vi.mock('@/lib/i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/i18n')>()),
  t: (key: string) => key,
}))

vi.mock('@/components/Reader', () => ({
  default: (props: NonNullable<typeof h.readerProps>) => {
    h.readerProps = props
    return <div data-testid="reader" />
  },
}))

vi.mock('@/components/ErrorBoundary', () => ({
  ErrorBoundary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}))

vi.mock('@/components/Reader/ReaderFallbackScreen', () => ({
  ReaderFallbackScreen: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
}))

vi.mock('@/lib/api', () => ({
  api: {
    library: {
      getArtistImages: h.getArtistImages,
      hideImage: h.hideImage,
      deleteImage: h.deleteImage,
    },
  },
}))

/** Image n (1-based position in the artist order) has id 100 + n. Page numbers
 *  repeat across galleries, so they cannot identify an image. */
function artistImage(n: number) {
  return {
    id: 100 + n,
    gallery_id: n <= 3 ? 1 : 2,
    page_num: n <= 3 ? n : n - 3,
    file_path: `/media/cas/${n}.jpg`,
    thumb_path: null,
    media_type: 'image',
    gallery_title: `Gallery ${n <= 3 ? 1 : 2}`,
    gallery_source: 'pixiv',
    gallery_source_id: n <= 3 ? '1' : '2',
  }
}

function singlePage(count: number) {
  return {
    images: Array.from({ length: count }, (_, i) => artistImage(i + 1)),
    total: count,
    page: 0,
    has_next: false,
  }
}

async function renderReader() {
  render(<ArtistReaderPage />)
  await screen.findByTestId('reader')
}

/** What Reader does on "Exclude image": hand the page's page_num to the page. */
async function hide(pageNum: number) {
  await act(async () => {
    await h.readerProps?.onHideImage?.(pageNum)
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  h.search = ''
  h.readerProps = null
  h.getArtistImages.mockResolvedValue(singlePage(6))
  h.hideImage.mockResolvedValue({ status: 'ok', remaining_pages: 5 })
  h.deleteImage.mockResolvedValue({ status: 'ok', remaining_pages: 5 })
})

describe('artist reader order', () => {
  it('passes the sort and dir from the URL to every page request', async () => {
    h.search = 'sort=title&dir=desc&start=3'
    h.getArtistImages
      .mockResolvedValueOnce({ images: [artistImage(1)], total: 2, page: 0, has_next: true })
      .mockResolvedValueOnce({ images: [artistImage(2)], total: 2, page: 1, has_next: false })

    await renderReader()

    expect(h.getArtistImages.mock.calls.map((call) => call.slice(0, 2))).toEqual([
      ['pixiv:42', { page: 0, limit: 200, sort: 'title', dir: 'desc' }],
      ['pixiv:42', { page: 1, limit: 200, sort: 'title', dir: 'desc' }],
    ])
    expect(h.readerProps?.initialPage).toBe(3)
  })

  it.each([
    ['no order in the URL', '', 'posted_at', 'desc'],
    ['the removed newest sort in the URL', 'sort=newest', 'posted_at', 'desc'],
    ['unknown values in the URL', 'sort=bogus&dir=sideways', 'posted_at', 'desc'],
    ['a title sort with no dir', 'sort=title', 'title', 'asc'],
    ['a title sort with an invalid dir', 'sort=title&dir=nope', 'title', 'asc'],
    ['an added_at sort with an invalid dir', 'sort=added_at&dir=nope', 'added_at', 'desc'],
    ['only a valid dir in the URL', 'sort=nope&dir=asc', 'posted_at', 'asc'],
  ])('falls back to the defaults with %s', async (_label, search, sort, dir) => {
    h.search = search

    await renderReader()

    expect(h.getArtistImages.mock.calls[0][1]).toEqual({ page: 0, limit: 200, sort, dir })
  })
})

describe('artist reader hide', () => {
  it('hides the 2nd then the 4th image by id, not the neighbour of the 4th', async () => {
    await renderReader()
    const shown = h.readerProps?.images ?? []
    expect(shown.map((image) => image.page_num)).toEqual([1, 2, 3, 4, 5, 6])

    await hide(2)
    await hide(4)

    expect(h.hideImage.mock.calls.map((call) => call[0])).toEqual([102, 104])
    expect(h.deleteImage).not.toHaveBeenCalled()
  })

  it('still resolves the last page after earlier hides', async () => {
    await renderReader()

    await hide(1)
    await hide(2)
    await hide(6)

    expect(h.hideImage.mock.calls.map((call) => call[0])).toEqual([101, 102, 106])
  })

  it('rejects a failed hide and keeps every page resolving to the same image', async () => {
    await renderReader()
    h.hideImage.mockRejectedValueOnce(new Error('nope'))

    await expect(h.readerProps?.onHideImage?.(2)).rejects.toThrow('nope')
    await hide(2)
    await hide(3)

    expect(h.hideImage.mock.calls.map((call) => call[0])).toEqual([102, 102, 103])
  })

  it('rejects a page number that has no image instead of hiding anything', async () => {
    await renderReader()

    await expect(h.readerProps?.onHideImage?.(7)).rejects.toThrow()

    expect(h.hideImage).not.toHaveBeenCalled()
  })
})
