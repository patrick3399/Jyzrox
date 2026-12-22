'use client'

import { useId, useState } from 'react'
import useSWR from 'swr'
import { ChevronDown, ChevronUp } from 'lucide-react'
import { api } from '@/lib/api'
import { t } from '@/lib/i18n'
import { useLocale } from '@/components/LocaleProvider'
import type { LogIssue } from '@/lib/types'
import { formatTime, LevelBadge, LogsEmpty, TelemetryError } from './logShared'

export const ISSUES_KEY = 'logs/issues'

function IssueRow({ issue }: { issue: LogIssue }) {
  const [open, setOpen] = useState(false)
  const panelId = useId()
  return (
    <li className="border-b border-vault-border last:border-b-0">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        onClick={() => setOpen(!open)}
        className="w-full min-h-11 flex flex-col gap-1 px-4 py-2 text-xs text-left hover:bg-vault-card-hover"
      >
        <span className="flex w-full min-w-0 flex-wrap items-center gap-2">
          <LevelBadge level={issue.level} />
          <span className="tabular-nums font-medium text-vault-text">×{issue.count}</span>
          <span className="min-w-0 break-all text-vault-accent">{issue.logger}</span>
          <span className="ml-auto text-vault-text-muted tabular-nums">
            {formatTime(issue.last_ts)}
          </span>
          <span className="text-vault-text-muted" aria-hidden="true">
            {open ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
          </span>
        </span>
        <span className="line-clamp-2 break-all text-vault-text">{issue.sample}</span>
      </button>
      {open && (
        <div id={panelId} className="px-4 pb-3 space-y-2">
          <p className="text-xs text-vault-text-muted">
            {t('logs.firstSeen', { time: formatTime(issue.first_ts) })}
          </p>
          <pre className="text-xs text-vault-text whitespace-pre-wrap break-all bg-vault-bg rounded p-3 font-mono">
            {issue.sample}
          </pre>
          {issue.exc && (
            <pre className="text-xs text-vault-danger whitespace-pre-wrap break-all bg-vault-danger/5 rounded p-3 font-mono">
              {issue.exc}
            </pre>
          )}
        </div>
      )}
    </li>
  )
}

export function IssuesView() {
  useLocale()
  const { data, error, mutate } = useSWR(ISSUES_KEY, () => api.logs.issues(), {
    refreshInterval: 30000,
  })

  return (
    <div className="space-y-3">
      {error && <TelemetryError error={error} onRetry={() => mutate()} />}
      {data ? (
        <>
          <p className="text-xs text-vault-text-muted">
            {t('logs.issuesHint', { count: String(data.scanned) })}
          </p>
          {data.issues.length === 0 ? (
            <LogsEmpty>{t('logs.noIssues')}</LogsEmpty>
          ) : (
            <ul className="bg-vault-card rounded-lg border border-vault-border overflow-hidden">
              {data.issues.map((issue) => (
                <IssueRow key={`${issue.logger}|${issue.level}|${issue.tpl}`} issue={issue} />
              ))}
            </ul>
          )}
        </>
      ) : (
        !error && <LogsEmpty>{t('common.loading')}</LogsEmpty>
      )}
    </div>
  )
}
