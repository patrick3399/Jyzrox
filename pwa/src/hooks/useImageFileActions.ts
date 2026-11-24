'use client'

import { useCallback, useEffect, useRef } from 'react'
import { toast } from 'sonner'
import { t } from '@/lib/i18n'
import {
  canShareFiles,
  downloadImage,
  fetchImageFile,
  isShareCancelled,
  savesViaShareSheet,
  shareImageFile,
  sharingNeedsPreparedFile,
} from '@/lib/saveImage'

/** The image file being readied before the tap (see lib/saveImage.ts). */
interface PreparedImage {
  url: string
  file: File | null
  promise: Promise<File>
  /** A tap is waiting on `promise`: unmounting must not abort it. */
  claimed: boolean
}

export interface ImageFileActions {
  /** Save the image (iOS: share sheet; elsewhere: download). Call from the tap. */
  save: () => void
  /** Share the image file itself. Call from the tap. */
  share: () => void
  /** Whether `share` can work here; hide the action otherwise. */
  canShare: boolean
}

/**
 * Save and Share for a menu that is open on one image.
 *
 * Apple WebKit opens the share sheet only from inside the tap, so there the
 * file is fetched while `active` — normally from the HTTP cache — and shared
 * synchronously. Chromium keeps the tap's activation for seconds, so it
 * fetches on tap and nothing is downloaded just for opening the menu.
 */
export function useImageFileActions(
  active: boolean,
  imageUrl: string,
  imageName: string,
): ImageFileActions {
  const preparedRef = useRef<PreparedImage | null>(null)

  useEffect(() => {
    if (!active || !imageUrl || !sharingNeedsPreparedFile()) return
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

  const shareFile = useCallback(
    (failureMessage: string) => {
      const prepared = preparedRef.current?.url === imageUrl ? preparedRef.current : null
      let shared: Promise<void>
      if (prepared?.file) {
        shared = shareImageFile(prepared.file) // inside the tap
      } else {
        // Not downloaded yet. On WebKit, sharing after the await may be
        // refused (the tap's activation is spent): that is the toast below.
        if (prepared) prepared.claimed = true
        shared = (prepared?.promise ?? fetchImageFile(imageUrl, imageName)).then(shareImageFile)
      }
      shared.catch((error) => {
        if (!isShareCancelled(error)) toast.error(failureMessage)
      })
    },
    [imageUrl, imageName],
  )

  const save = useCallback(() => {
    // Never an <a download> on iOS: in the standalone PWA it opens a
    // full-screen preview with no way back to the app.
    if (savesViaShareSheet()) shareFile(t('reader.saveImageFailed'))
    else downloadImage(imageUrl, imageName)
  }, [shareFile, imageUrl, imageName])

  const share = useCallback(() => shareFile(t('reader.shareImageFailed')), [shareFile])

  return { save, share, canShare: canShareFiles() }
}
