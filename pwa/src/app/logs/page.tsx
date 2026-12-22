'use client'

import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { useRouter } from 'next/navigation'
import { useProfile } from '@/hooks/useProfile'
import { t } from '@/lib/i18n'
import { useLocale } from '@/components/LocaleProvider'
import { PageContainer } from '@/components/layout/PageContainer'
import { PageHeader } from '@/components/layout/PageHeader'
import { LoadingSpinner } from '@/components/LoadingSpinner'
import { ActivityFeed } from '@/components/logs/ActivityFeed'
import { IssuesView } from '@/components/logs/IssuesView'
import { TraceView } from '@/components/logs/TraceView'
import type { TraceUiFilters } from '@/lib/trace'

const TABS = ['activity', 'issues', 'trace'] as const
type Tab = (typeof TABS)[number]

function nextTab(key: string, index: number): number | null {
  if (key === 'ArrowRight') return (index + 1) % TABS.length
  if (key === 'ArrowLeft') return (index - 1 + TABS.length) % TABS.length
  if (key === 'Home') return 0
  if (key === 'End') return TABS.length - 1
  return null
}

export default function LogsPage() {
  useLocale()
  const router = useRouter()
  const { data: profile } = useProfile()
  const role = profile?.role
  const [tab, setTab] = useState<Tab>('activity')
  // Held here so a request id clicked in another tab, and the filters, survive tab switches.
  const [traceFilters, setTraceFilters] = useState<TraceUiFilters>({ stream: 'http' })
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([])

  useEffect(() => {
    if (role && role !== 'admin') router.replace('/')
  }, [role, router])

  if (role && role !== 'admin') return null

  function showRequest(rid: string) {
    setTraceFilters((filters) => ({ stream: filters.stream, rid }))
    setTab('trace')
  }

  function handleTabKey(e: KeyboardEvent, index: number) {
    const next = nextTab(e.key, index)
    const id = next === null ? undefined : TABS[next]
    if (next === null || !id) return
    e.preventDefault()
    setTab(id)
    tabRefs.current[next]?.focus()
  }

  return (
    <PageContainer variant="secondary" className="space-y-4">
      <PageHeader title={t('logs.title')} spacing="none" />
      {/* Every tab reads admin-only endpoints, so nothing mounts until the role is known. */}
      {role !== 'admin' ? (
        <LoadingSpinner />
      ) : (
        <>
          <div
            role="tablist"
            aria-label={t('logs.title')}
            className="flex gap-1 border-b border-vault-border"
          >
            {TABS.map((id, index) => (
              <button
                key={id}
                ref={(el) => {
                  tabRefs.current[index] = el
                }}
                id={`logs-tab-${id}`}
                type="button"
                role="tab"
                aria-selected={tab === id}
                aria-controls={`logs-panel-${id}`}
                tabIndex={tab === id ? 0 : -1}
                onClick={() => setTab(id)}
                onKeyDown={(e) => handleTabKey(e, index)}
                className={`min-h-11 px-4 text-sm font-medium -mb-px border-b-2 ${
                  tab === id
                    ? 'border-vault-accent text-vault-text'
                    : 'border-transparent text-vault-text-muted hover:text-vault-text'
                }`}
              >
                {t(`logs.tab.${id}`)}
              </button>
            ))}
          </div>
          {TABS.map((id) => (
            <div
              key={id}
              id={`logs-panel-${id}`}
              role="tabpanel"
              aria-labelledby={`logs-tab-${id}`}
              hidden={tab !== id}
            >
              {tab !== id ? null : id === 'activity' ? (
                <ActivityFeed onRid={showRequest} />
              ) : id === 'issues' ? (
                <IssuesView />
              ) : (
                <TraceView filters={traceFilters} onFiltersChange={setTraceFilters} />
              )}
            </div>
          ))}
        </>
      )}
    </PageContainer>
  )
}
