'use client'

import { Check, EyeOff, FileImage, Maximize2 } from 'lucide-react'
import { AppImage } from '@/components/AppImage'
import { MediaBadge } from '@/components/MediaBadge'
import { useLongPress } from '@/hooks/useLongPress'
import { t } from '@/lib/i18n'
import type { CleanupImage } from '@/lib/types'

interface SuggestionTileProps {
  image: CleanupImage
  /** Position shown to the user when the image has no page number. */
  page: number
  keep: boolean
  onToggle: () => void
  onPreview: () => void
}

/**
 * One proposal. The whole tile toggles hide/keep (pressed = hide); the corner
 * button and a long press open the full image without changing the choice.
 */
export function SuggestionTile({ image, page, keep, onToggle, onPreview }: SuggestionTileProps) {
  const longPress = useLongPress({ onLongPress: onPreview })

  return (
    <li
      data-testid="suggestion-tile"
      data-image-id={image.image_id}
      data-state={keep ? 'keep' : 'hide'}
      className="relative"
    >
      <button
        type="button"
        aria-pressed={!keep}
        aria-label={t('cleanup.tileLabel', { page })}
        onClick={onToggle}
        {...longPress}
        className={`block w-full select-none overflow-hidden rounded-lg border-4 bg-vault-card outline-none [-webkit-touch-callout:none] focus-visible:ring-2 focus-visible:ring-vault-accent focus-visible:ring-offset-2 focus-visible:ring-offset-vault-bg ${
          keep ? 'border-vault-success' : 'border-vault-danger'
        }`}
      >
        <span className="relative block aspect-square bg-vault-bg-secondary">
          {image.thumb_path ? (
            <AppImage
              src={image.thumb_path}
              srcSet={image.thumb_srcset ?? undefined}
              alt=""
              loading="lazy"
              draggable={false}
              className="h-full w-full object-contain"
            />
          ) : (
            <span className="flex h-full w-full items-center justify-center text-vault-text-muted">
              <FileImage size={40} />
            </span>
          )}
          <span className="absolute bottom-1 right-1">
            <MediaBadge mediaType={image.media_type} duration={null} />
          </span>
        </span>
        <span
          aria-hidden
          className={`flex h-8 items-center justify-center gap-1.5 text-sm font-semibold text-white ${
            keep ? 'bg-vault-success' : 'bg-vault-danger'
          }`}
        >
          {keep ? <Check size={16} /> : <EyeOff size={16} />}
          {t(keep ? 'cleanup.willKeep' : 'cleanup.willHide')}
        </span>
      </button>
      <button
        type="button"
        aria-label={t('cleanup.viewFull', { page })}
        onClick={onPreview}
        className="absolute right-1 top-1 flex size-11 items-center justify-center rounded-lg bg-black/65 text-white outline-none hover:bg-black/85 focus-visible:ring-2 focus-visible:ring-vault-accent"
      >
        <Maximize2 size={18} />
      </button>
    </li>
  )
}
