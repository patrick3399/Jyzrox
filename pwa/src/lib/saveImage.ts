/**
 * Saving and sharing an image file.
 *
 * Save, desktop/Android: an <a download> click.
 *
 * Save, iOS: an <a download> click in a home-screen (standalone) PWA opens
 * WebKit's download preview full-screen, with no browser chrome and no way
 * back to the app — only "Preview" and "More…". The share sheet is the iOS
 * way to save an image ("Save Image" puts it in Photos) and returns to the app
 * when closed.
 *
 * Share: always the file, never the URL. Every media URL needs this
 * instance's login cookie, so a shared link opens as a 401 for anyone else.
 *
 * Apple WebKit honours navigator.share() only inside the tap, and awaiting a
 * download first spends it. There the caller prepares the file before the tap
 * (the image menu does so when it opens) and shares it synchronously.
 */

import { isAppleWebKit, isIOS } from '@/lib/platform'

/** Whether this browser can share files (not just URLs). */
export function canShareFiles(): boolean {
  return typeof navigator !== 'undefined' && typeof navigator.canShare === 'function'
}

/** Whether saving goes through the share sheet instead of a download. */
export function savesViaShareSheet(): boolean {
  return isIOS() && canShareFiles()
}

/** Whether the file must be in hand before the tap for sharing to work. */
export function sharingNeedsPreparedFile(): boolean {
  return isAppleWebKit() && canShareFiles()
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
