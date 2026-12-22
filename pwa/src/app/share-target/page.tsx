'use client'

import { useSearchParams, useRouter } from 'next/navigation'
import { useState, useEffect, Suspense } from 'react'
import { Share2, Download, ArrowLeft, ExternalLink } from 'lucide-react'
import { toast } from 'sonner'
import { api } from '@/lib/api'
import { t } from '@/lib/i18n'
import { sourceDisplayName } from '@/lib/sourceStyle'

/** Host of a shared link, shown until the server has named the site. */
function hostLabel(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, '')
  } catch {
    return url
  }
}

function extractUrl(params: URLSearchParams): string | null {
  const url = params.get('url')
  if (url && url.startsWith('http')) return url
  const text = params.get('text') || ''
  const match = text.match(/https?:\/\/[^\s]+/)
  return match ? match[0] : null
}

function ShareTargetContent() {
  const searchParams = useSearchParams()
  const router = useRouter()

  const [downloading, setDownloading] = useState(false)
  const detectedUrl = extractUrl(searchParams)
  // The server's answer for the link it was asked about; a stale or failed
  // check leaves the host in place, and Download never waits for it.
  const [named, setNamed] = useState<{ url: string; name: string } | null>(null)
  const source = detectedUrl
    ? named?.url === detectedUrl
      ? named.name
      : hostLabel(detectedUrl)
    : null

  useEffect(() => {
    if (!detectedUrl) return
    let cancelled = false
    api.download
      .checkUrl(detectedUrl)
      .then((res) => {
        if (cancelled || !res.supported || !res.source_id || res.source_id === 'gallery_dl') return
        setNamed({ url: detectedUrl, name: sourceDisplayName(res.source_id) })
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [detectedUrl])

  // Auto-focus the download button when a URL is found
  useEffect(() => {
    if (detectedUrl) {
      document.title = t('share.title')
    }
  }, [detectedUrl])

  function onSuccess(result: { job_id?: string }) {
    toast.success(t('share.queued'))
    if (result.job_id && !result.job_id.startsWith('offline-')) {
      toast.info(t('share.queuedJob', { jobId: result.job_id }))
    }
    // Not smartBack: a share-sheet launch usually has a one-entry history, and
    // there closing the window returns the user to the app they shared from,
    // where smartBack would push a fallback route on top of it. router.back()
    // only runs when there is an entry to go back to.
    if (window.history.length > 1) {
      // eslint-disable-next-line no-restricted-syntax -- guarded by the history check above
      router.back()
    } else {
      window.close()
    }
  }

  async function handleDownload() {
    if (!detectedUrl) return
    setDownloading(true)
    try {
      onSuccess(await api.download.quickDownload(detectedUrl))
    } catch {
      try {
        onSuccess(await api.download.enqueue(detectedUrl))
      } catch (fallbackErr) {
        const message = fallbackErr instanceof Error ? fallbackErr.message : t('share.failed')
        toast.error(message)
        setDownloading(false)
      }
    }
  }

  return (
    <div className="min-h-screen bg-vault-bg flex items-center justify-center p-4">
      <div className="w-full max-w-md">
        {/* Header */}
        <div className="flex items-center gap-3 mb-6">
          <div className="p-2 rounded-lg bg-vault-accent">
            <Share2 className="w-5 h-5 text-vault-accent" />
          </div>
          <div>
            <h1 className="text-lg font-semibold text-white">{t('share.title')}</h1>
            <p className="text-sm text-vault-text-muted">{t('share.subtitle')}</p>
          </div>
        </div>

        {/* Card */}
        <div className="bg-vault-card border border-vault-border rounded-xl p-5 space-y-4">
          {detectedUrl ? (
            <>
              {/* Source badge */}
              <div className="flex items-center gap-2">
                <span className="text-xs text-vault-text-muted">{t('share.source')}:</span>
                <span className="text-xs font-medium px-2 py-0.5 rounded-full bg-vault-accent/20 text-vault-accent">
                  {source}
                </span>
              </div>

              {/* URL preview */}
              <div className="flex items-start gap-2 p-3 rounded-lg bg-vault-bg border border-vault-border">
                <ExternalLink className="w-4 h-4 mt-0.5 shrink-0 text-vault-text-muted" />
                <span className="text-sm text-white break-all line-clamp-3">{detectedUrl}</span>
              </div>

              {/* Actions */}
              <div className="flex gap-3 pt-1">
                <button
                  onClick={handleDownload}
                  disabled={downloading}
                  className="flex-1 flex items-center justify-center gap-2 px-4 py-3 rounded-lg bg-vault-accent hover:bg-vault-accent-hover disabled:opacity-60 disabled:cursor-not-allowed text-vault-accent-fg font-medium text-sm transition-colors"
                >
                  <Download className="w-4 h-4" />
                  {downloading ? t('share.downloading') : t('share.download')}
                </button>

                <button
                  onClick={() => router.push('/')}
                  disabled={downloading}
                  className="px-4 py-3 rounded-lg bg-vault-accent hover:bg-vault-border disabled:opacity-60 disabled:cursor-not-allowed text-vault-text-muted text-sm transition-colors"
                  aria-label={t('share.cancel')}
                >
                  <ArrowLeft className="w-4 h-4" />
                </button>
              </div>
            </>
          ) : (
            /* No URL state */
            <>
              <div className="text-center py-4 space-y-2">
                <p className="text-white font-medium">{t('share.noUrl')}</p>
                <p className="text-sm text-vault-text-muted">{t('share.noUrlHint')}</p>
              </div>

              <button
                onClick={() => router.push('/')}
                className="w-full flex items-center justify-center gap-2 px-4 py-3 rounded-lg bg-vault-accent hover:bg-vault-border text-vault-text-muted text-sm transition-colors"
              >
                <ArrowLeft className="w-4 h-4" />
                {t('share.cancel')}
              </button>
            </>
          )}
        </div>

        {/* View queue link — shown after a successful queue if user didn't redirect */}
        <p className="text-center mt-4">
          <button
            onClick={() => router.push('/queue')}
            className="text-xs text-vault-text-muted hover:text-white transition-colors underline underline-offset-2"
          >
            {t('share.viewQueue')}
          </button>
        </p>
      </div>
    </div>
  )
}

export default function ShareTargetPage() {
  return (
    <Suspense
      fallback={
        <div className="min-h-screen bg-vault-bg flex items-center justify-center">
          <div className="flex items-center gap-3 text-vault-text-muted">
            <Share2 className="w-5 h-5 animate-pulse" />
            <span className="text-sm">{t('common.loading')}</span>
          </div>
        </div>
      }
    >
      <ShareTargetContent />
    </Suspense>
  )
}
