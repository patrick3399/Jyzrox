import { t } from '@/lib/i18n'

/** Corner triangle on a thumbnail that is suggested for hiding. */
export function CleanupMark() {
  return (
    <span
      role="img"
      aria-label={t('cleanup.tabSuggestions')}
      data-testid="cleanup-mark"
      className="pointer-events-none absolute left-0 top-0 size-6 rounded-tl bg-vault-warning [clip-path:polygon(0_0,100%_0,0_100%)]"
    />
  )
}
