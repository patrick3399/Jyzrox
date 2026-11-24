'use client'

import { useCallback, useEffect, useRef } from 'react'
import { toast } from 'sonner'
import { t } from '@/lib/i18n'
import {
  downloadImage,
  fetchImageFile,
  isShareCancelled,
  savesViaShareSheet,
  shareImageFile,
} from '@/lib/saveImage'

/** The image file being readied for the iOS share sheet. */
interface PreparedImage {
  url: string
  file: File | null
  promise: Promise<File>
  /** A tap is waiting on `promise`: unmounting must not abort it. */
  claimed: boolean
}

/**
 * "Save Image" for a menu that is open on one image. Returns the tap handler;
 * call it synchronously from the click.
 *
 * On iOS the image goes to the share sheet (see lib/saveImage.ts), which
 * needs the file before the tap, so it is fetched while `active` — normally
 * from the HTTP cache, since the image is on screen. Elsewhere it is a plain
 * download and nothing is fetched up front.
 */
export function useImageSave(active: boolean, imageUrl: string, imageName: string): () => void {
  const preparedRef = useRef<PreparedImage | null>(null)

  useEffect(() => {
    if (!active || !imageUrl || !savesViaShareSheet()) return
    const controller = new AbortController()
    const prepared: PreparedImage = {
      url: imageUrl,
      file: null,
      promise: fetchImageFile(imageUrl, imageName, controller.signal),
      claimed: false,
    }
    prepared.promise.then(
      (file) => {
        prepared.file = file
      },
      () => {},
    )
    preparedRef.current = prepared
    return () => {
      if (!prepared.claimed) controller.abort()
      if (preparedRef.current === prepared) preparedRef.current = null
    }
  }, [active, imageUrl, imageName])

  return useCallback(() => {
    if (!savesViaShareSheet()) {
      downloadImage(imageUrl, imageName)
      return
    }
    // Never an <a download> on iOS: in the standalone PWA it opens a
    // full-screen preview with no way back to the app.
    const prepared = preparedRef.current?.url === imageUrl ? preparedRef.current : null
    let shared: Promise<void>
    if (prepared?.file) {
      shared = shareImageFile(prepared.file) // inside the tap
    } else {
      // Not downloaded yet. Sharing after the await may be refused (the tap's
      // activation is spent); that surfaces as the failure toast below.
      if (prepared) prepared.claimed = true
      shared = (prepared?.promise ?? fetchImageFile(imageUrl, imageName)).then(shareImageFile)
    }
    shared.catch((error) => {
      if (!isShareCancelled(error)) toast.error(t('reader.saveImageFailed'))
    })
  }, [imageUrl, imageName])
}
