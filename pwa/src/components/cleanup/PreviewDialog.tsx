'use client'

import { AppImage } from '@/components/AppImage'
import { Dialog } from '@/components/ui/dialog'
import { t } from '@/lib/i18n'
import type { CleanupImage } from '@/lib/types'

function Media({ image }: { image: CleanupImage }) {
  const className = 'mx-auto max-h-[70dvh] max-w-full object-contain'
  if (!image.file_path) {
    return <p className="text-sm text-vault-text-muted">{t('cleanup.noFile')}</p>
  }
  if (image.media_type === 'video') {
    return (
      <video
        src={image.file_path}
        poster={image.thumb_path ?? undefined}
        controls
        playsInline
        preload="metadata"
        className={className}
      />
    )
  }
  // A GIF must stay the original file: a resized copy loses the animation.
  if (image.media_type === 'gif') {
    return <img src={image.file_path} alt="" className={className} />
  }
  return <AppImage src={image.file_path} alt="" sizes="100vw" className={className} />
}

export function PreviewDialog({
  image,
  page,
  onClose,
}: {
  image: CleanupImage
  page: number
  onClose: () => void
}) {
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      title={t('cleanup.fullTitle', { page })}
      size="xl"
    >
      <Media image={image} />
      <p className="mt-3 text-sm text-vault-text-muted">
        {t('cleanup.score', { score: Math.round(image.score * 100) })}
        {image.reason ? ` · ${image.reason}` : ''}
      </p>
    </Dialog>
  )
}
