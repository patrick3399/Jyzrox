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
  const [opened, setOpened] = useState<CleanupGallery | null>(null)
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([])

  useEffect(() => {
    if (!isLoading && profile && !allowed) router.replace('/forbidden')
  }, [isLoading, profile, allowed, router])

  const tab: Tab = searchParams.get('tab') === 'hidden' ? 'hidden' : 'suggestions'
  const galleryId = Number(searchParams.get('gallery')) || 0
  // In the URL, so coming back from a gallery lands on the same page of the list.
  const listPage = Math.max(0, Math.trunc(Number(searchParams.get('page')) || 1) - 1)

  const changeListPage = useCallback(
    (next: number) => {
      const params = new URLSearchParams()
      if (tab === 'hidden') params.set('tab', 'hidden')
      if (next > 0) params.set('page', String(next + 1))
      const query = params.toString()
      router.replace(query ? `/cleanup?${query}` : '/cleanup', { scroll: false })
    },
    [router, tab],
  )

  const changeMinScore = (value: number) => {
    saveMinScore(value)
    setMinScore(value)
    if (galleryId === 0 && listPage > 0) changeListPage(0)
  }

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
              <HiddenPanel minScore={minScore} page={listPage} onPageChange={changeListPage} />
            ) : (
              <SuggestionsPanel
                minScore={minScore}
                onMinScoreChange={changeMinScore}
                page={listPage}
                onPageChange={changeListPage}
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
