'use client'

import { useState } from 'react'
import { ExternalLink } from 'lucide-react'
import { toast } from 'sonner'
import { api } from '@/lib/api'
import { t } from '@/lib/i18n'
import { Button } from '@/components/ui/button'
import { inputClass } from '@/components/credentials/shared'

// ── FanboxLoginFlow ───────────────────────────────────────────────────────

export function FanboxLoginFlow({
  onSaved,
  saveAs,
}: {
  onSaved: (username: string) => void
  saveAs?: string
}) {
  const [loginUrl, setLoginUrl] = useState('')
  const [pending, setPending] = useState('')
  const [callbackUrl, setCallbackUrl] = useState('')
  const [saving, setSaving] = useState(false)

  const handleGetUrl = async () => {
    try {
      const res = await api.settings.getFanboxLoginUrl()
      setLoginUrl(res.url)
      setPending(res.pending)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t('common.failedToLoad'))
    }
  }

  const handleVerify = async () => {
    if (!callbackUrl.trim() || !pending) return
    setSaving(true)
    try {
      const res = await api.settings.fanboxLoginCallback(callbackUrl.trim(), pending, saveAs)
      toast.success(`${t('settings.fanboxLoginSaved')}: ${res.username}`)
      setCallbackUrl('')
      setLoginUrl('')
      setPending('')
      onSaved(res.username)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t('settings.fanboxLoginFailed'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="space-y-3 mt-2">
      <div className="bg-yellow-900/20 border border-yellow-700/30 rounded-lg p-3 text-xs text-yellow-300/90 space-y-1.5">
        <p className="font-semibold">{t('settings.fanboxLoginSteps')}</p>
        <p>{t('settings.fanboxLoginStep1')}</p>
        <p>{t('settings.fanboxLoginStep2')}</p>
        <p>{t('settings.fanboxLoginStep3')}</p>
        <p>{t('settings.fanboxLoginStep4')}</p>
        <p className="text-yellow-400/70">{t('settings.fanboxLoginHint')}</p>
      </div>
      <Button variant="secondary" size="md" className="w-full gap-2" onClick={handleGetUrl}>
        <ExternalLink size={14} />
        {t('credentials.oauthGetUrl')}
      </Button>
      {loginUrl && (
        <div>
          <p className="text-xs text-vault-text-muted mb-1">{t('settings.fanboxLoginCopyUrl')}</p>
          <input
            type="text"
            value={loginUrl}
            readOnly
            onFocus={(e) => e.target.select()}
            className={inputClass}
          />
        </div>
      )}
      {pending && (
        <div>
          <input
            type="text"
            value={callbackUrl}
            onChange={(e) => setCallbackUrl(e.target.value)}
            placeholder={t('settings.fanboxLoginPaste')}
            className={inputClass}
          />
          <Button
            variant="primary"
            size="md"
            className="mt-3"
            onClick={handleVerify}
            disabled={saving || !callbackUrl.trim()}
          >
            {saving ? t('settings.saving') : t('credentials.oauthExchange')}
          </Button>
        </div>
      )}
    </div>
  )
}
