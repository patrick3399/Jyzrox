/**
 * Saving an image to the device.
 *
 * Desktop/Android: an <a download> click.
 *
 * iOS: an <a download> click in a home-screen (standalone) PWA opens WebKit's
 * download preview full-screen, with no browser chrome and no way back to the
 * app — only "Preview" and "More…". The share sheet is the iOS way to save an
 * image ("Save Image" puts it in Photos) and returns to the app when closed.
 *
 * navigator.share() needs the tap's user activation, and awaiting a download
 * first spends it. So the caller prepares the file before the tap (the image
 * menu does so when it opens) and shares it synchronously inside the tap.
 */

import { isIOS } from '@/lib/platform'

/** Whether saving goes through the share sheet instead of a download. */
export function savesViaShareSheet(): boolean {
  return isIOS() && typeof navigator.canShare === 'function'
}

const EXTENSIONS: Record<string, string> = {
  'image/jpeg': 'jpg',
  'image/png': 'png',
  'image/webp': 'webp',
  'image/gif': 'gif',
  'image/avif': 'avif',
  'image/jxl': 'jxl',
  'image/heic': 'heic',
  'image/bmp': 'bmp',
}

function fileName(baseName: string, type: string): string {
  const extension = EXTENSIONS[type]
  if (!extension || /\.[a-z0-9]{2,5}$/i.test(baseName)) return baseName
  return `${baseName}.${extension}`
}

/**
 * Download the image at `url` (same-origin media) as a File named after
 * `baseName`, with the extension its type implies — the share sheet needs a
 * typed, named file to offer "Save Image".
 */
export async function fetchImageFile(
  url: string,
  baseName: string,
  signal?: AbortSignal,
): Promise<File> {
  const response = await fetch(url, { credentials: 'same-origin', signal })
  if (!response.ok) throw new Error(`Image request failed: HTTP ${response.status}`)
  const blob = await response.blob()
  return new File([blob], fileName(baseName, blob.type), { type: blob.type })
}

/** Open the share sheet for `file`. Call inside the tap, before any await. */
export function shareImageFile(file: File): Promise<void> {
  if (!navigator.canShare?.({ files: [file] })) {
    return Promise.reject(new Error('This browser cannot share image files'))
  }
  return navigator.share({ files: [file] })
}

/** Closing the share sheet without choosing anything rejects with AbortError. */
export function isShareCancelled(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
}

/** Desktop/Android download. Never on iOS: see the module comment. */
export function downloadImage(url: string, name: string): void {
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = name
  anchor.click()
}
