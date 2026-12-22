'use client'

import { Suspense, useCallback, useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { useRouter, useSearchParams } from 'next/navigation'
import { HiddenPanel } from '@/components/cleanup/HiddenPanel'
import { SuggestionGalleryView } from '@/components/cleanup/SuggestionGalleryView'
import { SuggestionsPanel } from '@/components/cleanup/SuggestionsPanel'
import { loadMinScore, saveMinScore, DEFAULT_MIN_SCORE } from '@/components/cleanup/sensitivity'
import { PageContainer } from '@/components/layout/PageContainer'
import { PageHeader } from '@/components/layout/PageHeader'
import { LoadingSpinner } from '@/components/LoadingSpinner'
import { useLocale } from '@/components/LocaleProvider'
import { useProfile } from '@/hooks/useProfile'
import { useStoredState } from '@/hooks/useStoredState'
import { t } from '@/lib/i18n'
import { hasRole } from '@/lib/pageRegistry'
import type { CleanupGallery } from '@/lib/types'

const TABS = ['suggestions', 'hidden'] as const
type Tab = (typeof TABS)[number]

function CleanupPageInner() {
  useLocale()
  const router = useRouter()
  const searchParams = useSearchParams()
  const { data: profile, isLoading } = useProfile()
  const allowed = hasRole(profile?.role, 'member')
  const [minScore, setMinScore] = useStoredState(loadMinScore, DEFAULT_MIN_SCORE)
  const [galleryPage, setGalleryPage] = useState(0)
  const [opened, setOpened] = useState<CleanupGallery | null>(null)
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([])

  useEffect(() => {
    if (!isLoading && profile && !allowed) router.replace('/forbidden')
  }, [isLoading, profile, allowed, router])

  const changeMinScore = useCallback(
    (value: number) => {
      saveMinScore(value)
      setMinScore(value)
      setGalleryPage(0)
    },
    [setMinScore],
  )

  const tab: Tab = searchParams.get('tab') === 'hidden' ? 'hidden' : 'suggestions'
  const galleryId = Number(searchParams.get('gallery')) || 0

  const selectTab = (next: Tab) => {
    router.replace(next === 'hidden' ? '/cleanup?tab=hidden' : '/cleanup', { scroll: false })
  }
  const handleTabKey = (event: KeyboardEvent, index: number) => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
    event.preventDefault()
    const next = (index + (event.key === 'ArrowRight' ? 1 : TABS.length - 1)) % TABS.length
    tabRefs.current[next]?.focus()
    selectTab(TABS[next])
  }

  return (
    <PageContainer variant="secondary" className="space-y-4">
      <PageHeader title={t('cleanup.title')} spacing="none" />
      {!allowed ? (
        <LoadingSpinner />
      ) : galleryId > 0 ? (
        <SuggestionGalleryView
          key={galleryId}
          galleryId={galleryId}
          gallery={opened?.gallery_id === galleryId ? opened : null}
          minScore={minScore}
          onMinScoreChange={changeMinScore}
        />
      ) : (
        <>
          <div
            role="tablist"
            aria-label={t('cleanup.title')}
            className="flex gap-1 border-b border-vault-border"
          >
            {TABS.map((id, index) => (
              <button
                key={id}
                ref={(element) => {
                  tabRefs.current[index] = element
                }}
                id={`cleanup-tab-${id}`}
                type="button"
                role="tab"
                aria-selected={tab === id}
                aria-controls="cleanup-panel"
                tabIndex={tab === id ? 0 : -1}
                onClick={() => selectTab(id)}
                onKeyDown={(event) => handleTabKey(event, index)}
                className={`-mb-px min-h-11 border-b-2 px-4 text-sm font-medium focus-visible:outline-2 focus-visible:outline-vault-accent ${
                  tab === id
                    ? 'border-vault-accent text-vault-text'
                    : 'border-transparent text-vault-text-muted hover:text-vault-text'
                }`}
              >
                {t(id === 'hidden' ? 'cleanup.tabHidden' : 'cleanup.tabSuggestions')}
              </button>
            ))}
          </div>
          <div id="cleanup-panel" role="tabpanel" aria-labelledby={`cleanup-tab-${tab}`}>
            {tab === 'hidden' ? (
              <HiddenPanel minScore={minScore} />
            ) : (
              <SuggestionsPanel
                minScore={minScore}
                onMinScoreChange={changeMinScore}
                page={galleryPage}
                onPageChange={setGalleryPage}
                onOpen={(gallery) => {
                  setOpened(gallery)
                  router.push(`/cleanup?gallery=${gallery.gallery_id}`)
                }}
              />
            )}
          </div>
        </>
      )}
    </PageContainer>
  )
}

export default function CleanupPage() {
  return (
    <Suspense fallback={<LoadingSpinner />}>
      <CleanupPageInner />
    </Suspense>
  )
}
