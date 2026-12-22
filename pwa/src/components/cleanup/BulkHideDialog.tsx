'use client'

import { useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { api } from '@/lib/api'
import { invalidateAfterCleanup } from '@/lib/cleanupCache'
import { loadKept } from '@/lib/cleanupKept'
import { t } from '@/lib/i18n'
import type { CleanupGallery } from '@/lib/types'

const UNDO_CHUNK = 1000

export interface BulkHideTargets {
  /** Listing timestamp: suggestions made or changed after it are left alone. */
  asOf: string
  minScore: number
  /** Translated name of the level, e.g. "Strict". */
  level: string
  galleries: CleanupGallery[]
}

interface Failure {
  id: number
  title: string
  message: string
}

const failure = (gallery: CleanupGallery, error: unknown): Failure => ({
  id: gallery.gallery_id,
  title: gallery.title || gallery.source_id,
  message: error instanceof Error ? error.message : t('common.errorOccurred'),
})

/** Confirms, then hides gallery by gallery; can stop between two, and undo the whole run. */
export function BulkHideDialog({
  targets,
  onClose,
}: {
  targets: BulkHideTargets
  onClose: () => void
}) {
  const [phase, setPhase] = useState<'confirm' | 'hiding' | 'hidden' | 'undoing' | 'undone'>(
    'confirm',
  )
  const [done, setDone] = useState(0)
  const [hidden, setHidden] = useState<{ gallery: CleanupGallery; ids: number[] }[]>([])
  const [restored, setRestored] = useState(0)
  const [failures, setFailures] = useState<Failure[]>([])
  const [stopping, setStopping] = useState(false)
  const stopRef = useRef(false)
  const runningRef = useRef(false)
  const cancelRef = useRef<HTMLButtonElement>(null)

  // Leaving the page must not keep hiding unseen.
  useEffect(() => {
    stopRef.current = false
    return () => {
      stopRef.current = true
    }
  }, [])

  const { galleries, asOf, minScore, level } = targets
  const images = galleries.reduce((sum, item) => sum + item.count, 0)
  const hiddenCount = hidden.reduce((sum, item) => sum + item.ids.length, 0)
  const busy = phase === 'hiding' || phase === 'undoing'

  const hideAll = async () => {
    if (runningRef.current) return
    runningRef.current = true
    setPhase('hiding')
    for (const [index, gallery] of galleries.entries()) {
      if (stopRef.current) break
      try {
        const { hidden_ids } = await api.cleanup.hideSuggested(gallery.gallery_id, {
          min_score: minScore,
          suggested_before: asOf,
          // Switched to "keep" on the review screen but not submitted yet.
          except_ids: [...loadKept(gallery.gallery_id)],
        })
        if (hidden_ids.length > 0) setHidden((all) => [...all, { gallery, ids: hidden_ids }])
      } catch (error) {
        setFailures((all) => [...all, failure(gallery, error)])
      }
      setDone(index + 1)
    }
    runningRef.current = false
    setPhase('hidden')
    await invalidateAfterCleanup()
  }

  // Runs to the end even when the page is left: a half-undone batch helps nobody.
  const undoAll = async () => {
    if (runningRef.current) return
    runningRef.current = true
    setPhase('undoing')
    setDone(0)
    setFailures([])
    for (const [index, { gallery, ids }] of hidden.entries()) {
      try {
        for (let start = 0; start < ids.length; start += UNDO_CHUNK) {
          const result = await api.cleanup.undo(gallery.gallery_id, {
            restore_ids: ids.slice(start, start + UNDO_CHUNK),
            unkeep_ids: [],
          })
          setRestored((count) => count + result.restored)
        }
      } catch (error) {
        setFailures((all) => [...all, failure(gallery, error)])
      }
      setDone(index + 1)
    }
    runningRef.current = false
    setPhase('undone')
    await invalidateAfterCleanup()
  }

  const stop = () => {
    stopRef.current = true
    setStopping(true)
  }

  const undoView = phase === 'undoing' || phase === 'undone'
  const total = undoView ? hidden.length : galleries.length
  const remaining = phase === 'hidden' ? galleries.length - done : 0

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      dismissible={!busy}
      title={t('cleanup.bulkTitle')}
      initialFocus={cancelRef}
      footer={
        phase === 'confirm' ? (
          <>
            <Button ref={cancelRef} variant="ghost" className="min-h-11" onClick={onClose}>
              {t('common.cancel')}
            </Button>
            <Button variant="primary" className="min-h-11" onClick={() => void hideAll()}>
              {t('cleanup.bulkConfirm', { count: images })}
            </Button>
          </>
        ) : phase === 'hiding' ? (
          <Button className="min-h-11" disabled={stopping} onClick={stop}>
            {t(stopping ? 'cleanup.stopping' : 'cleanup.stop')}
          </Button>
        ) : phase === 'undoing' ? (
          <Button className="min-h-11" disabled>
            {t('cleanup.bulkUndoing')}
          </Button>
        ) : (
          <>
            {phase === 'hidden' && hiddenCount > 0 && (
              <Button variant="ghost" className="min-h-11" onClick={() => void undoAll()}>
                {t('cleanup.bulkUndo')}
              </Button>
            )}
            <Button className="min-h-11" onClick={onClose}>
              {t('common.close')}
            </Button>
          </>
        )
      }
    >
      <div className="space-y-3 text-sm" data-testid="bulk-hide">
        {phase === 'confirm' ? (
          <>
            <p>{t('cleanup.bulkScope', { level, galleries: galleries.length, images })}</p>
            <p className="text-vault-text-muted">{t('cleanup.bulkNote')}</p>
          </>
        ) : (
          <>
            {!busy && (
              <p className="font-medium">
                {t(remaining > 0 ? 'cleanup.purgeStopped' : 'cleanup.purgeFinished')}
              </p>
            )}
            <progress
              className="h-2 w-full accent-vault-accent"
              value={done}
              max={total}
              aria-label={t('cleanup.bulkTitle')}
            />
            <p aria-live="polite">{t('cleanup.purgeProgress', { done, total })}</p>
            <p>
              {undoView
                ? t('cleanup.bulkUndone', { count: restored })
                : t('cleanup.bulkResult', { count: hiddenCount })}
            </p>
            {remaining > 0 && <p>{t('cleanup.purgeRemaining', { count: remaining })}</p>}
            {failures.length > 0 && (
              <div role="alert" className="text-red-300">
                <p>{t('cleanup.purgeFailed', { count: failures.length })}</p>
                <ul className="mt-1 list-disc pl-5">
                  {failures.map((item) => (
                    <li key={item.id} className="break-words">
                      {item.title}: {item.message}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </>
        )}
      </div>
    </Dialog>
  )
}
