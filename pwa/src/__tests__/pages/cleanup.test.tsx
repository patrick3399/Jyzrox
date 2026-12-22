import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { SWRConfig } from 'swr'

import { api } from '@/lib/api'
import CleanupPage from '@/app/cleanup/page'

const router = { push: vi.fn(), replace: vi.fn(), back: vi.fn() }
let query = ''
let role = 'member'

vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => ({ locale: 'en' }) }))
vi.mock('next/navigation', () => ({
  useRouter: () => router,
  usePathname: () => '/cleanup',
  useSearchParams: () => new URLSearchParams(query),
}))
vi.mock('@/hooks/useProfile', () => ({
  useProfile: () => ({ data: { role }, isLoading: false }),
}))
vi.mock('@/lib/api', () => ({
  api: {
    cleanup: {
      summary: vi.fn(),
      galleries: vi.fn(),
      images: vi.fn(),
      decide: vi.fn(),
      undo: vi.fn(),
      hideSuggested: vi.fn(),
      hidden: vi.fn(),
    },
    explorer: { purgeImages: vi.fn() },
  },
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const { toast } = await import('sonner')

const gallery = { source: 'twitter', source_id: 'user:a/b', title: 'Gallery 7' }
const galleryUrl = '/library/twitter/user%3Aa%2Fb'

const image = (id: number) => ({
  image_id: id,
  page_num: id,
  media_type: 'image',
  width: 100,
  height: 100,
  score: 0.95,
  reason: null,
  thumb_path: null,
  thumb_srcset: null,
  file_path: null,
})

const hiddenGallery = (id: number) => ({
  gallery_id: id,
  source: 'twitter',
  source_id: `s${id}`,
  title: `Gallery ${id}`,
  count: 2,
  reclaimable_bytes: 1024,
})

const purgeResult = { purged: 2, reclaim_bytes: 1024 } as never

function renderPage() {
  return render(
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
      <CleanupPage />
    </SWRConfig>,
  )
}

const decideButton = (hide: number, keep: number) =>
  screen.findByRole('button', { name: `Hide ${hide}, keep ${keep}` })
const tile = (page: number) => screen.getByRole('button', { name: `Image ${page}: hide` })

beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  query = ''
  role = 'member'
  window.scrollTo = vi.fn()
  vi.mocked(api.cleanup.summary).mockResolvedValue({
    suggested_images: 3,
    suggested_galleries: 1,
    hidden_images: 6,
    hidden_reclaimable_bytes: 3072,
    as_of: 'T0',
  })
  vi.mocked(api.cleanup.galleries).mockResolvedValue({ total: 0, items: [] })
  vi.mocked(api.cleanup.undo).mockResolvedValue({ restored: 0, unkept: 0, remaining_pages: 0 })
})

afterEach(() => vi.restoreAllMocks())

describe('clean-up page: suggestions', () => {
  beforeEach(() => {
    query = 'gallery=7'
    vi.mocked(api.cleanup.images).mockResolvedValue({
      gallery,
      total: 3,
      items: [image(1), image(2), image(3)],
    })
  })

  it('selects every proposal by default and sends nothing on its own', async () => {
    renderPage()
    await decideButton(3, 0)
    for (const page of [1, 2, 3]) expect(tile(page)).toHaveAttribute('aria-pressed', 'true')
    expect(api.cleanup.images).toHaveBeenCalledWith(7, { min_score: 0.9, limit: 200 })
    expect(api.cleanup.decide).not.toHaveBeenCalled()
  })

  it('moves a tapped image from hide_ids to keep_ids', async () => {
    vi.mocked(api.cleanup.decide).mockResolvedValue({
      hidden_ids: [1, 3],
      kept_ids: [2],
      remaining_pages: 1,
    })
    renderPage()
    await decideButton(3, 0)
    fireEvent.click(tile(2))
    expect(tile(2)).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(await decideButton(2, 1))
    await waitFor(() =>
      expect(api.cleanup.decide).toHaveBeenCalledWith(7, { hide_ids: [1, 3], keep_ids: [2] }),
    )
  })

  it('opening the full image does not change the choice', async () => {
    renderPage()
    await decideButton(3, 0)
    fireEvent.click(screen.getByRole('button', { name: 'View image 2 in full' }))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(screen.getByText('Score 95%')).toBeInTheDocument()
    expect(document.querySelector('[data-image-id="2"]')).toHaveAttribute('data-state', 'hide')
  })

  it('undo sends exactly the ids the server returned', async () => {
    vi.mocked(api.cleanup.decide).mockResolvedValue({
      hidden_ids: [1],
      kept_ids: [2],
      remaining_pages: 1,
    })
    renderPage()
    await decideButton(3, 0)
    fireEvent.click(tile(2))
    fireEvent.click(await decideButton(2, 1))
    await waitFor(() => expect(toast.success).toHaveBeenCalled())
    const options = vi.mocked(toast.success).mock.calls[0][1] as unknown as {
      action: { onClick: () => void }
    }
    options.action.onClick()
    await waitFor(() =>
      expect(api.cleanup.undo).toHaveBeenCalledWith(7, { restore_ids: [1], unkeep_ids: [2] }),
    )
  })

  it('keeps the selection and stays when the request fails', async () => {
    vi.mocked(api.cleanup.decide).mockRejectedValue(new Error('boom'))
    renderPage()
    await decideButton(3, 0)
    fireEvent.click(tile(2))
    fireEvent.click(await decideButton(2, 1))
    await waitFor(() => expect(toast.error).toHaveBeenCalled())
    expect(tile(2)).toHaveAttribute('aria-pressed', 'false')
    expect(await decideButton(2, 1)).toBeEnabled()
    expect(router.back).not.toHaveBeenCalled()
  })

  it('disables the button while the request runs', async () => {
    let finish: (value: never) => void = () => {}
    vi.mocked(api.cleanup.decide).mockReturnValue(
      new Promise((resolve) => {
        finish = resolve
      }),
    )
    renderPage()
    const button = await decideButton(3, 0)
    fireEvent.click(button)
    fireEvent.click(button)
    expect(button).toBeDisabled()
    expect(api.cleanup.decide).toHaveBeenCalledTimes(1)
    finish({ hidden_ids: [], kept_ids: [], remaining_pages: 0 } as never)
  })

  it('loads the next batch of the same gallery, then returns to the list', async () => {
    vi.spyOn(window.history, 'length', 'get').mockReturnValue(2)
    vi.mocked(api.cleanup.images)
      .mockReset()
      .mockResolvedValueOnce({ gallery, total: 3, items: [image(1), image(2)] })
      .mockResolvedValueOnce({ gallery, total: 1, items: [image(3)] })
      .mockResolvedValue({ gallery, total: 0, items: [] })
    vi.mocked(api.cleanup.decide)
      .mockResolvedValueOnce({ hidden_ids: [1, 2], kept_ids: [], remaining_pages: 1 })
      .mockResolvedValueOnce({ hidden_ids: [3], kept_ids: [], remaining_pages: 0 })
    renderPage()
    fireEvent.click(await decideButton(2, 0))
    const second = await decideButton(1, 0)
    expect(router.back).not.toHaveBeenCalled()
    await waitFor(() => expect(second).toBeEnabled())
    fireEvent.click(second)
    await waitFor(() => expect(router.back).toHaveBeenCalledTimes(1))
    expect(api.cleanup.decide).toHaveBeenLastCalledWith(7, { hide_ids: [3], keep_ids: [] })
  })

  it('remembers the sensitivity on the device', async () => {
    renderPage()
    await decideButton(3, 0)
    fireEvent.click(screen.getByRole('button', { name: 'Wide' }))
    await waitFor(() =>
      expect(api.cleanup.images).toHaveBeenLastCalledWith(7, { min_score: 0.5, limit: 200 }),
    )
    expect(localStorage.getItem('cleanup_min_score')).toBe('0.5')
  })

  it('explains where suggestions come from when there are none', async () => {
    query = ''
    renderPage()
    expect(await screen.findByText(/API token of type "suggestions"/)).toBeInTheDocument()
  })

  it('makes the gallery name a link when only the id in the URL is known', async () => {
    renderPage()
    const heading = await screen.findByRole('heading', { name: 'Gallery 7' })
    expect(within(heading).getByRole('link')).toHaveAttribute('href', galleryUrl)
  })

  it('keeps unsent choices when the user looks at the gallery and comes back', async () => {
    const first = renderPage()
    await decideButton(3, 0)
    fireEvent.click(tile(2))
    first.unmount()
    renderPage()
    await decideButton(2, 1)
    expect(tile(2)).toHaveAttribute('aria-pressed', 'false')
  })

  it('links every listed gallery without opening its suggestions', async () => {
    query = ''
    vi.mocked(api.cleanup.galleries).mockResolvedValue({
      total: 1,
      items: [{ ...gallery, gallery_id: 7, count: 3 }],
    })
    renderPage()
    expect(await screen.findByRole('link', { name: 'View Gallery Gallery 7' })).toHaveAttribute(
      'href',
      galleryUrl,
    )
  })

  it('restores the list page from the URL', async () => {
    query = 'page=3'
    vi.mocked(api.cleanup.galleries).mockResolvedValue({
      total: 150,
      items: [{ ...gallery, gallery_id: 7, count: 3 }],
    })
    renderPage()
    await screen.findByRole('link', { name: 'View Gallery Gallery 7' })
    expect(api.cleanup.galleries).toHaveBeenCalledWith({ min_score: 0.9, offset: 100, limit: 50 })
    fireEvent.click(screen.getByRole('button', { name: 'Wide' }))
    expect(router.replace).toHaveBeenCalledWith('/cleanup', { scroll: false })
  })

  it('is not available to viewers and fetches nothing', async () => {
    role = 'viewer'
    renderPage()
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith('/forbidden'))
    expect(api.cleanup.images).not.toHaveBeenCalled()
    expect(api.cleanup.summary).not.toHaveBeenCalled()
    expect(screen.queryByTestId('suggestion-tile')).not.toBeInTheDocument()
  })
})

