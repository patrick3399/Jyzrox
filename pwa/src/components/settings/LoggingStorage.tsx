'use client'

import { useEffect, useState } from 'react'
import { toast } from 'sonner'
import { api } from '@/lib/api'
import { t } from '@/lib/i18n'
import { useLocale } from '@/components/LocaleProvider'
import type { TelemetryInfo } from '@/lib/types'

const MIN_DAYS = 7
const MAX_DAYS = 3650

function telemetryLine(info: TelemetryInfo): string {
  if (!info.enabled) return t('logs.telemetryDisabled')
  if (info.error) return t('logs.telemetryUnavailable')
  return t('settings.telemetryStatus', {
    mb: ((info.used_memory ?? 0) / 1048576).toFixed(1),
    dropped: String(info.dropped ?? 0),
  })
}

/** Activity retention (disk) and the state of the in-memory trace store. */
export function LoggingStorage() {
  useLocale()
  const [saved, setSaved] = useState<number | null>(null)
  const [draft, setDraft] = useState('')
  const [telemetry, setTelemetry] = useState<TelemetryInfo | null>(null)
  const [telemetryFailed, setTelemetryFailed] = useState(false)

  useEffect(() => {
    api.activity
      .getRetention()
      .then((d) => {
        setSaved(d.days)
        setDraft(String(d.days))
      })
      .catch(() => {})
    api.logs
      .telemetry()
      .then(setTelemetry)
      .catch(() => setTelemetryFailed(true))
  }, [])

  const save = async () => {
    if (saved === null) return
    const days = Number(draft)
    if (days === saved) return
    if (!Number.isInteger(days) || days < MIN_DAYS || days > MAX_DAYS) {
      setDraft(String(saved))
      return
    }
    try {
      await api.activity.setRetention(days)
      setSaved(days)
      toast.success(t('settings.activityRetentionSaved'))
    } catch {
      setDraft(String(saved))
      toast.error(t('common.error'))
    }
  }

  return (
    <div className="border-t border-vault-border pt-4 space-y-3">
      <label className="flex items-center justify-between gap-3">
        <span className="text-sm text-vault-text">{t('settings.activityRetentionDays')}</span>
        <input
          type="number"
          inputMode="numeric"
          min={MIN_DAYS}
          max={MAX_DAYS}
          disabled={saved === null}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={save}
          onKeyDown={(e) => {
            if (e.key === 'Enter') e.currentTarget.blur()
          }}
          className="w-24 px-2 py-1 text-base sm:text-sm bg-vault-input border border-vault-border rounded text-vault-text disabled:opacity-50"
        />
      </label>
      {(telemetry || telemetryFailed) && (
        <p className="text-xs text-vault-text-muted">
          {telemetry ? telemetryLine(telemetry) : t('logs.telemetryUnavailable')}
        </p>
      )}
    </div>
  )
}
