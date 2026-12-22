'use client'

import { useEffect, useMemo, useState } from 'react'
import { useSWRConfig } from 'swr'
import useSWRInfinite from 'swr/infinite'
import { toast } from 'sonner'
import { Radio, SlidersHorizontal, Trash2, X } from 'lucide-react'
import { api } from '@/lib/api'
import { t } from '@/lib/i18n'
import {
  activeFilterCount,
  matchesLogEntry,
  scanState,
  telemetryErrorKind,
  traceQuery,
  type TraceUiFilters,
} from '@/lib/trace'
import { useLogStream } from '@/hooks/useLogs'
import { useLocale } from '@/components/LocaleProvider'
import type { TraceEntry, TracePage, TraceStream } from '@/lib/types'
import { AlertDialog } from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { ISSUES_KEY } from './IssuesView'
import { LogsEmpty, TelemetryError } from './logShared'
import { TraceFilters } from './TraceFilters'
import { TraceRow } from './TraceRow'

const STREAMS: TraceStream[] = ['http', 'job', 'log']
const PAGE_SIZE = 100
const LIVE_REFRESH_MS = 5000
const DEBOUNCE_MS = 300

type TraceKey = readonly ['logs/trace', Record<string, string>]

export function TraceView({
  filters,
  onFiltersChange,
}: {
  filters: TraceUiFilters
  onFiltersChange: (filters: TraceUiFilters) => void
}) {
  useLocale()
  const [applied, setApplied] = useState(filters)
  const [live, setLive] = useState(false)
  const [filtersOpen, setFiltersOpen] = useState(false)
  const [confirmClear, setConfirmClear] = useState(false)
  const [clearing, setClearing] = useState(false)
  const { streamedLogs, clearStream } = useLogStream()
  const { mutate: mutateKey } = useSWRConfig()

  useEffect(() => {
    const timer = setTimeout(() => setApplied(filters), DEBOUNCE_MS)
    return () => clearTimeout(timer)
  }, [filters])

  const getKey = (index: number, prev: TracePage<TraceEntry> | null): TraceKey | null => {
    if (prev && !prev.next_before) return null
    const before = index === 0 ? undefined : (prev?.next_before ?? undefined)
    return ['logs/trace', { ...traceQuery({ ...applied, before }), limit: String(PAGE_SIZE) }]
  }
  const polling = live && applied.stream !== 'log'
  const { data, error, size, setSize, mutate } = useSWRInfinite<TracePage<TraceEntry>>(
    getKey,
    ([, query]: TraceKey) => api.logs.trace(query),
    {
      refreshInterval: polling ? LIVE_REFRESH_MS : 0,
      revalidateOnFocus: false,
      revalidateOnMount: true,
      // Refetching page one would move every older cursor; only polling needs it.
      revalidateFirstPage: polling,
    },
  )

  const tailing = live && applied.stream === 'log'
  const items = useMemo(() => {
    const fetched = data?.flatMap((page) => page.items) ?? []
    if (!tailing) return fetched
    const seen = new Set(fetched.map((entry) => entry.id))
    const fresh = streamedLogs.filter(
      (entry) => !seen.has(entry.id) && matchesLogEntry(entry, applied),
    )
    return [...fresh, ...fetched]
  }, [data, tailing, streamedLogs, applied])

  const state = scanState(data ?? [])
  const loadingMore = !error && !!data && size > data.length
  const count = activeFilterCount(filters)
  const { rid } = filters

  const toggleLive = () => {
    if (!live) {
      clearStream()
      setSize(1)
    }
    setLive(!live)
    mutate()
  }

  const clear = async () => {
    setClearing(true)
    try {
      await api.logs.clear()
      clearStream()
      await setSize(1)
      await mutate()
      mutateKey(ISSUES_KEY, undefined)
      toast.success(t('logs.cleared'))
      setConfirmClear(false)
    } catch (err) {
      const kind = telemetryErrorKind(err)
      toast.error(t(kind === 'failed' ? 'common.error' : 'logs.telemetryUnavailable'))
    } finally {
      setClearing(false)
    }
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label={t('logs.streamLabel')} className="flex gap-1">
          {STREAMS.map((stream) => (
            <button
              key={stream}
              type="button"
              aria-pressed={filters.stream === stream}
              onClick={() => onFiltersChange({ stream, rid })}
              className={`min-h-10 sm:min-h-8 px-2.5 sm:px-3 rounded-lg text-xs font-medium border ${
                filters.stream === stream
                  ? 'border-vault-accent/40 bg-vault-accent/15 text-vault-accent'
                  : 'border-vault-border bg-vault-input text-vault-text-secondary hover:text-vault-text'
              }`}
            >
              {t(`logs.stream.${stream}`)}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-1 sm:gap-2 ml-auto">
          <Button
            variant="secondary"
            size="sm"
            aria-expanded={filtersOpen}
            aria-label={t('logs.filters')}
            onClick={() => setFiltersOpen(!filtersOpen)}
            className="h-10 sm:hidden"
          >
            <SlidersHorizontal size={14} />
            {count > 0 && <span className="tabular-nums">{count}</span>}
          </Button>
          <Button
            variant="secondary"
            size="sm"
            aria-pressed={live}
            aria-label={t('logs.realTime')}
            onClick={toggleLive}
            className={`h-10 sm:h-8 ${live ? 'border-vault-success/40 text-vault-success' : ''}`}
          >
            <Radio size={14} />
            <span className="hidden sm:inline">{t('logs.realTime')}</span>
          </Button>
          <Button
            variant="secondary"
            size="sm"
            aria-label={t('logs.clearLogs')}
            onClick={() => setConfirmClear(true)}
            className="h-10 sm:h-8 hover:text-vault-danger"
          >
            <Trash2 size={14} />
            <span className="hidden sm:inline">{t('logs.clearLogs')}</span>
          </Button>
        </div>
      </div>

      <div
        className={`${filtersOpen ? 'grid' : 'hidden'} grid-cols-2 gap-2 sm:flex sm:flex-wrap sm:items-center`}
      >
        <TraceFilters
          filters={filters}
          onChange={(patch) => onFiltersChange({ ...filters, ...patch })}
        />
      </div>

      {rid && (
        <button
          type="button"
          onClick={() => onFiltersChange({ ...filters, rid: undefined })}
          aria-label={t('logs.removeRidFilter')}
          className="inline-flex max-w-full min-h-10 items-center gap-2 px-3 rounded-lg text-xs font-mono border border-vault-accent/40 bg-vault-accent/10 text-vault-accent"
        >
          <span className="truncate">rid={rid}</span>
          <X size={14} className="shrink-0" />
        </button>
      )}

      {error && <TelemetryError error={error} onRetry={() => mutate()} />}

      {items.length > 0 ? (
        <ul className="bg-vault-card rounded-lg border border-vault-border overflow-hidden">
          {items.map((entry) => (
            <TraceRow
              key={`${applied.stream}-${entry.id}`}
              entry={entry}
              onRid={(next) => onFiltersChange({ stream: filters.stream, rid: next })}
            />
          ))}
        </ul>
      ) : (
        !error && (
          <LogsEmpty>
            {!data
              ? t('common.loading')
              : state.canContinue
                ? t('logs.noMatchYet', { count: String(state.scanned) })
                : t('logs.noLogs')}
          </LogsEmpty>
        )
      )}

      {!live && !error && state.canContinue && (
        <div className="flex justify-center">
          <Button variant="secondary" onClick={() => setSize(size + 1)} disabled={loadingMore}>
            {state.empty ? t('logs.continueSearch') : t('logs.showMore')}
          </Button>
        </div>
      )}

      <AlertDialog
        open={confirmClear}
        onOpenChange={setConfirmClear}
        title={t('logs.clearLogs')}
        description={t('logs.clearConfirm')}
        confirmLabel={t('logs.clearLogs')}
        onConfirm={clear}
        destructive
        busy={clearing}
      />
    </div>
  )
}