describe('clean-up page: hide all', () => {
  const listed = [7, 8, 9].map((id) => ({ ...gallery, gallery_id: id, title: `G${id}`, count: 1 }))

  beforeEach(() => {
    vi.mocked(api.cleanup.galleries).mockImplementation(async ({ offset, limit }) =>
      // Two pages, whatever the page size, so a run over one page only is noticed.
      limit === 200
        ? { total: 3, items: offset === 0 ? listed.slice(0, 2) : listed.slice(2) }
        : { total: 3, items: listed },
    )
    vi.mocked(api.cleanup.hideSuggested).mockImplementation(async (id) => ({
      hidden_ids: [id * 10],
    }))
  })

  const open = async (level = 'Strict') => {
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: `Hide all (${level})` }))
    return await screen.findByRole('dialog')
  }

  it('hides nothing before the confirmation', async () => {
    const dialog = await open()
    expect(within(dialog).getByText('Level: Strict. Galleries: 3. Images: 3.')).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(api.cleanup.hideSuggested).not.toHaveBeenCalled()
  })

  it('hides every gallery at the chosen level, spares unsent keeps, continues past a failure', async () => {
    localStorage.setItem('cleanup_min_score', '0.75')
    sessionStorage.setItem('cleanup_kept:9', '[91]')
    vi.mocked(api.cleanup.hideSuggested).mockRejectedValueOnce(new Error('locked'))
    const dialog = await open('Medium')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Hide 3 image(s)' }))
    await within(dialog).findByText('Finished')
    const body = { min_score: 0.75, suggested_before: 'T0', except_ids: [] }
    expect(vi.mocked(api.cleanup.hideSuggested).mock.calls).toEqual([
      [7, body],
      [8, body],
      [9, { ...body, except_ids: [91] }],
    ])
    expect(within(dialog).getByRole('alert')).toHaveTextContent('G7: locked')
    expect(within(dialog).getByText('Hidden: 2 image(s).')).toBeInTheDocument()
  })

  it('stops before the next gallery and undoes only what was hidden', async () => {
    let finish: (value: { hidden_ids: number[] }) => void = () => {}
    vi.mocked(api.cleanup.hideSuggested).mockReturnValue(
      new Promise((resolve) => {
        finish = resolve
      }),
    )
    vi.mocked(api.cleanup.undo).mockResolvedValue({ restored: 1000, unkept: 0, remaining_pages: 0 })
    const dialog = await open()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Hide 3 image(s)' }))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Stop' }))
    const ids = Array.from({ length: 1500 }, (_, index) => index + 1)
    finish({ hidden_ids: ids })
    await within(dialog).findByText('Stopped')
    expect(api.cleanup.hideSuggested).toHaveBeenCalledTimes(1)
    expect(within(dialog).getByText('2 galleries were not processed.')).toBeInTheDocument()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Undo all' }))
    await within(dialog).findByText('Finished')
    // The server accepts 1000 ids per request.
    expect(vi.mocked(api.cleanup.undo).mock.calls).toEqual([
      [7, { restore_ids: ids.slice(0, 1000), unkeep_ids: [] }],
      [7, { restore_ids: ids.slice(1000), unkeep_ids: [] }],
    ])
    expect(within(dialog).queryByRole('button', { name: 'Undo all' })).not.toBeInTheDocument()
  })

  it('is not offered at the widest level, where many suggestions are wrong', async () => {
    localStorage.setItem('cleanup_min_score', '0.5')
    renderPage()
    await screen.findByRole('link', { name: 'View Gallery G7' })
    expect(screen.queryByRole('button', { name: /^Hide all/ })).not.toBeInTheDocument()
  })
})

