'use client'

import { useState } from 'react'
import { toast } from 'sonner'
import { t } from '@/lib/i18n'
import { sourceDisplayName } from '@/lib/sourceStyle'
import { api } from '@/lib/api'
import type { EgressPersona, PersonaTestResult } from '@/lib/types'
import { Button } from '@/components/ui/button'
import {
  BTN,
  DANGER_BTN,
  INPUT,
  LABEL,
  toProfile,
  accountKey,
  BrowserOptions,
  type AccountsBySource,
} from '@/components/settings/egress-personas/shared'

interface PersonaCardProps {
  persona: EgressPersona
  sources: string[]
  accountsBySource: AccountsBySource | undefined
  takenAccounts: Set<string>
  onChanged: () => Promise<unknown>
}

export function PersonaCard({
  persona,
  sources,
  accountsBySource,
  takenAccounts,
  onChanged,
}: PersonaCardProps) {
  // null = untouched, fall back to the saved value (avoids a seeding effect).
  const [proxyEdit, setProxyEdit] = useState<string | null>(null)
  const [browserEdit, setBrowserEdit] = useState<string | null>(null)
  const [uaEdit, setUaEdit] = useState<string | null>(null)
  const [picked, setPicked] = useState<Record<string, string>>({})
  const [result, setResult] = useState<PersonaTestResult | null>(null)
  const [busy, setBusy] = useState(false)

  const proxy = proxyEdit ?? persona.proxy_url ?? ''
  const browser = browserEdit ?? persona.browser_profile ?? ''
  const userAgent = browser ? '' : (uaEdit ?? persona.user_agent ?? '')
  const dirty = proxyEdit !== null || browserEdit !== null || uaEdit !== null

  const run = async (fn: () => Promise<void>) => {
    setBusy(true)
    try {
      await fn()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t('common.error'))
    } finally {
      setBusy(false)
    }
  }

  const handleSave = () =>
    run(async () => {
      await api.adminPersonas.update(persona.id, {
        proxy_url: proxy.trim() || null,
        browser_profile: toProfile(browser),
        user_agent: browser ? null : userAgent.trim() || null,
      })
      await onChanged()
      setProxyEdit(null)
      setBrowserEdit(null)
      setUaEdit(null)
      toast.success(t('common.saved'))
    })

  const handleToggle = (enabled: boolean) =>
    run(async () => {
      await api.adminPersonas.update(persona.id, { enabled })
      await onChanged()
    })

  const handleTest = () =>
    run(async () => {
      setResult(await api.adminPersonas.test(persona.id))
    })

  const handleBind = (source: string, account: string) =>
    run(async () => {
      await api.adminPersonas.bindAccount(persona.id, source, account)
      await onChanged()
    })

  const handleUnbind = (source: string) =>
    run(async () => {
      await api.adminPersonas.unbindAccount(persona.id, source)
      await onChanged()
    })

  const handleDelete = () => {
    if (!window.confirm(t('personas.deleteConfirm', { name: persona.name }))) return
    void run(async () => {
      await api.adminPersonas.remove(persona.id)
      await onChanged()
    })
  }

  const rowSources = [
    ...sources,
    ...persona.accounts.map((a) => a.source).filter((s) => !sources.includes(s)),
  ]

  return (
    <div
      data-testid={`persona-card-${persona.id}`}
      className="bg-vault-card border border-vault-border rounded-xl p-4 mb-4 space-y-3"
    >
      <div className="flex items-center justify-between gap-3">
        <span className="text-sm font-semibold text-vault-text break-all">{persona.name}</span>
        <label className="flex items-center gap-2 text-xs text-vault-text-secondary">
          <input
            type="checkbox"
            checked={persona.enabled}
            disabled={busy}
            onChange={(e) => handleToggle(e.target.checked)}
            className="accent-vault-accent"
          />
          {t('personas.enabled')}
        </label>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div className="sm:col-span-2">
          <label htmlFor={`persona-${persona.id}-proxy`} className={LABEL}>
            {t('personas.proxyUrl')}
          </label>
          <input
            id={`persona-${persona.id}-proxy`}
            type="text"
            value={proxy}
            onChange={(e) => setProxyEdit(e.target.value)}
            placeholder={t('personas.proxyDirect')}
            className={INPUT}
          />
        </div>
        <div>
          <label htmlFor={`persona-${persona.id}-browser`} className={LABEL}>
            {t('personas.browserProfile')}
          </label>
          <select
            id={`persona-${persona.id}-browser`}
            value={browser}
            onChange={(e) => setBrowserEdit(e.target.value)}
            className={INPUT}
          >
            <BrowserOptions />
          </select>
        </div>
        <div>
          <label htmlFor={`persona-${persona.id}-ua`} className={LABEL}>
            {t('personas.userAgent')}
          </label>
          <input
            id={`persona-${persona.id}-ua`}
            type="text"
            value={userAgent}
            disabled={browser !== ''}
            onChange={(e) => setUaEdit(e.target.value)}
            className={INPUT}
          />
        </div>
      </div>
      <p className="text-xs text-vault-text-muted">{t('personas.identityHint')}</p>

      <div className="space-y-2">
        <p className="text-xs font-medium text-vault-text-secondary">{t('personas.accounts')}</p>
        {rowSources.map((source) => {
          const bound = persona.accounts.find((a) => a.source === source)
          const available = accountsBySource?.[source]
          const free = (available ?? []).filter(
            (a) => !takenAccounts.has(accountKey(source, a.account)),
          )
          const selected = picked[source] ?? free[0]?.account ?? ''
          return (
            <div key={source} className="flex flex-wrap items-center gap-2 text-sm">
              <span className="text-vault-text-secondary min-w-20">
                {sourceDisplayName(source)}
              </span>
              {bound ? (
                <>
                  <span className="text-vault-text">{bound.account}</span>
                  <Button
                    variant="ghost"
                    size="sm"
                    className={BTN}
                    type="button"
                    onClick={() => handleUnbind(source)}
                    disabled={busy}
                  >
                    {t('personas.unbind')}
                  </Button>
                </>
              ) : free.length > 0 ? (
                <>
                  <select
                    value={selected}
                    onChange={(e) => setPicked((p) => ({ ...p, [source]: e.target.value }))}
                    className="bg-vault-bg border border-vault-border rounded px-2 py-1.5 text-sm text-vault-text"
                  >
                    {free.map((a) => (
                      <option key={a.account} value={a.account}>
                        {a.account}
                      </option>
                    ))}
                  </select>
                  <Button
                    variant="ghost"
                    size="sm"
                    className={BTN}
                    type="button"
                    onClick={() => handleBind(source, selected)}
                    disabled={busy || !selected}
                  >
                    {t('personas.bind')}
                  </Button>
                </>
              ) : available ? (
                <span className="text-xs text-vault-text-muted">
                  {t('personas.noFreeAccounts')}
                </span>
              ) : null}
            </div>
          )
        })}
      </div>

      {result && (
        <div className="text-xs space-y-1">
          <p className="text-vault-text">
            {t('personas.testResult', { ip: result.ip ?? '-', colo: result.colo ?? '-' })}
          </p>
          {result.same_ip.length > 0 && (
            <p className="text-yellow-400">
              {t('personas.sameIp', { names: result.same_ip.join(', ') })}
            </p>
          )}
          {result.same_subnet.length > 0 && (
            <p className="text-yellow-400">
              {t('personas.sameSubnet', { names: result.same_subnet.join(', ') })}
            </p>
          )}
        </div>
      )}

      <div className="flex flex-wrap gap-2">
        <Button
          variant="ghost"
          size="sm"
          className={BTN}
          type="button"
          onClick={handleSave}
          disabled={busy || !dirty}
        >
          {t('common.save')}
        </Button>
        <Button
          variant="ghost"
          size="sm"
          className={BTN}
          type="button"
          onClick={handleTest}
          disabled={busy}
        >
          {t('personas.test')}
        </Button>
        <Button
          variant="ghost"
          size="sm"
          className={DANGER_BTN}
          type="button"
          onClick={handleDelete}
          disabled={busy}
        >
          {t('personas.delete')}
        </Button>
      </div>
    </div>
  )
}
