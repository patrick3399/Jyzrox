/**
 * Library gallery detail page — header actions and role gating.
 *
 * Every write the header offers (favorite, rating, read later, category,
 * title, share, access, versions, merge, delete, update/repair, image
 * select) is `require_role("member")` on the backend, but the page used to
 * render all of them for viewers, who then got a 403 on tap. The low-use
 * actions also moved out of the header into a "More" sheet so the header
 * stays short on phones.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, within, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import type { Gallery } from '@/lib/types'

const h = vi.hoisted(() => ({
  gallery: null as unknown,
  role: undefined as string | undefined,
  ratingProps: [] as Array<{ readonly?: boolean }>,
  back: vi.fn(),
  push: vi.fn(),
  trigger: vi.fn(),
  mutateGallery: vi.fn(),
  createShare: vi.fn(),
}))

vi.mock('next/navigation', () => ({
  useParams: () => ({ source: 'ehentai', sourceId: '123' }),
  useRouter: () => ({ push: h.push, back: h.back, replace: vi.fn() }),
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
  useProfile: () => ({ data: h.role ? { username: 'u', role: h.role } : undefined }),
}))
vi.mock('@/hooks/useGalleries', () => ({
  useLibraryGallery: () => ({
    data: h.gallery,
    isLoading: false,
    error: null,
    mutate: h.mutateGallery,
  }),
  useInfiniteGalleryImages: () => ({
    data: {
      images: [{ id: 1, page_num: 1, thumb_path: '/t/1.webp', file_path: '/f/1.webp' }],
      favorited_image_ids: [],
    },
    isLoading: false,
    isLoadingMore: false,
    isReachingEnd: true,
    loadMore: vi.fn(),
    mutate: vi.fn(),
  }),
  useUpdateGallery: () => ({ trigger: h.trigger, isMutating: false }),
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
            get: (_target, prop) =>
              prop === 'createShare'
                ? h.createShare
                : vi.fn().mockResolvedValue({ tags: [], items: [], images: [], excluded: [] }),
          },
        ),
    },
  ),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/components/library/GalleryTagSection', () => ({ GalleryTagSection: () => null }))
vi.mock('@/components/library/AddToCollectionMenu', () => ({
  AddToCollectionMenu: () => <button type="button">Add to Collection</button>,
}))
vi.mock('@/components/AppImage', () => ({ AppImage: () => null }))
vi.mock('@/components/Reader/ImageContextMenu', () => ({ ImageContextMenu: () => null }))
vi.mock('@/components/SimilarImagesPanel', () => ({ SimilarImagesPanel: () => null }))
vi.mock('@/components/LazyDialogs', () => ({ LazySauceNaoModal: () => null }))
vi.mock('@/components/BackButton', () => ({ BackButton: () => null }))
vi.mock('@/components/RatingStars', () => ({
  RatingStars: (props: { readonly?: boolean }) => {
    h.ratingProps.push(props)
    return null
  },
}))
vi.mock('@/components/LoadingSpinner', () => ({ LoadingSpinner: () => null }))
vi.mock('@/components/VirtualGrid', () => ({ VirtualGrid: () => null }))

import GalleryDetailPage from '@/app/library/[source]/[sourceId]/page'

const MEMBER_ONLY_SHEET_ITEMS = ['Share', 'Manage access', 'Versions', 'Delete Gallery']

function openMoreSheet() {
  fireEvent.click(screen.getByRole('button', { name: 'More actions' }))
  return screen.getByRole('dialog', { name: 'More actions' })
}

describe('gallery detail page header actions', () => {
  beforeEach(() => {
    h.role = undefined
    h.ratingProps = []
    h.back.mockClear()
    h.push.mockClear()
    h.mutateGallery.mockReset()
    h.trigger.mockReset()
    h.gallery = {
      id: 7,
      title: 'Gallery',
      source: 'ehentai',
      source_id: '123',
      source_url: 'https://e-hentai.org/g/123/abcdef0123/',
      pages: 3,
      download_status: 'partial',
      tags_array: [],
      added_at: '2026-10-07T00:00:00Z',
      category: 'Doujinshi',
    } as unknown as Gallery
  })

  it('keeps low-use actions out of the header until the More sheet is opened for a member', () => {
    h.role = 'member'
    render(<GalleryDetailPage />)

    for (const label of MEMBER_ONLY_SHEET_ITEMS) {
      expect(screen.queryByText(label)).not.toBeInTheDocument()
    }

    const sheet = openMoreSheet()
    for (const label of MEMBER_ONLY_SHEET_ITEMS) {
      expect(within(sheet).getByText(label)).toBeInTheDocument()
    }
    expect(within(sheet).getByText('View Source')).toBeInTheDocument()
    // The legacy gallery Merge action was removed in favour of the Explorer merge flow.
    expect(within(sheet).queryByText('Merge')).not.toBeInTheDocument()
    expect(screen.queryByText('Merge')).not.toBeInTheDocument()
  })

  it('shows member write controls in the header for a member', () => {
    h.role = 'member'
    render(<GalleryDetailPage />)

    expect(screen.getByRole('button', { name: 'Favorite' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Read Later' })).toBeInTheDocument()
    expect(screen.getByRole('combobox')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Select' })).toBeInTheDocument()
    expect(h.ratingProps.at(-1)?.readonly).toBe(false)
  })

  it('hides member-only actions from the More sheet when the profile role is viewer', () => {
    h.role = 'viewer'
    render(<GalleryDetailPage />)

    const sheet = openMoreSheet()
    expect(within(sheet).getByText('View Source')).toBeInTheDocument()
    for (const label of MEMBER_ONLY_SHEET_ITEMS) {
      expect(within(sheet).queryByText(label)).not.toBeInTheDocument()
    }
  })

  it('hides header write controls and makes rating read-only when the profile role is viewer', () => {
    h.role = 'viewer'
    render(<GalleryDetailPage />)

    expect(screen.queryByRole('button', { name: 'Favorite' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Read Later' })).not.toBeInTheDocument()
    // Category is shown as text, not as an editable select.
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
    expect(screen.getByText('Doujinshi')).toBeInTheDocument()
    // Partial download would offer "Repair now", which enqueues a member-only download.
    expect(screen.queryByRole('button', { name: 'Repair' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Select' })).not.toBeInTheDocument()
    expect(h.ratingProps.at(-1)?.readonly).toBe(true)
    // Collections are per-user and open to viewers.
    expect(screen.getByRole('button', { name: 'Add to Collection' })).toBeInTheDocument()
  })

  it('treats a not-yet-loaded profile as read-only instead of flashing write actions', () => {
    h.role = undefined
    render(<GalleryDetailPage />)

    expect(screen.queryByRole('button', { name: 'Favorite' })).not.toBeInTheDocument()
    const sheet = openMoreSheet()
    expect(within(sheet).queryByText('Delete Gallery')).not.toBeInTheDocument()
  })

  it('uses the same heart as the library cards for the favorite button', () => {
    h.role = 'member'
    render(<GalleryDetailPage />)

    const favorite = screen.getByRole('button', { name: 'Favorite' })
    expect(favorite.querySelector('svg')).toHaveClass('lucide-heart')
    expect(favorite.textContent).not.toMatch(/[★☆]/)
  })

  it('keeps pages and category outside the phone More info toggle while it is closed', () => {
    h.role = 'member'
    render(<GalleryDetailPage />)

    // jsdom applies no CSS, so visibility is asserted on the toggling class.
    const pages = screen.getByText('Pages:').parentElement
    const category = screen.getByRole('combobox').parentElement
    const source = screen.getByText('Source:').parentElement
    expect(pages).not.toHaveClass('hidden')
    expect(category).not.toHaveClass('hidden')
    expect(source).toHaveClass('hidden')

    fireEvent.click(screen.getByRole('button', { name: 'More info' }))
    expect(screen.getByText('Source:').parentElement).not.toHaveClass('hidden')
  })

  it('closes the More sheet on Escape without also navigating back', () => {
    h.role = 'member'
    render(<GalleryDetailPage />)

    openMoreSheet()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('dialog', { name: 'More actions' })).not.toBeInTheDocument()
    // The page binds Escape to "go back"; the sheet must swallow it.
    expect(h.back).not.toHaveBeenCalled()
    expect(h.push).not.toHaveBeenCalled()

    // With the sheet closed, Escape navigates away again.
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(h.back.mock.calls.length + h.push.mock.calls.length).toBe(1)
  })

  // PATCH returns the bare row (no media_stats, null cover_thumb). The page used
  // to write it into the detail cache, which hid the size line after an edit.
  it('category_change_leaves_the_detail_cache_write_to_useUpdateGallery', async () => {
    h.role = 'member'
    h.trigger.mockResolvedValue({ ...(h.gallery as Gallery), category: '', cover_thumb: null })
    render(<GalleryDetailPage />)

    fireEvent.change(screen.getByRole('combobox'), { target: { value: '' } })

    await waitFor(() => expect(h.trigger).toHaveBeenCalledWith({ category: '' }))
    await Promise.resolve()
    expect(h.mutateGallery.mock.calls.filter((args) => args.length > 0)).toEqual([])
  })

  it('read_later_toggle_goes_through_useUpdateGallery_instead_of_overwriting_the_cache', async () => {
    h.role = 'member'
    h.trigger.mockResolvedValue({ ...(h.gallery as Gallery), in_reading_list: true })
    render(<GalleryDetailPage />)

    fireEvent.click(screen.getByRole('button', { name: 'Read Later' }))

    await waitFor(() => expect(h.trigger).toHaveBeenCalledWith({ in_reading_list: true }))
    await Promise.resolve()
    expect(h.mutateGallery.mock.calls.filter((args) => args.length > 0)).toEqual([])
  })
})

// Regression: Share awaited the share-link API before writing the URL to the
// clipboard. On iOS the tap was over by then, WebKit rejected the write, and
// the link was created but never reached the user.
describe('gallery detail page share link copy', () => {
  class FakeClipboardItem {
    constructor(readonly items: Record<string, Blob | Promise<Blob>>) {}
    get types() {
      return Object.keys(this.items)
    }
  }
  const write = vi.fn()

  beforeEach(() => {
    h.role = 'member'
    h.createShare.mockReset()
    write.mockReset()
    vi.mocked(toast.success).mockClear()
    vi.mocked(toast.error).mockClear()
    vi.stubGlobal('ClipboardItem', FakeClipboardItem)
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { write, writeText: vi.fn() },
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  function tapShare() {
    const sheet = openMoreSheet()
    fireEvent.click(within(sheet).getByText('Share'))
  }

  it('share_starts_clipboard_write_inside_the_tap_before_the_share_api_answers', async () => {
    let answer!: (value: { url: string }) => void
    h.createShare.mockReturnValue(new Promise((resolve) => (answer = resolve)))
    write.mockImplementation(async (items: FakeClipboardItem[]) => {
      await Promise.all(items.flatMap((item) => Object.values(item.items)))
    })
    render(<GalleryDetailPage />)

    tapShare()

    expect(h.createShare).toHaveBeenCalledWith(7, 168, true)
    expect(write).toHaveBeenCalledTimes(1)
    const [items] = write.mock.calls[0] as [FakeClipboardItem[]]
    expect(items[0].types).toEqual(['text/plain'])

    answer({ url: '/s/abc' })
    await waitFor(() => expect(toast.success).toHaveBeenCalled())
    const blob = await items[0].items['text/plain']
    expect(await blob.text()).toBe(`${window.location.origin}/s/abc`)
  })

  it('share_offers_the_link_for_manual_copy_when_the_clipboard_write_fails', async () => {
    h.createShare.mockResolvedValue({ url: '/s/abc' })
    write.mockRejectedValue(new DOMException('not allowed', 'NotAllowedError'))
    const prompt = vi.spyOn(window, 'prompt').mockReturnValue(null)
    render(<GalleryDetailPage />)

    tapShare()

    await waitFor(() => expect(prompt).toHaveBeenCalled())
    expect(prompt.mock.calls[0][1]).toBe(`${window.location.origin}/s/abc`)
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('share_reports_the_api_error_when_the_link_cannot_be_created', async () => {
    h.createShare.mockRejectedValue(new Error('forbidden'))
    write.mockRejectedValue(new DOMException('not allowed', 'NotAllowedError'))
    const prompt = vi.spyOn(window, 'prompt').mockReturnValue(null)
    render(<GalleryDetailPage />)

    tapShare()

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('forbidden'))
    expect(prompt).not.toHaveBeenCalled()
  })
})
