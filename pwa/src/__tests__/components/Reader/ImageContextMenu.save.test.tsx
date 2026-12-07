/**
 * Regression: "Save Image" trapped the iOS standalone PWA.
 *
 * The handler clicked an <a download>. In a home-screen PWA WebKit then opens
 * its download preview full-screen with no way back to the app — the user
 * can only Preview or "More…" and has to kill the app. On iOS the image now
 * goes to the share sheet ("Save Image"), which returns to the app. Sharing
 * needs the tap's user activation, so the file is prepared when the menu
 * opens and shared synchronously inside the tap.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import { ImageContextMenu } from '@/components/Reader/ImageContextMenu'

vi.mock('@/lib/i18n', () => ({ t: (key: string) => key }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const IPHONE_UA =
  'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148'
const DESKTOP_UA =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'

const share = vi.fn()
const canShare = vi.fn(() => true)
let anchorClick: ReturnType<typeof vi.spyOn>

function stubPlatform(userAgent: string) {
  vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue(userAgent)
  // jsdom has no maxTouchPoints (iPadOS detection reads it).
  Object.defineProperty(navigator, 'maxTouchPoints', {
    configurable: true,
    value: userAgent === IPHONE_UA ? 5 : 0,
  })
}

function stubFetch(result: Promise<unknown>) {
  const fetchMock = vi.fn(() => result)
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function imageResponse(type = 'image/jpeg') {
  return Promise.resolve({
    ok: true,
    status: 200,
    blob: async () => new Blob(['bytes'], { type }),
  })
}

function renderMenu(onClose = vi.fn()) {
  render(
    <ImageContextMenu
      open
      onClose={onClose}
      position={{ x: 10, y: 10 }}
      imageUrl="/media/cas/ab/abcdef.jpg"
      imageName="page_3"
    />,
  )
  return onClose
}

function tapSave() {
  const item = screen.getByRole('menuitem', { name: 'reader.saveImage' })
  fireEvent.pointerDown(item)
  fireEvent.click(item)
}

beforeEach(() => {
  share.mockReset()
  canShare.mockClear()
  vi.mocked(toast.error).mockClear()
  Object.defineProperty(navigator, 'share', { configurable: true, value: share })
  Object.defineProperty(navigator, 'canShare', { configurable: true, value: canShare })
  anchorClick = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('Save Image on iOS', () => {
  it('ios_save_shares_the_prepared_file_inside_the_tap_instead_of_an_anchor_download', async () => {
    stubPlatform(IPHONE_UA)
    const fetchMock = stubFetch(imageResponse('image/jpeg'))
    share.mockResolvedValue(undefined)
    const onClose = renderMenu()

    // Prepared as soon as the menu opens.
    expect(fetchMock).toHaveBeenCalledWith('/media/cas/ab/abcdef.jpg', expect.anything())
    await act(async () => {})

    tapSave()

    // Synchronously inside the tap: no await between the tap and share().
    expect(share).toHaveBeenCalledTimes(1)
    const [{ files }] = share.mock.calls[0] as [{ files: File[] }]
    expect(files).toHaveLength(1)
    expect(files[0].name).toBe('page_3.jpg')
    expect(files[0].type).toBe('image/jpeg')
    expect(anchorClick).not.toHaveBeenCalled()
    expect(onClose).toHaveBeenCalled()
  })

  it('ios_save_before_the_file_is_ready_still_never_falls_back_to_an_anchor_download', async () => {
    stubPlatform(IPHONE_UA)
    let respond!: (value: unknown) => void
    stubFetch(new Promise((resolve) => (respond = resolve)))
    share.mockResolvedValue(undefined)
    const onClose = renderMenu()

    tapSave()
    expect(anchorClick).not.toHaveBeenCalled()
    expect(onClose).toHaveBeenCalled()

    // Closing the menu must not abort the download the tap is waiting on.
    respond(await imageResponse('image/webp'))
    await waitFor(() => expect(share).toHaveBeenCalledTimes(1))
    const [{ files }] = share.mock.calls[0] as [{ files: File[] }]
    expect(files[0].name).toBe('page_3.webp')
    expect(anchorClick).not.toHaveBeenCalled()
  })

  it('ios_save_cancelled_share_sheet_shows_no_error', async () => {
    stubPlatform(IPHONE_UA)
    stubFetch(imageResponse())
    share.mockRejectedValue(new DOMException('cancelled', 'AbortError'))
    renderMenu()
    await act(async () => {})

    tapSave()

    await act(async () => {})
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('ios_save_rejected_share_reports_failure', async () => {
    stubPlatform(IPHONE_UA)
    stubFetch(imageResponse())
    share.mockRejectedValue(new DOMException('not allowed', 'NotAllowedError'))
    renderMenu()
    await act(async () => {})

    tapSave()

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('reader.saveImageFailed'))
    expect(anchorClick).not.toHaveBeenCalled()
  })
})

describe('Save Image elsewhere', () => {
  it('desktop_save_downloads_through_an_anchor_without_prefetching', () => {
    stubPlatform(DESKTOP_UA)
    const fetchMock = stubFetch(new Promise(() => {}))
    renderMenu()

    tapSave()

    expect(fetchMock).not.toHaveBeenCalled()
    expect(share).not.toHaveBeenCalled()
    expect(anchorClick).toHaveBeenCalledTimes(1)
    const anchor = anchorClick.mock.contexts[0] as HTMLAnchorElement
    expect(anchor.getAttribute('href')).toBe('/media/cas/ab/abcdef.jpg')
    expect(anchor.download).toBe('page_3')
  })
})
