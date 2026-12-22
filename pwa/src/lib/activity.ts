import { t } from '@/lib/i18n'
import type { ActivityGroup, ActivityItem } from '@/lib/types'

/**
 * Actions with a translated title under `activity.action.<action>`: the backend's
 * PERSISTED_EVENT_TYPES plus the auth actions written by log_audit.
 */
export const KNOWN_ACTIVITY_ACTIONS = new Set([
  'download.enqueued',
  'download.completed',
  'download.failed',
  'download.cancelled',
  'download.paused',
  'gallery.deleted',
  'gallery.restored',
  'import.completed',
  'import.failed',
  'subscription.created',
  'subscription.deleted',
  'subscription.checked',
  'subscription.failing',
  'subscription_group.completed',
  'dedup.scan_completed',
  'dedup.pair_resolved',
  'trash.cleaned',
  'rescan.completed',
  'reconciliation.completed',
  'ehtag.sync_completed',
  'system.gdl_upgraded',
  'system.gdl_upgrade_failed',
  'system.worker_recovered',
  'system.alert',
  'system.disk_low',
  'system.memory_high',
  'system.oom_killed',
  'system.worker_unclean_exit',
  'system.log_level_changed',
  'adaptive.blocked',
  'setup',
  'login_success',
  'login_failed',
  'logout',
  'password_changed',
  'password_change_failed',
])

export function activityTitle(item: ActivityItem): string {
  if (item.kind === 'http') {
    return `${item.action.replace(/^http\./, '').toUpperCase()} ${item.resource_id ?? ''}`.trim()
  }
  return KNOWN_ACTIVITY_ACTIONS.has(item.action) ? t(`activity.action.${item.action}`) : item.action
}

/** A system alert reports a problem, so only its failure is worth a badge. */
export function visibleOutcome(item: ActivityItem): ActivityItem['outcome'] {
  return item.action.startsWith('system.') && item.outcome !== 'failed' ? null : item.outcome
}

/** Merge rows that share a request id; an event row heads its group. */
export function groupActivity(items: ActivityItem[]): ActivityGroup[] {
  const groups: ActivityGroup[] = []
  const byRequest = new Map<string, ActivityGroup>()
  for (const item of items) {
    const existing = item.request_id ? byRequest.get(item.request_id) : undefined
    if (existing) {
      existing.items.push(item)
      if (existing.head.kind === 'http' && item.kind === 'event') existing.head = item
      continue
    }
    const group: ActivityGroup = {
      key: item.request_id ?? `id-${item.id}`,
      head: item,
      items: [item],
    }
    groups.push(group)
    if (item.request_id) byRequest.set(item.request_id, group)
  }
  return groups
}
