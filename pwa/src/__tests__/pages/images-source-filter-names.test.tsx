import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'

vi.mock('next/navigation', () => ({
  useRouter: () => ({ back: vi.fn(), push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(''),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/components/JustifiedGrid', () => ({ JustifiedGrid: () => null }))
vi.mock('@/components/AppImage', () => ({ AppImage: () => null }))
vi.mock('@/components/TimelineScrubber', () => ({ TimelineScrubber: () => null }))
vi.mock('@/components/Reader/ImageContextMenu', () => ({ ImageContextMenu: () => null }))
vi.mock('@/components/LazyDialogs', () => ({ LazySauceNaoModal: () => null }))
vi.mock('@/hooks/useImageBrowser', () => ({
  useImageBrowser: () => ({
    images: [],
    favoritedImageIds: new Set(),
    mutate: vi.fn(),
    isLoading: false,
    isLoadingMore: false,
    isReachingEnd: true,
    loadMore: vi.fn(),
  }),
}))
vi.mock('@/hooks/useTimeRange', () => ({
  useTimeRange: () => ({ minAt: null, maxAt: null }),
  useTimelinePercentiles: () => ({ percentiles: [] }),
}))
vi.mock('@/hooks/useGalleries', () => ({
  useLibrarySources: () => ({
    data: [
      { value: 'fanbox', count: 1 },
      { value: 'twitter', count: 1 },
      { value: 'local:link', count: 1 },
    ],
  }),
  useGalleryCategories: () => ({ data: undefined }),
}))
vi.mock('@/hooks/useThumbhash', () => ({ useThumbhash: () => new Map() }))
vi.mock('@/lib/api', () => ({ api: { library: { browseImages: vi.fn(), deleteImage: vi.fn() } } }))

class NoopResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}
vi.stubGlobal('ResizeObserver', NoopResizeObserver)

import ImageBrowserPage from '@/app/images/page'

describe('images page source filter', () => {
  it('names fanbox and twitter like the library filter instead of printing the raw key', () => {
    render(<ImageBrowserPage />)
    expect((screen.getByRole('option', { name: 'Fanbox' }) as HTMLOptionElement).value).toBe(
      'fanbox',
    )
    expect(screen.getByRole('option', { name: 'Twitter' })).toBeTruthy()
    expect(screen.getByRole('option', { name: 'External Folders' })).toBeTruthy()
    expect(screen.queryByRole('option', { name: 'fanbox' })).toBeNull()
  })
})
