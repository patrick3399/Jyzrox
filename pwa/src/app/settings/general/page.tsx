'use client'

import { useStoredState } from '@/hooks/useStoredState'
import { useLocale } from '@/components/LocaleProvider'
import { BackButton } from '@/components/BackButton'
import { SUPPORTED_LOCALES, type Locale } from '@/lib/i18n'
import { t } from '@/lib/i18n'
import { PageHeader } from '@/components/layout/PageHeader'
import {
  getTagTranslationPreference,
  setTagTranslationPreference,
  type TagTranslationPreference,
} from '@/lib/tagTranslation'

const loadSearchHistoryEnabled = () => localStorage.getItem('eh_search_history_enabled') !== 'false'
const loadBrowseHistoryEnabled = () => localStorage.getItem('history_enabled') !== 'false'
const loadPerPage = () => localStorage.getItem('browse_per_page') || '25'

function BrowseSettings() {
  const [historyEnabled, setHistoryEnabled] = useStoredState(loadSearchHistoryEnabled, true)
  const [perPage, setPerPage] = useStoredState(loadPerPage, '25')
  const [browseHistoryEnabled, setBrowseHistoryEnabled] = useStoredState(
    loadBrowseHistoryEnabled,
    true,
  )

  return (
    <div className="bg-vault-card border border-vault-border rounded-xl overflow-hidden">
      <div className="px-5 pb-5 pt-5 space-y-5">
        {/* Search History toggle */}
        <div className="flex items-center justify-between">
          <div>
            <p className="text-sm text-vault-text">{t('settings.searchHistory')}</p>
            <p className="text-xs text-vault-text-muted mt-0.5">
              {t('settings.searchHistoryDesc')}
            </p>
          </div>
          <button
            onClick={() => {
              const next = !historyEnabled
              localStorage.setItem('eh_search_history_enabled', next ? 'true' : 'false')
              if (!next) localStorage.removeItem('eh_search_history')
              setHistoryEnabled(next)
            }}
            role="switch"
            aria-checked={historyEnabled}
            aria-label={t('settings.searchHistory')}
            className={`relative w-11 h-6 rounded-full transition-colors ${historyEnabled ? 'bg-vault-accent' : 'bg-vault-border'}`}
          >
            <span
              className={`absolute top-0.5 left-0.5 w-5 h-5 bg-white rounded-full transition-transform ${historyEnabled ? 'translate-x-5' : ''}`}
            />
          </button>
        </div>

        {/* Per page (library) */}
        <div className="flex items-center justify-between">
          <div>
            <p className="text-sm text-vault-text">{t('settings.perPage')}</p>
            <p className="text-xs text-vault-text-muted mt-0.5">{t('settings.perPageDesc')}</p>
          </div>
          <select
            value={perPage}
            onChange={(e) => {
              localStorage.setItem('browse_per_page', e.target.value)
              setPerPage(e.target.value)
            }}
            className="bg-vault-input border border-vault-border rounded px-3 py-1.5 text-sm text-vault-text focus:outline-none"
          >
            <option value="25">25</option>
            <option value="50">50</option>
            <option value="100">100</option>
          </select>
        </div>

        {/* Browse History toggle */}
        <div className="flex items-center justify-between">
          <div>
            <p className="text-sm text-vault-text">{t('settings.browseHistory')}</p>
            <p className="text-xs text-vault-text-muted mt-0.5">
              {t('settings.browseHistoryDesc')}
            </p>
          </div>
          <button
            onClick={() => {
              const next = !browseHistoryEnabled
              localStorage.setItem('history_enabled', next ? 'true' : 'false')
              setBrowseHistoryEnabled(next)
            }}
            role="switch"
            aria-checked={browseHistoryEnabled}
            aria-label={t('settings.browseHistory')}
            className={`relative w-11 h-6 rounded-full transition-colors ${browseHistoryEnabled ? 'bg-vault-accent' : 'bg-vault-border'}`}
          >
            <span
              className={`absolute top-0.5 left-0.5 w-5 h-5 bg-white rounded-full transition-transform ${browseHistoryEnabled ? 'translate-x-5' : ''}`}
            />
          </button>
        </div>
      </div>
    </div>
  )
}

export default function GeneralSettingsPage() {
  const { locale, setLocale: changeLocale, isAutomatic } = useLocale()
  const [tagTranslationPreference, setTagTranslationPreferenceState] =
    useStoredState<TagTranslationPreference>(getTagTranslationPreference, 'auto')

  return (
    <div className="max-w-2xl">
      <BackButton fallback="/settings" />
      <PageHeader title={t('settingsCategory.general')} />

      <div className="space-y-3">
        {/* Language */}
        <div className="bg-vault-card rounded-xl border border-vault-border overflow-hidden">
          <div className="px-5 py-4">
            <h3 className="font-medium text-vault-text text-sm mb-3">{t('settings.language')}</h3>
            <select
              value={isAutomatic ? 'auto' : locale}
              onChange={(e) =>
                changeLocale(e.target.value === 'auto' ? null : (e.target.value as Locale))
              }
              className="bg-vault-input text-vault-text text-sm rounded-lg px-3 py-2 border border-vault-border focus:outline-none focus:ring-1 focus:ring-vault-accent"
            >
              <option value="auto">{t('settings.languageAutomatic')}</option>
              {SUPPORTED_LOCALES.map((loc: Locale) => (
                <option key={loc} value={loc}>
                  {t(`common.locale.${loc}`)}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="bg-vault-card rounded-xl border border-vault-border overflow-hidden">
          <div className="px-5 py-4">
            <h3 className="font-medium text-vault-text text-sm mb-1">
              {t('settings.tagTranslation')}
            </h3>
            <p className="text-xs text-vault-text-muted mb-3">{t('settings.tagTranslationDesc')}</p>
            <select
              value={tagTranslationPreference}
              onChange={(e) => {
                const preference = e.target.value as TagTranslationPreference
                setTagTranslationPreference(preference)
                setTagTranslationPreferenceState(preference)
              }}
              className="bg-vault-input text-vault-text text-sm rounded-lg px-3 py-2 border border-vault-border focus:outline-none focus:ring-1 focus:ring-vault-accent"
            >
              <option value="auto">{t('settings.tagTranslationAuto')}</option>
              <option value="off">{t('settings.tagTranslationOff')}</option>
              <option value="zh">{t('settings.tagTranslationZhCN')}</option>
              <option value="zh-TW">{t('settings.tagTranslationZhTW')}</option>
            </select>
          </div>
        </div>

        {/* Browse Settings */}
        <div>
          <h2 className="text-sm font-medium text-vault-text-muted uppercase tracking-wide px-1 mb-2">
            {t('settings.browse')}
          </h2>
          <BrowseSettings />
        </div>
      </div>
    </div>
  )
}
