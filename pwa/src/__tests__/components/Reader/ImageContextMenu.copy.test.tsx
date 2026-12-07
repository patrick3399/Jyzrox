/**
 * Regression: "Copy Image" in the image context menu did nothing on iOS.
 *
 * The handler awaited fetch() before navigator.clipboard.write, so the write
 * ran after the tap had ended and WebKit rejected it; it also wrote the
 * source MIME type (JPEG/WebP/…), which WebKit's clipboard never accepts. The
 * fallback then called writeText after the same await and failed too, with
 * no message either way.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import { ImageContextMenu } from '@/components/Reader/ImageContextMenu'

vi.mock('@/lib/i18n', () => ({ t: (key: string) => key }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

class FakeClipboardItem {
  constructor(readonly items: Record<string, Blob | Promise<Blob>>) {}
  get types() {
    return Object.keys(this.items)
  }
}

const write = vi.fn()
const writeText = vi.fn()

function tapCopy() {
  const item = screen.getByRole('menuitem', { name: 'reader.copyImage' })
  // A real tap: pointerdown on the menu, then click (phantom-click guard).
  fireEvent.pointerDown(item)
  fireEvent.click(item)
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

beforeEach(() => {
  vi.mocked(toast.success).mockClear()
  vi.mocked(toast.error).mockClear()
  write.mockReset()
  writeText.mockReset()
  vi.stubGlobal('ClipboardItem', FakeClipboardItem)
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { write, writeText },
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('Copy Image in the image context menu', () => {
  it('starts the PNG clipboard write inside the tap, before the image download finishes', () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() => new Promise(() => {})),
    )
    write.mockReturnValue(new Promise(() => {}))
    const onClose = renderMenu()

    tapCopy()

    expect(write).toHaveBeenCalledTimes(1)
    const [items] = write.mock.calls[0] as [FakeClipboardItem[]]
    expect(items[0].types).toEqual(['image/png'])
    expect(onClose).toHaveBeenCalled()
  })

  it('reports a failed copy instead of silently copying the image URL', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() => new Promise(() => {})),
    )
    write.mockRejectedValue(new DOMException('not allowed', 'NotAllowedError'))
    renderMenu()

    tapCopy()

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('reader.copyImageFailed'))
    expect(writeText).not.toHaveBeenCalled()
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('confirms a successful copy', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() => new Promise(() => {})),
    )
    write.mockResolvedValue(undefined)
    renderMenu()

    tapCopy()

    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('reader.imageCopied'))
  })
})
