/**
 * Clipboard writes that work on iOS Safari / WebKit (standalone PWA included).
 *
 * WebKit only honours a clipboard write that *starts* while the user's tap is
 * still being handled. Anything awaited first — fetch(), an API call, image
 * decoding — ends the tap and the write rejects with NotAllowedError. The
 * supported pattern is to call `navigator.clipboard.write()` synchronously and
 * give the `ClipboardItem` a *promise* for the data; the browser waits for it.
 *
 * WebKit's clipboard also accepts only text/plain, text/html, text/uri-list
 * and image/png, so every image is written as PNG.
 *
 * Call these directly from the click/tap handler, before any `await`.
 * ESLint forbids `navigator.clipboard` outside this module.
 */

import { toast } from 'sonner'
import { t } from '@/lib/i18n'

/**
 * iOS caps a canvas at 16,777,216 pixels (4096×4096); a larger one draws
 * nothing and `toBlob` yields null. Library originals routinely exceed it
 * (5336×8000 ≈ 42.7 MP), so those are scaled down for the clipboard copy.
 */
export const IOS_CANVAS_MAX_PIXELS = 16_777_216

function canWriteItems(): boolean {
  return typeof ClipboardItem !== 'undefined' && typeof navigator.clipboard?.write === 'function'
}

/**
 * Copy text. A promise is accepted for text that is not known yet (e.g. a
 * share link the API has yet to create); the write still starts inside the
 * tap.
 */
export function copyText(text: string | Promise<string>): Promise<void> {
  if (typeof text === 'string') return navigator.clipboard.writeText(text)
  if (!canWriteItems()) {
    // No ClipboardItem (older Firefox): those engines don't need the write
    // to start inside the gesture, so writing after the value arrives is fine.
    return text.then((value) => navigator.clipboard.writeText(value))
  }
  const blob = settledQuietly(text.then((value) => new Blob([value], { type: 'text/plain' })))
  return navigator.clipboard.write([new ClipboardItem({ 'text/plain': blob })])
}

/**
 * The browser may reject the write without ever reading the item's data
 * (permission denied up front); the caller learns of failure from write()
 * itself, so the data promise must not surface as an unhandled rejection.
 */
function settledQuietly<T>(promise: Promise<T>): Promise<T> {
  promise.catch(() => {})
  return promise
}

/**
 * `copyText` plus the toast: "copied" only after the write has succeeded,
 * a failure message otherwise. Resolves to whether the copy succeeded.
 */
export async function copyTextWithToast(
  text: string | Promise<string>,
  successMessage: string,
): Promise<boolean> {
  try {
    await copyText(text)
    toast.success(successMessage)
    return true
  } catch {
    toast.error(t('common.copyFailed'))
    return false
  }
}

/** Copy the image at `url` (same-origin media) to the clipboard as PNG. */
export function copyImage(url: string): Promise<void> {
  if (!canWriteItems()) {
    return Promise.reject(new Error('Image clipboard is not supported by this browser'))
  }
  const png = settledQuietly(fetchAsPng(url))
  return navigator.clipboard.write([new ClipboardItem({ 'image/png': png })])
}

async function fetchAsPng(url: string): Promise<Blob> {
  const response = await fetch(url, { credentials: 'same-origin' })
  if (!response.ok) throw new Error(`Image request failed: HTTP ${response.status}`)
  const blob = await response.blob()
  return blob.type === 'image/png' ? blob : toPng(blob)
}

async function toPng(source: Blob): Promise<Blob> {
  const objectUrl = URL.createObjectURL(source)
  const canvas = document.createElement('canvas')
  try {
    // <img> decodes every format the browser displays (AVIF, JPEG XL on
    // Safari 17+), unlike createImageBitmap on older WebKit.
    const img = new Image()
    img.src = objectUrl
    await img.decode()

    const { naturalWidth: width, naturalHeight: height } = img
    const scale = Math.min(1, Math.sqrt(IOS_CANVAS_MAX_PIXELS / (width * height)))
    canvas.width = Math.max(1, Math.floor(width * scale))
    canvas.height = Math.max(1, Math.floor(height * scale))
    const context = canvas.getContext('2d')
    if (!context) throw new Error('Canvas 2D context unavailable')
    context.drawImage(img, 0, 0, canvas.width, canvas.height)

    return await new Promise<Blob>((resolve, reject) => {
      canvas.toBlob(
        (blob) => (blob ? resolve(blob) : reject(new Error('PNG encoding failed'))),
        'image/png',
      )
    })
  } finally {
    URL.revokeObjectURL(objectUrl)
    // Release the backing store now; iOS counts canvas memory per page.
    canvas.width = 0
    canvas.height = 0
  }
}
