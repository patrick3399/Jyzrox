'use client'

import { t } from '@/lib/i18n'
import { telemetryErrorKind } from '@/lib/trace'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'

const LEVEL_TONES = {
  DEBUG: 'neutral',
  INFO: 'accent',
  WARNING: 'warning',
  ERROR: 'danger',
  CRITICAL: 'danger',
} as const

export function LevelBadge({ level }: { level: string }) {
  return (
    <Badge tone={LEVEL_TONES[level as keyof typeof LEVEL_TONES] ?? 'neutral'} className="shrink-0">
      {level}
    </Badge>
  )
}

export function formatTime(ts: number): string {
  const date = new Date(ts * 1000)
  return `${date.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })} ${date.toLocaleTimeString(undefined, { hour12: false })}`
}

export function LogsEmpty({ children }: { children: React.ReactNode }) {
  return (
    <div className="bg-vault-card rounded-lg border border-vault-border px-4 py-12 text-center text-vault-text-muted text-sm">
      {children}
    </div>
  )
}

const ERROR_KEYS = {
  disabled: 'logs.telemetryDisabled',
  unavailable: 'logs.telemetryUnavailable',
  failed: 'common.failedToLoad',
} as const

/** An unconfigured store is a setup state; retrying cannot change it. */
export function TelemetryError({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  const kind = telemetryErrorKind(error)
  const tone =
    kind === 'disabled'
      ? 'border-vault-border bg-vault-card text-vault-text-secondary'
      : 'border-vault-danger/40 bg-vault-danger/10 text-vault-danger'
  return (
    <div
      role="alert"
      className={`flex flex-wrap items-center justify-between gap-2 rounded-lg border px-4 py-3 text-sm ${tone}`}
    >
      <span className="min-w-0">{t(ERROR_KEYS[kind])}</span>
      {kind !== 'disabled' && (
        <Button variant="secondary" onClick={onRetry}>
          {t('common.retry')}
        </Button>
      )}
    </div>
  )
}
