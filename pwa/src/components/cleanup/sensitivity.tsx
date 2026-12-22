'use client'

import { t } from '@/lib/i18n'

/** Lowest suggestion score the page shows; providers calibrate to these levels. */
const LEVELS = [
  { value: 0.9, labelKey: 'cleanup.sensitivityStrict' },
  { value: 0.75, labelKey: 'cleanup.sensitivityMedium' },
  { value: 0.5, labelKey: 'cleanup.sensitivityWide' },
] as const

/** Translation key of a level safe enough to hide without review; the widest one is not. */
export function bulkLevelKey(minScore: number) {
  return minScore >= 0.75 ? LEVELS.find((level) => level.value === minScore)?.labelKey : undefined
}

export const DEFAULT_MIN_SCORE: number = LEVELS[0].value
const STORAGE_KEY = 'cleanup_min_score'

export function loadMinScore(): number {
  try {
    const stored = Number(localStorage.getItem(STORAGE_KEY))
    return LEVELS.some((level) => level.value === stored) ? stored : DEFAULT_MIN_SCORE
  } catch {
    return DEFAULT_MIN_SCORE
  }
}

export function saveMinScore(value: number): void {
  try {
    localStorage.setItem(STORAGE_KEY, String(value))
  } catch {
    // Private mode or a full quota: the choice lasts for this visit only.
  }
}

export function SensitivitySwitch({
  value,
  onChange,
  disabled = false,
}: {
  value: number
  onChange: (value: number) => void
  disabled?: boolean
}) {
  return (
    <div
      role="group"
      aria-label={t('cleanup.sensitivity')}
      className="inline-flex rounded-lg border border-vault-border p-0.5"
    >
      {LEVELS.map((level) => (
        <button
          key={level.value}
          type="button"
          aria-pressed={value === level.value}
          disabled={disabled}
          onClick={() => onChange(level.value)}
          className={`min-h-11 min-w-16 rounded-md px-3 text-sm font-medium focus-visible:outline-2 focus-visible:outline-vault-accent disabled:opacity-50 ${
            value === level.value
              ? 'bg-vault-accent text-vault-accent-fg'
              : 'text-vault-text-muted hover:text-vault-text'
          }`}
        >
          {t(level.labelKey)}
        </button>
      ))}
    </div>
  )
}
