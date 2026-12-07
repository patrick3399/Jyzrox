/**
 * Regression: copying on iOS Safari failed silently.
 *
 * WebKit only honours a clipboard write that starts inside the user's tap.
 * The Reader's "Copy Image" awaited fetch() before calling
 * navigator.clipboard.write, and the library "Share" awaited the share-link
 * API before writeText — by then the tap was over and Safari rejected the
 * write. WebKit also accepts no image type but image/png, so a JPEG/WebP/AVIF
 * page could never be copied even with the timing fixed.
 *
 * lib/clipboard starts the write synchronously and hands the slow part
 * (download, PNG conversion, API call) to the ClipboardItem as a promise.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { copyImage, copyText, IOS_CANVAS_MAX_PIXELS } from '@/lib/clipboard'

class FakeClipboardItem {
  constructor(readonly items: Record<string, Blob | Promise<Blob>>) {}
  get types() {
    return Object.keys(this.items)
  }
  getType(type: string) {
    return Promise.resolve(this.items[type])
  }
}

const write = vi.fn(async (items: FakeClipboardItem[]) => {
  // Like the browser: the write settles once every item's data settles.
  await Promise.all(items.flatMap((item) => Object.values(item.items)))
})
const writeText = vi.fn(async (_text: string) => {})

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function writtenItem(): FakeClipboardItem {
  expect(write).toHaveBeenCalledTimes(1)
  const items = write.mock.calls[0][0]
  expect(items).toHaveLength(1)
  return items[0]
}

beforeEach(() => {
  write.mockClear()
  writeText.mockClear()
  vi.stubGlobal('ClipboardItem', FakeClipboardItem)
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { write, writeText },
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('copyText', () => {
  it('copyText_plain_string_writes_text_directly', async () => {
    await copyText('hello')

    expect(writeText).toHaveBeenCalledWith('hello')
    expect(write).not.toHaveBeenCalled()
  })

  it('copyText_pending_value_starts_clipboard_write_before_value_resolves', async () => {
    const value = deferred<string>()

    const copied = copyText(value.promise)

    // Still inside the tap: the write must already have started.
    const item = writtenItem()
    expect(item.types).toEqual(['text/plain'])

    value.resolve('https://example.test/s/abc')
    await copied
    const blob = await item.getType('text/plain')
    expect(await blob.text()).toBe('https://example.test/s/abc')
  })

  it('copyText_pending_value_rejection_rejects_the_copy', async () => {
    const value = deferred<string>()
    const copied = copyText(value.promise)

    value.reject(new Error('api down'))

    await expect(copied).rejects.toThrow()
  })

  it('copyText_without_ClipboardItem_falls_back_to_writeText_after_resolve', async () => {
    vi.stubGlobal('ClipboardItem', undefined)

    await copyText(Promise.resolve('late'))

    expect(writeText).toHaveBeenCalledWith('late')
  })
})

describe('copyImage', () => {
  function stubFetch(blob: Blob, status = 200) {
    const fetchMock = vi.fn(async () => ({
      ok: status >= 200 && status < 300,
      status,
      blob: async () => blob,
    }))
    vi.stubGlobal('fetch', fetchMock)
    return fetchMock
  }

  function stubDecodeAndCanvas(naturalWidth: number, naturalHeight: number) {
    // jsdom has no object URLs; this file runs in its own module scope.
    URL.createObjectURL = vi.fn(() => 'blob:fake')
    URL.revokeObjectURL = vi.fn()
    // jsdom implements neither HTMLImageElement.decode nor image decoding.
    HTMLImageElement.prototype.decode = vi.fn().mockResolvedValue(undefined)
    vi.spyOn(HTMLImageElement.prototype, 'naturalWidth', 'get').mockReturnValue(naturalWidth)
    vi.spyOn(HTMLImageElement.prototype, 'naturalHeight', 'get').mockReturnValue(naturalHeight)
    const drawImage = vi.fn()
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      drawImage,
    } as unknown as CanvasRenderingContext2D)
    const sizes: Array<{ width: number; height: number }> = []
    const toBlob = vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation(function (
      this: HTMLCanvasElement,
      cb,
      type,
    ) {
      sizes.push({ width: this.width, height: this.height })
      cb(new Blob(['png-bytes'], { type: type ?? 'image/png' }))
    })
    return { drawImage, toBlob, sizes }
  }

  it('copyImage_starts_png_clipboard_write_before_fetch_resolves', () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() => new Promise(() => {})),
    )

    void copyImage('/media/cas/ab/abcdef.jpg').catch(() => {})

    // The download is still pending, yet the write has started — and only as
    // image/png, the one image type WebKit's clipboard accepts.
    const item = writtenItem()
    expect(item.types).toEqual(['image/png'])
  })

  it('copyImage_png_source_passes_original_bytes_through', async () => {
    const png = new Blob(['original'], { type: 'image/png' })
    stubFetch(png)
    const canvas = vi.spyOn(HTMLCanvasElement.prototype, 'toBlob')

    await copyImage('/media/cas/ab/abcdef.png')

    expect(await writtenItem().getType('image/png')).toBe(png)
    expect(canvas).not.toHaveBeenCalled()
  })

  it('copyImage_jpeg_source_is_converted_to_png', async () => {
    stubFetch(new Blob(['jpeg'], { type: 'image/jpeg' }))
    const { drawImage, toBlob } = stubDecodeAndCanvas(800, 600)

    await copyImage('/media/cas/ab/abcdef.jpg')

    const blob = await writtenItem().getType('image/png')
    expect(blob.type).toBe('image/png')
    expect(drawImage).toHaveBeenCalledTimes(1)
    expect(toBlob.mock.calls[0][1]).toBe('image/png')
  })

  it('copyImage_oversized_source_is_scaled_under_ios_canvas_limit', async () => {
    // 5336×8000 ≈ 42.7 MP: iOS refuses canvases above ~16.7 MP.
    stubFetch(new Blob(['jpeg'], { type: 'image/jpeg' }))
    const { sizes } = stubDecodeAndCanvas(5336, 8000)

    await copyImage('/media/cas/ab/huge.jpg')

    expect(sizes).toHaveLength(1)
    const { width, height } = sizes[0]
    expect(width * height).toBeLessThanOrEqual(IOS_CANVAS_MAX_PIXELS)
    // Aspect ratio survives the downscale.
    expect(Math.abs(width / height - 5336 / 8000)).toBeLessThan(0.01)
  })

  it('copyImage_http_error_rejects_the_copy', async () => {
    stubFetch(new Blob([], { type: 'text/html' }), 404)

    await expect(copyImage('/media/cas/ab/missing.jpg')).rejects.toThrow()
  })

  it('copyImage_without_ClipboardItem_rejects_without_fetching', async () => {
    vi.stubGlobal('ClipboardItem', undefined)
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    await expect(copyImage('/media/cas/ab/abcdef.jpg')).rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
  })
})
