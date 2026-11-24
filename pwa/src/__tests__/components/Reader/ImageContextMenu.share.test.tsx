/**
 * Regression: "Share" in the image context menu shared the image's URL.
 *
 * Every media URL (/media/cas/…, /media/libraries/…, EH image proxy) needs
 * this instance's login cookie, so whoever received the link got a 401 — and
 * on iOS even the user's own Safari, whose cookies are separate from the
 * home-screen PWA. Share now sends the image file itself. Like Save on iOS,
 * WebKit needs the file in hand when the tap arrives, so it is prepared when
 * the menu opens there.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import { ImageContextMenu } from '@/components/Reader/ImageContextMenu'

vi.mock('@/lib/i18n', () => ({ t: (key: string) => key }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const IPHONE_UA =
  'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148'
const MAC_SAFARI_UA =
  'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15'
const ANDROID_CHROME_UA =
  'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36'

const share = vi.fn()
const canShare = vi.fn(() => true)

function stubPlatform(userAgent: string, touchPoints: number) {
  vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue(userAgent)
  Object.defineProperty(navigator, 'maxTouchPoints', { configurable: true, value: touchPoints })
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

function renderMenu() {
  render(
    <ImageContextMenu
      open
      onClose={vi.fn()}
      position={{ x: 10, y: 10 }}
      imageUrl="/media/cas/ab/abcdef.jpg"
      imageName="page_3"
    />,
  )
}

function tapShare() {
  const item = screen.getByRole('menuitem', { name: 'reader.shareImage' })
  fireEvent.pointerDown(item)
  fireEvent.click(item)
}

function sharedData() {
  expect(share).toHaveBeenCalledTimes(1)
  return share.mock.calls[0][0] as ShareData
}

beforeEach(() => {
  share.mockReset()
  canShare.mockClear()
  vi.mocked(toast.error).mockClear()
  Object.defineProperty(navigator, 'share', { configurable: true, value: share })
  Object.defineProperty(navigator, 'canShare', { configurable: true, value: canShare })
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('Share in the image context menu', () => {
  it('ios_share_sends_the_prepared_image_file_inside_the_tap_not_the_login_only_url', async () => {
    stubPlatform(IPHONE_UA, 5)
    stubFetch(imageResponse('image/jpeg'))
    share.mockResolvedValue(undefined)
    renderMenu()
    await act(async () => {})

    tapShare()

    const data = sharedData()
    expect(data.url).toBeUndefined()
    expect(data.files).toHaveLength(1)
    expect(data.files?.[0].name).toBe('page_3.jpg')
    expect(data.files?.[0].type).toBe('image/jpeg')
  })

  it('mac_safari_prepares_the_file_when_the_menu_opens', () => {
    stubPlatform(MAC_SAFARI_UA, 0)
    const fetchMock = stubFetch(new Promise(() => {}))

    renderMenu()

    expect(fetchMock).toHaveBeenCalledWith('/media/cas/ab/abcdef.jpg', expect.anything())
  })

  it('android_share_fetches_on_tap_and_sends_the_image_file', async () => {
    stubPlatform(ANDROID_CHROME_UA, 5)
    const fetchMock = stubFetch(imageResponse('image/webp'))
    share.mockResolvedValue(undefined)
    renderMenu()
    // Chromium keeps the tap's activation for seconds: no fetch up front.
    expect(fetchMock).not.toHaveBeenCalled()

    tapShare()

    await waitFor(() => expect(share).toHaveBeenCalledTimes(1))
    const data = sharedData()
    expect(data.url).toBeUndefined()
    expect(data.files?.[0].name).toBe('page_3.webp')
  })

  it('share_refused_reports_failure', async () => {
    stubPlatform(IPHONE_UA, 5)
    stubFetch(imageResponse())
    share.mockRejectedValue(new DOMException('not allowed', 'NotAllowedError'))
    renderMenu()
    await act(async () => {})

    tapShare()

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('reader.shareImageFailed'))
  })

  it('share_sheet_closed_without_a_choice_shows_no_error', async () => {
    stubPlatform(IPHONE_UA, 5)
    stubFetch(imageResponse())
    share.mockRejectedValue(new DOMException('cancelled', 'AbortError'))
    renderMenu()
    await act(async () => {})

    tapShare()

    await act(async () => {})
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('share_item_hidden_when_the_browser_cannot_share_files_even_if_it_can_share_urls', () => {
    stubPlatform(ANDROID_CHROME_UA, 5)
    stubFetch(new Promise(() => {}))
    Object.defineProperty(navigator, 'canShare', { configurable: true, value: undefined })

    renderMenu()

    expect(screen.queryByRole('menuitem', { name: 'reader.shareImage' })).not.toBeInTheDocument()
  })
})
