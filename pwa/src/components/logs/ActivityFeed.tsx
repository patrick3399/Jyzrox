'use client'

import { useId, useMemo, useState } from 'react'
import { ChevronDown, ChevronUp } from 'lucide-react'
import { t } from '@/lib/i18n'
import { useLocale } from '@/components/LocaleProvider'
import { activityTitle, groupActivity, visibleOutcome } from '@/lib/activity'
import { useActivity } from '@/hooks/useActivity'
import type { ActivityParams } from '@/lib/api/activity'
import type { ActivityGroup, ActivityItem } from '@/lib/types'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'

const OUTCOME_TONES = { ok: 'success', failed: 'danger', denied: 'warning' } as const

const CATEGORY_FILTERS: { label: string; action?: string; kind?: 'event' | 'http' }[] = [
  { label: 'activity.filter.all' },
  { label: 'activity.filter.downloads', action: 'download.' },
  { label: 'activity.filter.galleries', action: 'gallery.' },
  { label: 'activity.filter.subscriptions', action: 'subscription' },
  { label: 'activity.filter.system', action: 'system.' },
  { label: 'activity.filter.requests', kind: 'http' },
]

function chipClass(pressed: boolean): string {
  return `min-h-10 px-3 rounded-lg text-xs font-medium border transition-colors ${
    pressed
      ? 'border-vault-accent/40 bg-vault-accent/15 text-vault-accent'
      : 'border-vault-border bg-vault-input text-vault-text-secondary hover:text-vault-text'
  }`
}

function actorName(item: ActivityItem): string {
  if (item.actor_kind === 'system') return t('activity.system')
  if (item.username) return item.username
  return item.user_id === null ? t('activity.unknownUser') : `#${item.user_id}`
}

function GroupRow({ group, onRid }: { group: ActivityGroup; onRid?: (rid: string) => void }) {
  const [open, setOpen] = useState(false)
  const panelId = useId()
  const { head } = group
  const outcome = visibleOutcome(head)
  const rid = head.request_id
  const ts = new Date(head.created_at)

  return (
    <li className="border-b border-vault-border last:border-b-0">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        onClick={() => setOpen(!open)}
        className="w-full min-h-11 flex items-center gap-2 px-4 py-2 text-xs text-left hover:bg-vault-card-hover"
      >
        <span className="flex min-w-0 flex-1 flex-col gap-0.5 sm:flex-row sm:items-center sm:gap-2">
          <span className="flex min-w-0 shrink-0 gap-2">
            <span className="text-vault-text-muted tabular-nums whitespace-nowrap">
              {ts.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}{' '}
              {ts.toLocaleTimeString(undefined, { hour12: false })}
            </span>
            <span className="text-vault-accent truncate">{actorName(head)}</span>
          </span>
          <span className="min-w-0 text-vault-text truncate">
            {activityTitle(head)}
            {head.resource_label ? ` · ${head.resource_label}` : ''}
          </span>
        </span>
        {outcome && (
          <Badge tone={OUTCOME_TONES[outcome]} className="shrink-0">
            {t(`activity.outcome.${outcome}`)}
          </Badge>
        )}
        <span className="shrink-0 text-vault-text-muted" aria-hidden="true">
          {open ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
        </span>
      </button>
      {open && (
        <div id={panelId} className="px-4 pb-3 space-y-1">
          {group.items.map((it) => (
            <pre
              key={it.id}
              className="text-[11px] text-vault-text whitespace-pre-wrap break-all bg-vault-bg rounded p-2 font-mono"
            >
              {activityTitle(it)}
              {it.resource_id && it.kind === 'event'
                ? ` (${it.resource_type} ${it.resource_id})`
                : ''}
              {it.details ? `\n${JSON.stringify(it.details)}` : ''}
            </pre>
          ))}
          {rid && (
            <button
              type="button"
              onClick={() => onRid?.(rid)}
              aria-label={t('logs.filterByRid', { rid })}
              className="max-w-full min-h-10 break-all text-left text-[11px] font-mono text-vault-accent hover:underline"
            >
              rid={rid}
            </button>
          )}
        </div>
      )}
    </li>
  )
}

export function ActivityFeed({ onRid }: { onRid?: (rid: string) => void }) {
  useLocale()
  const [category, setCategory] = useState(0)
  const [failedOnly, setFailedOnly] = useState(false)
  const filter = CATEGORY_FILTERS[category]
  const params: Omit<ActivityParams, 'before_id' | 'limit'> = {
    action: filter?.action,
    kind: filter?.kind,
    outcome: failedOnly ? 'failed' : undefined,
  }
  const { items, error, isLoading, isLoadingMore, hasMore, loadMore, retry } = useActivity(params)
  const groups = useMemo(() => groupActivity(items), [items])

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        {CATEGORY_FILTERS.map((f, i) => (
          <button
            key={f.label}
            type="button"
            aria-pressed={i === category}
            onClick={() => setCategory(i)}
            className={chipClass(i === category)}
          >
            {t(f.label)}
          </button>
        ))}
        <button
          type="button"
          aria-pressed={failedOnly}
          onClick={() => setFailedOnly(!failedOnly)}
          className={`${chipClass(failedOnly)} ml-auto`}
        >
          {t('activity.failedOnly')}
        </button>
      </div>

      {error && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-vault-danger/40 bg-vault-danger/10 px-4 py-3 text-sm text-vault-danger"
        >
          {t('common.failedToLoad')}
          <Button variant="secondary" onClick={retry}>
            {t('common.retry')}
          </Button>
        </div>
      )}

      {groups.length > 0 ? (
        <ul className="bg-vault-card rounded-lg border border-vault-border overflow-hidden">
          {groups.map((g) => (
            <GroupRow key={g.key} group={g} onRid={onRid} />
          ))}
        </ul>
      ) : (
        !error && (
          <div className="bg-vault-card rounded-lg border border-vault-border px-4 py-12 text-center text-vault-text-muted text-sm">
            {isLoading ? t('common.loading') : t('activity.empty')}
          </div>
        )
      )}

      {hasMore && !error && (
        <div className="flex justify-center">
          <Button variant="secondary" onClick={loadMore} disabled={isLoadingMore}>
            {t('logs.showMore')}
          </Button>
        </div>
      )}
    </div>
  )
}
