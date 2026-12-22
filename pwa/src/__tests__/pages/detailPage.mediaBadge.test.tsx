/**
 * Gallery detail thumbnails are still frames, so a video or GIF page looked
 * exactly like an image. Those tiles now carry a media badge.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'
import type { Gallery } from '@/lib/types'

const h = vi.hoisted(() => ({
  gallery: null as unknown,
  images: [] as Array<Record<string, unknown>>,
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
vi.mock('swr', () => ({
  default: () => ({ data: undefined, error: undefined, isLoading: false, mutate: vi.fn() }),
  mutate: vi.fn(),
}))
vi.mock('@/hooks/useProfile', () => ({
  useProfile: () => ({ data: { username: 'u', role: 'member' } }),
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
            get: () => vi.fn().mockResolvedValue({ tags: [], items: [], images: [], excluded: [] }),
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

describe('gallery detail media badge', () => {
  beforeEach(() => {
    h.images = [
      { media_type: 'image', duration: null },
      { media_type: 'video', duration: 83 },
      { media_type: 'gif', duration: null },
    ].map((media, i) => ({
      id: i + 1,
      page_num: i + 1,
      thumb_path: `/media/thumbs/${i + 1}.webp`,
      ...media,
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

  it('marks only the video and GIF tiles', () => {
    render(<GalleryDetailPage />)

    expect(within(tileOf(2)).getByTestId('image-video-badge')).toHaveTextContent('1:23')
    expect(within(tileOf(3)).getByTestId('image-gif-badge')).toHaveTextContent('GIF')
    expect(within(tileOf(1)).queryByTestId(/image-(video|gif)-badge/)).not.toBeInTheDocument()
  })

  it('overlays the badge so it neither grows the fixed-height row nor takes taps', () => {
    render(<GalleryDetailPage />)

    const overlay = within(tileOf(2)).getByTestId('image-video-badge').parentElement
    expect(overlay).toHaveClass('absolute', 'pointer-events-none')
  })

  it('keeps the badge on a selected tile in select mode', async () => {
    render(<GalleryDetailPage />)

    fireEvent.click(await screen.findByRole('button', { name: 'Select' }))
    fireEvent.click(tileOf(2))

    expect(tileOf(2)).toHaveAttribute('aria-pressed', 'true')
    expect(within(tileOf(2)).getByTestId('image-video-badge')).toBeInTheDocument()
  })
})
