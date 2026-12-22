// ── Activity log (GET /api/activity/, admin only) ─────────────────────

export interface ActivityItem {
  id: number
  created_at: string
  kind: 'event' | 'http'
  action: string
  user_id: number | null
  username: string | null
  actor_kind: 'user' | 'system'
  resource_type: string | null
  resource_id: string | null
  resource_label: string | null
  details: Record<string, unknown> | null
  ip: string | null
  request_id: string | null
  outcome: 'ok' | 'failed' | 'denied' | null
}

export interface ActivityPage {
  items: ActivityItem[]
  next_before_id: number | null
}

export interface ActivityGroup {
  key: string
  head: ActivityItem
  items: ActivityItem[]
}
