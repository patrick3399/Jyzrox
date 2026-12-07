import { afterEach, describe, expect, it, vi } from 'vitest'
import { fetchImageFile, isShareCancelled, shareImageFile } from '@/lib/saveImage'

function stubFetch(type: string, status = 200) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({
      ok: status >= 200 && status < 300,
      status,
      blob: async () => new Blob(['bytes'], { type }),
    })),
  )
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('fetchImageFile', () => {
  it('fetchImageFile_name_without_extension_gets_one_from_the_type', async () => {
    stubFetch('image/avif')

    const file = await fetchImageFile('/media/cas/ab/x', 'page_7')

    expect(file.name).toBe('page_7.avif')
    expect(file.type).toBe('image/avif')
  })

  it('fetchImageFile_name_with_extension_is_kept', async () => {
    stubFetch('image/png')

    expect((await fetchImageFile('/media/cas/ab/x', 'cover.png')).name).toBe('cover.png')
  })

  it('fetchImageFile_http_error_rejects', async () => {
    stubFetch('text/html', 404)

    await expect(fetchImageFile('/media/cas/ab/x', 'page_7')).rejects.toThrow('HTTP 404')
  })
})

describe('shareImageFile', () => {
  it('shareImageFile_without_file_sharing_support_rejects_without_sharing', async () => {
    const share = vi.fn()
    Object.defineProperty(navigator, 'share', { configurable: true, value: share })
    Object.defineProperty(navigator, 'canShare', { configurable: true, value: () => false })

    await expect(shareImageFile(new File(['x'], 'a.jpg', { type: 'image/jpeg' }))).rejects.toThrow()
    expect(share).not.toHaveBeenCalled()
  })

  it('isShareCancelled_only_matches_abort', () => {
    expect(isShareCancelled(new DOMException('x', 'AbortError'))).toBe(true)
    expect(isShareCancelled(new DOMException('x', 'NotAllowedError'))).toBe(false)
    expect(isShareCancelled(new Error('x'))).toBe(false)
  })
})