describe('clean-up page: hidden images', () => {
  beforeEach(() => {
    query = 'tab=hidden'
    vi.mocked(api.cleanup.hidden).mockImplementation(async ({ offset }) =>
      offset === 0
        ? { total: 3, as_of: 'T1', items: [hiddenGallery(1), hiddenGallery(2)] }
        : { total: 3, as_of: 'T2', items: [hiddenGallery(3)] },
    )
  })

  const openDeleteAll = async () => {
    fireEvent.click(await screen.findByRole('button', { name: 'Delete all' }))
    return await screen.findByRole('dialog')
  }

  it('deletes every listed page, passes the first as_of and continues past a failure', async () => {
    vi.mocked(api.explorer.purgeImages)
      .mockResolvedValueOnce(purgeResult)
      .mockRejectedValueOnce(new Error('locked'))
      .mockResolvedValue(purgeResult)
    renderPage()
    const dialog = await openDeleteAll()
    expect(within(dialog).getByText(/Galleries: 3\. Images: 6\./)).toBeInTheDocument()
    expect(api.explorer.purgeImages).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete permanently' }))
    await within(dialog).findByText('Finished')
    expect(vi.mocked(api.explorer.purgeImages).mock.calls).toEqual(
      [1, 2, 3].map((id) => [id, { all_hidden: true, hidden_before: 'T1', dry_run: false }]),
    )
    expect(within(dialog).getByRole('alert')).toHaveTextContent('Gallery 2: locked')
    expect(within(dialog).getByText('Deleted 4 image(s), freed 2 KiB.')).toBeInTheDocument()
  })

  it('links every gallery to its page', async () => {
    renderPage()
    expect(await screen.findByRole('link', { name: 'View Gallery Gallery 2' })).toHaveAttribute(
      'href',
      '/library/twitter/s2',
    )
  })

  it('stops before the next gallery', async () => {
    let finish: (value: never) => void = () => {}
    vi.mocked(api.explorer.purgeImages).mockReturnValue(
      new Promise((resolve) => {
        finish = resolve
      }),
    )
    renderPage()
    const dialog = await openDeleteAll()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete permanently' }))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Stop' }))
    finish(purgeResult)
    await within(dialog).findByText('Stopped')
    expect(api.explorer.purgeImages).toHaveBeenCalledTimes(1)
    expect(within(dialog).getByText('2 galleries were not processed.')).toBeInTheDocument()
  })

  it('deletes only the chosen gallery, after confirmation', async () => {
    vi.mocked(api.explorer.purgeImages).mockResolvedValue(purgeResult)
    renderPage()
    fireEvent.click(
      await screen.findByRole('button', { name: 'Delete hidden images of Gallery 2' }),
    )
    const dialog = await screen.findByRole('dialog')
    expect(api.explorer.purgeImages).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete permanently' }))
    await within(dialog).findByText('Finished')
    expect(vi.mocked(api.explorer.purgeImages).mock.calls).toEqual([
      [2, { all_hidden: true, hidden_before: 'T1', dry_run: false }],
    ])
  })
})
