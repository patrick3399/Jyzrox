'use client'

import Link from 'next/link'
import useSWR from 'swr'
import { useState, useCallback, useEffect } from 'react'
import { ArrowRight, BookMarked, LayoutList, LayoutGrid } from 'lucide-react'
import { api } from '@/lib/api'
import { dashboardQueueHref } from '@/lib/downloadJobFilters'
import { t } from '@/lib/i18n'
import { SkeletonGrid } from '@/components/Skeleton'
import { EmptyState } from '@/components/EmptyState'
import type { DownloadJob } from '@/lib/types'
import {
  ALL_DASHBOARD_LINKS,
  loadDashboardConfig,
  DASHBOARD_LINKS_CONFIG_KEY,
} from '@/components/DashboardLinksConfig'
import { useStoredState } from '@/hooks/useStoredState'
import { passesFeatureFlag } from '@/lib/pageRegistry'
import { useWsConnection } from '@/lib/ws'
import { pollingRefreshInterval } from '@/lib/wsPolling'
import { PageContainer } from '@/components/layout/PageContainer'
import { PageHeader } from '@/components/layout/PageHeader'
import { Button } from '@/components/ui/button'
import { SystemAlerts, GalleryThumb } from '@/components/dashboard/DashboardWidgets'

const COMPACT_LINKS_KEY = 'dashboard_compact_links'

