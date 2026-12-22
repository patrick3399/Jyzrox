/** Suggested images carry a corner mark, and the More menu leads to the clean-up page. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { SWRConfig } from 'swr'
import type { Gallery } from '@/lib/types'

const h = vi.hoisted(() => ({
  gallery: null as unknown,
  images: [] as Array<Record<string, unknown>>,
  role: 'member',
  marked: [] as number[],
  imageIds: vi.fn(),
}))

vi.mock('next/navigation', () => ({
  useParams: () => ({ source: 'ehentai', sourceId: '123' }),
  useRouter: () => ({ push: vi.fn(), back: vi.fn(), replace: vi.fn() }),
}))
vi.mock('next/link', () => ({
  default: ({ children, href }: { children: React.ReactNode; href: string }) => (
    <a href={href}>{children}</a>
  ),
}))
vi.mock('@/hooks/useProfile', () => ({
  useProfile: () => ({ data: { username: 'u', role: h.role } }),
}))
vi.mock('@/hooks/useGalleries', () => ({
  useLibraryGallery: () => ({ data: h.gallery, isLoading: false, error: null, mutate: vi.fn() }),
  useInfiniteGalleryImages: () => ({
    data: { images: h.images, favorited_image_ids: [] },
    isLoading: false,
    isLoadingMore: false,
    isReachingEnd: true,
    loadMore: vi.fn(),
    mutate: vi.fn(),
  }),
  useUpdateGallery: () => ({ trigger: vi.fn(), isMutating: false }),
}))
vi.mock('@/hooks/useTagTranslations', () => ({ useTagTranslations: () => ({ data: undefined }) }))
vi.mock('@/hooks/useLinkGallerySync', () => ({ useLinkGallerySync: vi.fn() }))
vi.mock('@/hooks/useLongPress', () => ({ useLongPress: () => ({}) }))
vi.mock('@/lib/ws', () => ({
  useWsConnection: () => ({ connected: true }),
  useWsJobs: () => ({ lastJobUpdate: null }),
  useWsEvents: () => ({ lastEvent: null }),
}))
vi.mock('@/lib/api', () => ({
  api: new Proxy(
    {},
    {
      get: () =>
        new Proxy(
          {},
          {
            get: (_u, fn) =>
              fn === 'imageIds'
                ? h.imageIds
                : vi.fn().mockResolvedValue({ tags: [], items: [], images: [], excluded: [] }),
          },
        ),
    },
  ),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/components/library/GalleryTagSection', () => ({ GalleryTagSection: () => null }))
vi.mock('@/components/library/AddToCollectionMenu', () => ({ AddToCollectionMenu: () => null }))
vi.mock('@/components/AppImage', () => ({
  AppImage: ({ alt }: { alt: string }) => <img alt={alt} />,
}))
vi.mock('@/components/Reader/ImageContextMenu', () => ({ ImageContextMenu: () => null }))
vi.mock('@/components/SimilarImagesPanel', () => ({ SimilarImagesPanel: () => null }))
vi.mock('@/components/LazyDialogs', () => ({ LazySauceNaoModal: () => null }))
vi.mock('@/components/BackButton', () => ({ BackButton: () => null }))
vi.mock('@/components/RatingStars', () => ({ RatingStars: () => null }))
vi.mock('@/components/LoadingSpinner', () => ({ LoadingSpinner: () => null }))
vi.mock('@/components/VirtualGrid', () => ({
  VirtualGrid: ({
    items,
    renderItem,
  }: {
    items: unknown[]
    renderItem: (item: unknown, idx: number) => React.ReactNode
  }) => <div data-testid="thumb-grid">{items.map((item, i) => renderItem(item, i))}</div>,
}))

import GalleryDetailPage from '@/app/library/[source]/[sourceId]/page'

const tileOf = (page: number) =>
  within(screen.getByTestId('thumb-grid'))
    .getByRole('img', { name: `Page ${page}` })
    .closest('[role="button"]') as HTMLElement

const renderPage = () =>
  render(
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
      <GalleryDetailPage />
    </SWRConfig>,
  )
const openMore = () => fireEvent.click(screen.getByRole('button', { name: 'More actions' }))

describe('gallery detail clean-up marks', () => {
  beforeEach(() => {
    localStorage.clear()
    h.role = 'member'
    h.marked = [2]
    h.imageIds.mockReset().mockImplementation(async () => ({ image_ids: h.marked }))
    h.images = [1, 2, 3].map((id) => ({
      id,
      page_num: id,
      thumb_path: `/media/thumbs/${id}.webp`,
      media_type: 'image',
      duration: null,
    }))
    h.gallery = {
      id: 7,
      title: 'Gallery',
      source: 'ehentai',
      source_id: '123',
      pages: 3,
      download_status: 'complete',
      tags_array: [],
      added_at: '2026-10-07T00:00:00Z',
      category: 'Doujinshi',
    } as unknown as Gallery
  })

  it('marks only suggested tiles, without taking taps', async () => {
    renderPage()
    expect(await screen.findAllByTestId('cleanup-mark')).toHaveLength(1)
    expect(within(tileOf(2)).getByTestId('cleanup-mark')).toHaveClass(
      'absolute',
      'pointer-events-none',
    )
  })

  it('links from the More menu to the suggestions of this gallery', async () => {
    renderPage()
    await screen.findByTestId('cleanup-mark')
    openMore()
    const link = await screen.findByRole('link', { name: /Clean up/ })
    expect(link).toHaveAttribute('href', '/cleanup?gallery=7')
    expect(link).toHaveTextContent('1 image')
  })

  it('uses the sensitivity chosen on the clean-up page', async () => {
    localStorage.setItem('cleanup_min_score', '0.75')
    renderPage()
    await waitFor(() => expect(h.imageIds).toHaveBeenCalledWith(7, 0.75))
  })

  it('shows no menu entry when nothing is suggested', async () => {
    h.marked = []
    renderPage()
    await waitFor(() => expect(h.imageIds).toHaveBeenCalled())
    openMore()
    await screen.findByRole('dialog')
    expect(screen.queryByRole('link', { name: /Clean up/ })).not.toBeInTheDocument()
  })

  it('does not ask for viewers', async () => {
    h.role = 'viewer'
    renderPage()
    await screen.findByTestId('thumb-grid')
    expect(h.imageIds).not.toHaveBeenCalled()
  })
})
