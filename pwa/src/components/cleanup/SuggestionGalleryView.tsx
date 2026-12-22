'use client'

import { useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import useSWR from 'swr'
import { toast } from 'sonner'
import { Images } from 'lucide-react'
import { BackButton } from '@/components/BackButton'
import { LoadingSpinner } from '@/components/LoadingSpinner'
import { Button } from '@/components/ui/button'
import { api } from '@/lib/api'
import { invalidateAfterCleanup } from '@/lib/cleanupCache'
import { loadKept, saveKept } from '@/lib/cleanupKept'
import { galleryHref } from '@/lib/galleryRoutes'
import { t } from '@/lib/i18n'
import { smartBack } from '@/lib/navBack'
import type { CleanupDecideResult, CleanupGallery, CleanupImage } from '@/lib/types'
import { PreviewDialog } from './PreviewDialog'
import { SensitivitySwitch } from './sensitivity'
import { SuggestionTile } from './SuggestionTile'

const BATCH_SIZE = 200
const TOAST_MS = 10_000

interface SuggestionGalleryViewProps {
  galleryId: number
  /** Known only when opened from the list; a reload has just the id. */
  gallery: CleanupGallery | null
  minScore: number
  onMinScoreChange: (value: number) => void
}

export function SuggestionGalleryView({
  galleryId,
  gallery,
  minScore,
  onMinScoreChange,
}: SuggestionGalleryViewProps) {
  const router = useRouter()
  // The choice is stored as exceptions, so every proposal starts selected for hiding.
  const [kept, setKept] = useState<ReadonlySet<number>>(() => loadKept(galleryId))
  const [busy, setBusy] = useState(false)
  const busyRef = useRef(false)
  const mounted = useRef(false)
  const [preview, setPreview] = useState<{ image: CleanupImage; page: number } | null>(null)

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  useEffect(() => saveKept(galleryId, kept), [galleryId, kept])

  // No focus revalidation: the grid must not change under the user's finger.
  const { data, error, isValidating, mutate } = useSWR(
    ['cleanup/images', galleryId, minScore],
    ([, id, score]) => api.cleanup.images(id, { min_score: score, limit: BATCH_SIZE }),
    { revalidateOnFocus: false, revalidateOnReconnect: false },
  )
  const items = data?.items ?? []
  const info = data?.gallery ?? gallery
  const keepIds = items.filter((image) => kept.has(image.image_id)).map((image) => image.image_id)
  const hideIds = items.filter((image) => !kept.has(image.image_id)).map((image) => image.image_id)

  const toggle = (imageId: number) => {
    if (busyRef.current) return
    setKept((current) => {
      const next = new Set(current)
      if (!next.delete(imageId)) next.add(imageId)
      return next
    })
  }

  const undo = async (result: CleanupDecideResult) => {
    try {
      await api.cleanup.undo(galleryId, {
        restore_ids: result.hidden_ids,
        unkeep_ids: result.kept_ids,
      })
    } catch {
      toast.error(t('cleanup.undoFailed'))
      return
    }
    if (mounted.current) setKept((current) => new Set([...current, ...result.kept_ids]))
    toast.success(t('cleanup.undone'))
    await invalidateAfterCleanup()
  }

  const decide = async () => {
    if (busyRef.current || !data || items.length === 0) return
    busyRef.current = true
    setBusy(true)
    try {
      const result = await api.cleanup.decide(galleryId, { hide_ids: hideIds, keep_ids: keepIds })
      const sent = new Set([...hideIds, ...keepIds])
      if (result.hidden_ids.length + result.kept_ids.length > 0) {
        toast.success(
          t('cleanup.decided', {
            hidden: result.hidden_ids.length,
            kept: result.kept_ids.length,
          }),
          {
            duration: TOAST_MS,
            action: { label: t('common.undo'), onClick: () => void undo(result) },
          },
        )
      }
      // Drop the decided tiles at once, so a failed reload cannot offer them again.
      await mutate(
        {
          ...data,
          total: Math.max(0, data.total - sent.size),
          items: items.filter((image) => !sent.has(image.image_id)),
        },
        { revalidate: false },
      )
      setKept((current) => new Set([...current].filter((id) => !sent.has(id))))
      void invalidateAfterCleanup({ keepImages: true })
      const next = await mutate()
      if (!mounted.current) return
      if (next?.total === 0) smartBack(router, '/cleanup')
      else window.scrollTo({ top: 0 })
    } catch {
      toast.error(t('cleanup.decideFailed'))
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }

  return (
    <div className="space-y-3">
      <BackButton fallback="/cleanup" />
      <div>
        <h2 className="text-base font-semibold text-vault-text">
          {info ? (
            <Link
              href={galleryHref(info.source, info.source_id)}
              title={t('reader.viewGallery')}
              className="group inline-flex min-h-11 max-w-full items-center gap-2 rounded focus-visible:outline-2 focus-visible:outline-vault-accent"
            >
              <span className="truncate underline decoration-vault-text-muted underline-offset-4 group-hover:decoration-vault-text">
                {info.title || info.source_id}
              </span>
              <Images size={18} aria-hidden className="shrink-0 text-vault-text-muted" />
            </Link>
          ) : (
            t('cleanup.untitledGallery', { id: galleryId })
          )}
        </h2>
        <p className="text-xs text-vault-text-muted">{t('cleanup.tileHint')}</p>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <SensitivitySwitch value={minScore} onChange={onMinScoreChange} disabled={busy} />
        {data && (
          <p className="text-sm text-vault-text-muted">
            {t('cleanup.galleryCount', { count: data.total })}
          </p>
        )}
      </div>

      {error && items.length === 0 ? (
        <div className="flex flex-col items-center gap-3 py-10">
          <p className="text-sm text-vault-text-muted">{t('common.failedToLoad')}</p>
          <Button onClick={() => void mutate()}>{t('common.retry')}</Button>
        </div>
      ) : !data || (items.length === 0 && isValidating) ? (
        <LoadingSpinner />
      ) : items.length === 0 ? (
        <div className="flex flex-col items-center gap-3 py-10">
          <p className="text-sm text-vault-text-muted">{t('cleanup.galleryDone')}</p>
          <Button className="min-h-11" onClick={() => smartBack(router, '/cleanup')}>
            {t('cleanup.backToList')}
          </Button>
        </div>
      ) : (
        <>
          <ul className="grid grid-cols-2 gap-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5">
            {items.map((image, index) => {
              const page = image.page_num ?? index + 1
              return (
                <SuggestionTile
                  key={image.image_id}
                  image={image}
                  page={page}
                  keep={kept.has(image.image_id)}
                  onToggle={() => toggle(image.image_id)}
                  onPreview={() => setPreview({ image, page })}
                />
              )
            })}
          </ul>
          {/* The right margin keeps the bar clear of the fixed back button. */}
          <div className="sticky bottom-[calc(4.5rem+var(--sab))] z-30 mr-16 rounded-xl border border-vault-border bg-vault-card p-2 shadow-vault-popup lg:bottom-4 2xl:mr-0">
            <Button
              variant="primary"
              className="h-auto min-h-12 w-full whitespace-normal py-2"
              disabled={busy || isValidating}
              onClick={() => void decide()}
            >
              {t('cleanup.decideButton', { hide: hideIds.length, keep: keepIds.length })}
            </Button>
          </div>
        </>
      )}

      {preview && (
        <PreviewDialog image={preview.image} page={preview.page} onClose={() => setPreview(null)} />
      )}
    </div>
  )
}
