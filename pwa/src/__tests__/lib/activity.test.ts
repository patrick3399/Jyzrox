import { describe, it, expect } from 'vitest'
import {
  groupActivity,
  activityTitle,
  KNOWN_ACTIVITY_ACTIONS,
  visibleOutcome,
} from '@/lib/activity'
import en from '@/lib/i18n/en'
import zhTW from '@/lib/i18n/zh-TW'
import zhCN from '@/lib/i18n/zh-CN'
import ja from '@/lib/i18n/ja'
import ko from '@/lib/i18n/ko'
import type { ActivityItem } from '@/lib/types'

const base: ActivityItem = {
  id: 0,
  created_at: '2026-11-07T01:00:00+00:00',
  kind: 'event',
  action: '',
  user_id: 1,
  username: 'alice',
  actor_kind: 'user',
  resource_type: null,
  resource_id: null,
  resource_label: null,
  details: null,
  ip: null,
  request_id: null,
  outcome: 'ok',
}
const item = (over: Partial<ActivityItem>): ActivityItem => ({ ...base, ...over })

describe('groupActivity', () => {
  it('merges rows of one request and heads the group with the semantic event', () => {
    const groups = groupActivity([
      item({
        id: 4,
        kind: 'http',
        action: 'http.delete',
        request_id: 'r1',
        resource_id: '/api/library/galleries/{gallery_id}',
      }),
      item({ id: 3, kind: 'event', action: 'gallery.deleted', request_id: 'r1' }),
      item({
        id: 2,
        kind: 'event',
        action: 'trash.cleaned',
        request_id: 'job-1',
        actor_kind: 'system',
      }),
    ])
    expect(groups.map((g) => [g.head.action, g.items.length])).toEqual([
      ['gallery.deleted', 2],
      ['trash.cleaned', 1],
    ])
  })

  it('keeps rows without a request id separate', () => {
    expect(groupActivity([item({ id: 2 }), item({ id: 1 })])).toHaveLength(2)
  })
})

describe('activityTitle', () => {
  it('falls back to METHOD route for http rows', () => {
    expect(
      activityTitle(
        item({ kind: 'http', action: 'http.patch', resource_id: '/api/settings/{key}' }),
      ),
    ).toBe('PATCH /api/settings/{key}')
  })

  it('falls back to the raw action for unknown event types', () => {
    expect(activityTitle(item({ action: 'novel.reindex' }))).toBe('novel.reindex')
  })
})

// PERSISTED_EVENT_TYPES (backend/core/activity_policy.py) plus the auth log_audit actions.
const RECORDED_ACTIONS = [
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
]

describe('activity action titles', () => {
  it.each(Object.entries({ en, 'zh-TW': zhTW, 'zh-CN': zhCN, ja, ko }))(
    '%s has a title for every recorded action',
    (_locale, dict) => {
      const missing = RECORDED_ACTIONS.filter(
        (a) => !(dict as Record<string, string>)[`activity.action.${a}`],
      )
      expect(missing).toEqual([])
    },
  )

  it('knows every recorded action', () => {
    expect(RECORDED_ACTIONS.filter((a) => !KNOWN_ACTIVITY_ACTIONS.has(a))).toEqual([])
  })
})

describe('visibleOutcome', () => {
  const item = (action: string, outcome: 'ok' | 'failed') =>
    ({ action, outcome }) as Parameters<typeof visibleOutcome>[0]

  it('hides the badge on a system row unless it failed', () => {
    expect(visibleOutcome(item('system.memory_high', 'ok'))).toBeNull()
    expect(visibleOutcome(item('system.gdl_upgrade_failed', 'failed'))).toBe('failed')
    expect(visibleOutcome(item('download.completed', 'ok'))).toBe('ok')
  })
})
