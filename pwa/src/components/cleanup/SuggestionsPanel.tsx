'use client'

import { useEffect } from 'react'
import Link from 'next/link'
import useSWR from 'swr'
import { ChevronRight, Images } from 'lucide-react'
import { EmptyState } from '@/components/EmptyState'
import { LoadingSpinner } from '@/components/LoadingSpinner'
import { Pagination } from '@/components/Pagination'
import { Button, buttonVariants } from '@/components/ui/button'
import { api } from '@/lib/api'
import { galleryHref } from '@/lib/galleryRoutes'
import { t } from '@/lib/i18n'
import { sourceDisplayName } from '@/lib/sourceStyle'
import type { CleanupGallery } from '@/lib/types'
import { SensitivitySwitch } from './sensitivity'

const PAGE_SIZE = 50

interface SuggestionsPanelProps {
  minScore: number
  onMinScoreChange: (value: number) => void
  page: number
  onPageChange: (page: number) => void
  onOpen: (gallery: CleanupGallery) => void
}

/** Galleries with pending suggestions, most first. */
export function SuggestionsPanel({
  minScore,
  onMinScoreChange,
  page,
  onPageChange,
  onOpen,
}: SuggestionsPanelProps) {
  const { data: summary } = useSWR(['cleanup/summary', minScore], ([, score]) =>
    api.cleanup.summary(score),
  )
  const { data, error, isLoading, mutate } = useSWR(
    ['cleanup/galleries', minScore, page],
    ([, score, index]) =>
      api.cleanup.galleries({ min_score: score, offset: index * PAGE_SIZE, limit: PAGE_SIZE }),
  )

  // Deciding galleries can leave the current page past the end of the list.
  useEffect(() => {
    if (data && page > 0 && data.items.length === 0) onPageChange(page - 1)
  }, [data, page, onPageChange])

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <SensitivitySwitch value={minScore} onChange={onMinScoreChange} />
        {summary && summary.suggested_images > 0 && (
          <p className="text-sm text-vault-text-muted">
            {t('cleanup.suggestedSummary', {
              images: summary.suggested_images,
              galleries: summary.suggested_galleries,
            })}
          </p>
        )}
      </div>

      {error && !data ? (
        <div className="flex flex-col items-center gap-3 py-10">
          <p className="text-sm text-vault-text-muted">{t('common.failedToLoad')}</p>
          <Button onClick={() => void mutate()}>{t('common.retry')}</Button>
        </div>
      ) : isLoading || !data ? (
        <LoadingSpinner />
      ) : data.total === 0 ? (
        <div className="flex flex-col items-center">
          <EmptyState
            title={t('cleanup.noSuggestions')}
            description={t('cleanup.noSuggestionsHint')}
          />
          <Link href="/settings/api-tokens" className={buttonVariants({ className: 'min-h-11' })}>
            {t('cleanup.openTokens')}
          </Link>
        </div>
      ) : (
        <>
          <ul className="divide-y divide-vault-border overflow-hidden rounded-xl border border-vault-border bg-vault-card">
            {data.items.map((gallery) => (
              <li key={gallery.gallery_id} className="flex items-stretch">
                <button
                  type="button"
                  onClick={() => onOpen(gallery)}
                  className="flex min-h-14 min-w-0 flex-1 items-center gap-3 px-4 py-2 text-left hover:bg-vault-card-hover focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-vault-accent"
                >
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium text-vault-text">
                      {gallery.title || gallery.source_id}
                    </span>
                    <span className="block text-xs text-vault-text-muted">
                      {sourceDisplayName(gallery.source)}
                    </span>
                  </span>
                  <span className="shrink-0 text-sm text-vault-text-secondary">
                    {t('cleanup.galleryCount', { count: gallery.count })}
                  </span>
                  <ChevronRight size={18} aria-hidden className="shrink-0 text-vault-text-muted" />
                </button>
                <Link
                  href={galleryHref(gallery.source, gallery.source_id)}
                  aria-label={t('cleanup.viewGalleryLabel', {
                    title: gallery.title || gallery.source_id,
                  })}
                  title={t('reader.viewGallery')}
                  className="flex w-12 shrink-0 items-center justify-center border-l border-vault-border text-vault-text-muted hover:bg-vault-card-hover hover:text-vault-text focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-vault-accent"
                >
                  <Images size={18} aria-hidden />
                </Link>
              </li>
            ))}
          </ul>
          <Pagination page={page} total={data.total} pageSize={PAGE_SIZE} onChange={onPageChange} />
        </>
      )}
    </div>
  )
}