function DashboardInner() {
  const { connected } = useWsConnection()

  const { data: libraryData, isLoading: libraryLoading } = useSWR('dashboard/recent', () =>
    api.library.getGalleries({ limit: 12, sort: 'added_at' }),
  )

  const { data: jobsData } = useSWR(
    'dashboard/jobs',
    () => api.download.getJobs({ active_only: true, limit: 5 }),
    {
      // Event-driven while connected (see wsInvalidation.tsx); poll as a fallback when WS is down.
      refreshInterval: pollingRefreshInterval(connected, 5000),
      dedupingInterval: 3000,
      focusThrottleInterval: 10000,
    },
  )

  const { data: alertsData, mutate: mutateAlerts } = useSWR(
    'dashboard/alerts',
    () => api.settings.getAlerts(),
    {
      revalidateOnFocus: false,
      dedupingInterval: 60000,
    },
  )

  const alerts = alertsData?.alerts ?? []

  const dismissAlert = useCallback(
    (message: string) => {
      void mutateAlerts(
        (current) => ({ alerts: (current?.alerts ?? []).filter((alert) => alert !== message) }),
        { revalidate: false },
      )
      void api.settings.dismissAlert(message).catch(() => {
        void mutateAlerts()
      })
    },
    [mutateAlerts],
  )

  // The server already filters to queued/running/paused jobs.
  const activeJobs = jobsData?.jobs ?? []
  const activeJobsTotal = jobsData?.total ?? activeJobs.length

  // Quick links config — user-customisable via Settings > Dashboard Quick Links
  const [quickLinks, setQuickLinks] = useStoredState(loadDashboardConfig, ALL_DASHBOARD_LINKS)
  const { data: features } = useSWR('settings/features', () => api.settings.getFeatures(), {
    revalidateOnFocus: false,
    dedupingInterval: 300000,
  })
  const visibleQuickLinks = quickLinks.filter((link) => passesFeatureFlag(link, features))

  useEffect(() => {
    function onStorage(e: StorageEvent) {
      if (e.key === DASHBOARD_LINKS_CONFIG_KEY) {
        setQuickLinks(loadDashboardConfig())
      }
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [setQuickLinks])

  // Compact links state — persisted to localStorage.
  // Default: compact on mobile (< lg = 1024px), expanded on desktop.
  const [compactLinks, setCompactLinks] = useState<boolean>(false)

  useEffect(() => {
    const stored = localStorage.getItem(COMPACT_LINKS_KEY)
    if (stored !== null) {
      setCompactLinks(stored === 'true')
    } else {
      setCompactLinks(window.innerWidth < 1024)
    }
  }, [])

  const toggleCompactLinks = useCallback(() => {
    setCompactLinks((prev) => {
      const next = !prev
      try {
        localStorage.setItem(COMPACT_LINKS_KEY, String(next))
      } catch {
        /* noop */
      }
      return next
    })
  }, [])

  return (
    <div className="space-y-8">
      {/* Header */}
      <PageHeader title={t('dashboard.title')} spacing="none" />

      {/* System Alerts */}
      {alerts.length > 0 && <SystemAlerts alerts={alerts} onDismiss={dismissAlert} />}

      {/* Quick Links */}
      <div>
        {/* Section header with toggle */}
        <div className="flex items-center justify-between mb-2">
          <h2 className="text-sm font-semibold text-vault-text-muted uppercase tracking-wide">
            {t('dashboard.quickLinks.title')}
          </h2>
          <Button
            variant="ghost"
            size="icon-sm"
            onClick={toggleCompactLinks}
            aria-label={
              compactLinks
                ? t('dashboard.quickLinks.expandedView')
                : t('dashboard.quickLinks.compactView')
            }
            title={
              compactLinks
                ? t('dashboard.quickLinks.expandedView')
                : t('dashboard.quickLinks.compactView')
            }
          >
            {compactLinks ? <LayoutList size={15} /> : <LayoutGrid size={15} />}
          </Button>
        </div>

        {/* Grid — animates between compact and expanded */}
        <div
          className={`grid gap-2 transition-all duration-200 ${
            compactLinks
              ? 'grid-cols-4 sm:grid-cols-5 md:grid-cols-7 lg:grid-cols-9 xl:grid-cols-10'
              : 'grid-cols-3 sm:grid-cols-4 md:grid-cols-5 lg:grid-cols-6 xl:grid-cols-7'
          }`}
        >
          {visibleQuickLinks.map((link) => {
            const Icon = link.icon
            if (compactLinks) {
              return (
                <Link
                  key={link.href}
                  href={link.href}
                  className="bg-vault-card border border-vault-border rounded-lg p-2 hover:border-vault-border-hover hover:bg-vault-card-hover transition-colors group flex flex-col items-center gap-1.5"
                  title={link.descKey ? t(link.descKey) : t(link.labelKey)}
                >
                  <Icon
                    size={18}
                    className="text-vault-text-muted group-hover:text-vault-accent transition-colors shrink-0"
                  />
                  <p className="text-[10px] text-vault-text-secondary text-center leading-tight font-medium line-clamp-2">
                    {t(link.labelKey)}
                  </p>
                </Link>
              )
            }
            return (
              <Link
                key={link.href}
                href={link.href}
                className="bg-vault-card border border-vault-border rounded-lg p-3 lg:p-4 hover:border-vault-border-hover hover:bg-vault-card-hover transition-colors group flex flex-col items-center lg:items-start gap-1"
              >
                <Icon
                  size={20}
                  className="text-vault-text-muted group-hover:text-vault-accent transition-colors lg:hidden"
                />
                <div className="hidden lg:flex items-center gap-2 mb-1">
                  <Icon
                    size={16}
                    className="text-vault-text-muted group-hover:text-vault-accent transition-colors"
                  />
                  <p className="font-medium text-sm">{t(link.labelKey)}</p>
                </div>
                <p className="text-xs text-vault-text-secondary text-center lg:text-left font-medium lg:font-normal lg:hidden">
                  {t(link.labelKey)}
                </p>
                <p className="text-xs text-vault-text-muted hidden lg:block">
                  {link.descKey ? t(link.descKey) : ''}
                </p>
              </Link>
            )
          })}
        </div>
      </div>

      {/* Active Downloads */}
      {activeJobs.length > 0 && (
        <div>
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-sm font-semibold text-vault-text-muted uppercase tracking-wide">
              {t('dashboard.activeDownloads')} ({activeJobsTotal})
            </h2>
            <Link
              href={dashboardQueueHref(activeJobs)}
              className="flex items-center gap-1 text-xs text-vault-accent hover:text-vault-accent/80 transition-colors"
            >
              {t('dashboard.viewAll')} <ArrowRight size={12} />
            </Link>
          </div>
          <div className="space-y-2">
            {activeJobs.map((job: DownloadJob) => (
              <div
                key={job.id}
                className="bg-vault-card border border-vault-border rounded-lg px-4 py-3 flex items-center justify-between gap-3"
              >
                <p className="text-sm text-vault-text-secondary truncate">{job.url}</p>
                <span
                  className={`shrink-0 text-xs font-medium px-2 py-0.5 rounded border ${
                    job.status === 'running'
                      ? 'bg-blue-500/10 border-blue-500/30 text-blue-400'
                      : 'bg-yellow-500/10 border-yellow-500/30 text-yellow-400'
                  }`}
                >
                  {job.status}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Recently Added */}
      <div>
        <div className="flex items-center justify-between mb-4">
          <h2 className="text-sm font-semibold text-vault-text-muted uppercase tracking-wide">
            {t('dashboard.recentlyAdded')}
            {libraryData && (
              <span className="ml-2 text-vault-text-muted/60 normal-case font-normal">
                ({(libraryData.total ?? 0).toLocaleString()} {t('dashboard.total')})
              </span>
            )}
          </h2>
          <Link
            href="/library"
            className="flex items-center gap-1 text-xs text-vault-accent hover:text-vault-accent/80 transition-colors"
          >
            {t('dashboard.viewLibrary')} <ArrowRight size={12} />
          </Link>
        </div>

        {libraryLoading && <SkeletonGrid count={12} />}

        {!libraryLoading && libraryData && libraryData.galleries.length === 0 && (
          <EmptyState
            icon={BookMarked}
            title={t('dashboard.noGalleries')}
            description={t('dashboard.noGalleriesHint')}
          />
        )}

        {!libraryLoading && libraryData && libraryData.galleries.length > 0 && (
          <div className="grid grid-cols-3 sm:grid-cols-4 md:grid-cols-6 lg:grid-cols-8 xl:grid-cols-10 2xl:grid-cols-12 gap-3">
            {libraryData.galleries.map((gallery) => (
              <GalleryThumb key={gallery.id} gallery={gallery} />
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

export default function Dashboard() {
  return (
    <PageContainer>
      <DashboardInner />
    </PageContainer>
  )
}
