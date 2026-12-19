'use client'

import { Film } from 'lucide-react'

import { formatDuration } from '@/components/explorer/shared'
import { t } from '@/lib/i18n'

interface MediaBadgeProps {
  mediaType: string
  /** Seconds; null until the worker has processed the file. */
  duration: number | null
}

/** Marks a thumbnail whose page is a video or GIF. Renders nothing for images. */
export function MediaBadge({ mediaType, duration }: MediaBadgeProps) {
  if (mediaType === 'video') {
    return (
      <span
        data-testid="image-video-badge"
        className="inline-flex items-center gap-1 rounded bg-black/70 px-1.5 py-0.5 text-[10px] font-medium text-white"
      >
        <Film size={11} />
        {duration != null ? formatDuration(duration) : t('explorer.mediaVideo')}
      </span>
    )
  }
  if (mediaType === 'gif') {
    return (
      <span
        data-testid="image-gif-badge"
        className="rounded bg-black/70 px-1.5 py-0.5 text-[10px] font-medium text-white"
      >
        GIF
      </span>
    )
  }
  return null
}
