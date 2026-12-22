'use client'

import { useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { api } from '@/lib/api'
import { invalidateAfterCleanup } from '@/lib/cleanupCache'
import { formatBytes, t } from '@/lib/i18n'
import type { CleanupHiddenGallery } from '@/lib/types'

export interface PurgeTargets {
  /** Listing timestamp: images hidden after it are not deleted. */
  asOf: string
  galleries: CleanupHiddenGallery[]
}

interface Progress {
  done: number
  purged: number
  bytes: number
  skipped: number
  failures: { id: number; title: string; message: string }[]
}

const EMPTY: Progress = { done: 0, purged: 0, bytes: 0, skipped: 0, failures: [] }

/** Confirms, then purges gallery by gallery; can stop between two galleries. */
export function PurgeRunDialog({
  targets,
  onClose,
}: {
  targets: PurgeTargets
  onClose: () => void
}) {
  const [phase, setPhase] = useState<'confirm' | 'running' | 'done'>('confirm')
  const [progress, setProgress] = useState<Progress>(EMPTY)
  const [stopping, setStopping] = useState(false)
  const stopRef = useRef(false)
  const runningRef = useRef(false)
  const cancelRef = useRef<HTMLButtonElement>(null)

  // Leaving the page must not keep deleting unseen.
  useEffect(() => {
    stopRef.current = false
    return () => {
      stopRef.current = true
    }
  }, [])

  const { galleries, asOf } = targets
  const total = galleries.length
  const images = galleries.reduce((sum, item) => sum + item.count, 0)
  const bytes = galleries.reduce((sum, item) => sum + item.reclaimable_bytes, 0)

  const run = async () => {
    if (runningRef.current) return
    runningRef.current = true
    setPhase('running')
    let current = EMPTY
    for (const gallery of galleries) {
      if (stopRef.current) break
      try {
        const result = await api.explorer.purgeImages(gallery.gallery_id, {
          all_hidden: true,
          hidden_before: asOf,
          dry_run: false,
        })
        current = {
          ...current,
          done: current.done + 1,
          purged: current.purged + result.purged,
          bytes: current.bytes + result.reclaim_bytes,
          skipped:
            current.skipped +
            result.skipped_external +
            result.skipped_pending +
            result.skipped_missing,
        }
      } catch (error) {
        current = {
          ...current,
          done: current.done + 1,
          failures: [
            ...current.failures,
            {
              id: gallery.gallery_id,
              title: gallery.title || gallery.source_id,
              message: error instanceof Error ? error.message : t('common.errorOccurred'),
            },
          ],
        }
      }
      setProgress(current)
    }
    setPhase('done')
    await invalidateAfterCleanup()
  }

  const stop = () => {
    stopRef.current = true
    setStopping(true)
  }

  const remaining = total - progress.done

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      dismissible={phase !== 'running'}
      title={t('cleanup.purgeTitle')}
      initialFocus={cancelRef}
      footer={
        phase === 'confirm' ? (
          <>
            <Button ref={cancelRef} variant="ghost" className="min-h-11" onClick={onClose}>
              {t('common.cancel')}
            </Button>
            <Button variant="danger" className="min-h-11" onClick={() => void run()}>
              {t('cleanup.purgeConfirm')}
            </Button>
          </>
        ) : phase === 'running' ? (
          <Button className="min-h-11" disabled={stopping} onClick={stop}>
            {t(stopping ? 'cleanup.stopping' : 'cleanup.stop')}
          </Button>
        ) : (
          <Button className="min-h-11" onClick={onClose}>
            {t('common.close')}
          </Button>
        )
      }
    >
      <div className="space-y-3 text-sm" data-testid="purge-run">
        {phase === 'confirm' ? (
          <>
            {total === 1 && (
              <p className="truncate font-medium">{galleries[0].title || galleries[0].source_id}</p>
            )}
            <p>
              {t('cleanup.purgeScope', {
                galleries: total,
                images,
                bytes: formatBytes(bytes),
              })}
            </p>
            <p className="rounded-lg border border-red-500/40 bg-red-500/10 p-4 text-red-300">
              {t('explorer.purgeWarning')}
            </p>
          </>
        ) : (
          <>
            {phase === 'done' && (
              <p className="font-medium">
                {t(remaining > 0 ? 'cleanup.purgeStopped' : 'cleanup.purgeFinished')}
              </p>
            )}
            <progress
              className="h-2 w-full accent-vault-accent"
              value={progress.done}
              max={total}
              aria-label={t('cleanup.purgeTitle')}
            />
            <p aria-live="polite">{t('cleanup.purgeProgress', { done: progress.done, total })}</p>
            <p>
              {t('cleanup.purgeResult', {
                count: progress.purged,
                bytes: formatBytes(progress.bytes),
              })}
            </p>
            {progress.skipped > 0 && (
              <p>{t('cleanup.purgeSkipped', { count: progress.skipped })}</p>
            )}
            {phase === 'done' && remaining > 0 && (
              <p>{t('cleanup.purgeRemaining', { count: remaining })}</p>
            )}
            {progress.failures.length > 0 && (
              <div role="alert" className="text-red-300">
                <p>{t('cleanup.purgeFailed', { count: progress.failures.length })}</p>
                <ul className="mt-1 list-disc pl-5">
                  {progress.failures.map((failure) => (
                    <li key={failure.id} className="break-words">
                      {failure.title}: {failure.message}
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
