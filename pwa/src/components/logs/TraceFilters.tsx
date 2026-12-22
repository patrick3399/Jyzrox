'use client'

import { t } from '@/lib/i18n'
import type { TraceUiFilters } from '@/lib/trace'

const METHODS = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']
const LEVELS = ['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL']

const FIELD =
  'w-full min-h-10 sm:min-h-8 px-2 text-base sm:text-xs bg-vault-input border border-vault-border rounded-lg text-vault-text placeholder:text-vault-text-muted'

function toNumber(value: string): number | undefined {
  return value === '' ? undefined : Number(value)
}

export function TraceFilters({
  filters,
  onChange,
}: {
  filters: TraceUiFilters
  onChange: (patch: Partial<TraceUiFilters>) => void
}) {
  const text = (key: 'route' | 'logger' | 'search', label: string, placeholder = label) => (
    <input
      type="text"
      maxLength={100}
      aria-label={label}
      placeholder={placeholder}
      value={filters[key] ?? ''}
      onChange={(e) => onChange({ [key]: e.target.value })}
      className={`${FIELD} sm:w-44`}
    />
  )
  const number = (key: 'statusMin' | 'minMs' | 'userId', label: string) => (
    <input
      type="number"
      inputMode="numeric"
      min={0}
      aria-label={label}
      placeholder={label}
      value={filters[key] ?? ''}
      onChange={(e) => onChange({ [key]: toNumber(e.target.value) })}
      className={`${FIELD} sm:w-28`}
    />
  )
  const select = (key: 'method' | 'level', anyLabel: string, options: string[]) => (
    <select
      aria-label={anyLabel}
      value={filters[key] ?? ''}
      onChange={(e) => onChange({ [key]: e.target.value || undefined })}
      className={`${FIELD} sm:w-32`}
    >
      <option value="">{anyLabel}</option>
      {options.map((option) => (
        <option key={option} value={option}>
          {option}
        </option>
      ))}
    </select>
  )

  if (filters.stream === 'http') {
    return (
      <>
        {select('method', t('logs.anyMethod'), METHODS)}
        {text('route', t('logs.route'), '/api/…')}
        {number('statusMin', t('logs.statusMin'))}
        {number('minMs', t('logs.minMs'))}
        {number('userId', t('logs.userId'))}
      </>
    )
  }
  if (filters.stream === 'job') {
    return (
      <>
        {text('search', t('logs.jobName'))}
        {number('minMs', t('logs.minMs'))}
      </>
    )
  }
  return (
    <>
      {select('level', t('logs.anyLevel'), LEVELS)}
      {text('logger', t('logs.logger'))}
      {text('search', t('logs.filterSearch'))}
    </>
  )
}
