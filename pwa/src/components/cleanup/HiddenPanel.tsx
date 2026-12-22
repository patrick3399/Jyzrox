'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import useSWR from 'swr'
import { toast } from 'sonner'
import { Trash2 } from 'lucide-react'
import { EmptyState } from '@/components/EmptyState'
import { LoadingSpinner } from '@/components/LoadingSpinner'
import { Pagination } from '@/components/Pagination'
import { Button } from '@/components/ui/button'
import { api } from '@/lib/api'
import { galleryHref } from '@/lib/galleryRoutes'
import { formatBytes, t } from '@/lib/i18n'
import { sourceDisplayName } from '@/lib/sourceStyle'
import type { CleanupHiddenGallery } from '@/lib/types'
import { PurgeRunDialog, type PurgeTargets } from './PurgeRunDialog'

const PAGE_SIZE = 50

/**
 * Every gallery of the listing, not only the page on screen. Collected before
 * anything is deleted, because the listing shrinks as galleries are purged.
 */
async function collectAll(): Promise<PurgeTargets> {
  const galleries = new Map<number, CleanupHiddenGallery>()
  let asOf = ''
  let offset = 0
  for (;;) {
    const page = await api.cleanup.hidden({ offset, limit: PAGE_SIZE })
    // The first timestamp is the earliest, so nothing hidden later is included.
    asOf ||= page.as_of
    for (const item of page.items) galleries.set(item.gallery_id, item)
    offset += page.items.length
    if (page.items.length === 0 || offset >= page.total) break
  }
  return { asOf, galleries: [...galleries.values()] }
}

interface HiddenPanelProps {
  minScore: number
  page: number
  onPageChange: (page: number) => void
}

export function HiddenPanel({ minScore, page, onPageChange }: HiddenPanelProps) {
  const [targets, setTargets] = useState<PurgeTargets | null>(null)
  const [collecting, setCollecting] = useState(false)
  const { data: summary } = useSWR(['cleanup/summary', minScore], ([, score]) =>
    api.cleanup.summary(score),
  )
  const { data, error, isLoading, mutate } = useSWR(['cleanup/hidden', page], ([, index]) =>
    api.cleanup.hidden({ offset: index * PAGE_SIZE, limit: PAGE_SIZE }),
  )

  useEffect(() => {
    if (data && page > 0 && data.items.length === 0) onPageChange(page - 1)
  }, [data, page, onPageChange])

  const deleteAll = async () => {
    setCollecting(true)
    try {
      const all = await collectAll()
      if (all.galleries.length > 0) setTargets(all)
    } catch {
      toast.error(t('common.failedToLoad'))
    } finally {
      setCollecting(false)
    }
  }

  return (
    <div className="space-y-4">
      {error && !data ? (
        <div className="flex flex-col items-center gap-3 py-10">
          <p className="text-sm text-vault-text-muted">{t('common.failedToLoad')}</p>
          <Button onClick={() => void mutate()}>{t('common.retry')}</Button>
        </div>
      ) : isLoading || !data ? (
        <LoadingSpinner />
      ) : data.total === 0 ? (
        <EmptyState title={t('cleanup.noHidden')} />
      ) : (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm text-vault-text-muted">
              {summary &&
                t('cleanup.hiddenSummary', {
                  images: summary.hidden_images,
                  bytes: formatBytes(summary.hidden_reclaimable_bytes),
                })}
            </p>
            <Button
              variant="danger"
              className="min-h-11"
              disabled={collecting}
              onClick={() => void deleteAll()}
            >
              <Trash2 size={16} aria-hidden />
              {collecting ? t('common.loading') : t('cleanup.deleteAll')}
            </Button>
          </div>
          <ul className="divide-y divide-vault-border overflow-hidden rounded-xl border border-vault-border bg-vault-card">
            {data.items.map((gallery) => {
              const title = gallery.title || gallery.source_id
              return (
                <li key={gallery.gallery_id} className="flex items-center gap-3 px-4 py-2">
                  <Link
                    href={galleryHref(gallery.source, gallery.source_id)}
                    aria-label={t('cleanup.viewGalleryLabel', { title })}
                    className="group flex min-h-11 min-w-0 flex-1 flex-col justify-center rounded focus-visible:outline-2 focus-visible:outline-vault-accent"
                  >
                    <span className="block truncate text-sm font-medium text-vault-text group-hover:underline">
                      {title}
                    </span>
                    <span className="block text-xs text-vault-text-muted">
                      {[
                        sourceDisplayName(gallery.source),
                        t('cleanup.galleryCount', { count: gallery.count }),
                        formatBytes(gallery.reclaimable_bytes),
                      ].join(' · ')}
                    </span>
                  </Link>
                  <Button
                    variant="ghost"
                    className="min-h-11 shrink-0 text-red-400 hover:text-red-300"
                    aria-label={t('cleanup.deleteGalleryLabel', { title })}
                    onClick={() => setTargets({ asOf: data.as_of, galleries: [gallery] })}
                  >
                    {t('cleanup.delete')}
                  </Button>
                </li>
              )
            })}
          </ul>
          <Pagination page={page} total={data.total} pageSize={PAGE_SIZE} onChange={onPageChange} />
        </>
      )}

      {targets && <PurgeRunDialog targets={targets} onClose={() => setTargets(null)} />}
    </div>
  )
}
