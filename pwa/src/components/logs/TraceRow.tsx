'use client'

import { useId, useState, type ReactNode } from 'react'
import { ChevronDown, ChevronUp } from 'lucide-react'
import { t } from '@/lib/i18n'
import { formatDuration } from '@/lib/trace'
import type { TraceEntry, TraceHttpEntry, TraceJobEntry, TraceLogEntry } from '@/lib/types'
import { formatTime, LevelBadge } from './logShared'

const FAILED_JOB = new Set(['failed', 'aborted'])

function statusColor(status: number): string {
  if (status >= 500) return 'text-vault-danger'
  if (status >= 400) return 'text-vault-warning'
  return 'text-vault-text-secondary'
}

/** Field names, ids and addresses are technical identifiers and stay untranslated. */
function fields(pairs: [string, unknown][]): string {
  return pairs
    .filter(([, value]) => value !== null && value !== undefined && value !== '')
    .map(([name, value]) => `${name}=${value}`)
    .join('\n')
}

interface RowContent {
  summary: ReactNode
  text: ReactNode
  detail: string
  traceback?: string
}

function describe(entry: TraceEntry): RowContent {
  if ('method' in entry) {
    const h: TraceHttpEntry = entry
    return {
      summary: (
        <>
          <span className="font-bold text-vault-text">{h.method}</span>
          <span className={statusColor(h.status)}>{h.status}</span>
          <span className="tabular-nums text-vault-text-muted">{formatDuration(h.dur_ms)}</span>
        </>
      ),
      text: <span className="break-all">{h.path}</span>,
      detail: fields([
        ['path', h.path],
        ['route', h.route],
        ['user_id', h.user_id],
        ['ip', h.ip],
      ]),
    }
  }
  if ('fn' in entry) {
    const j: TraceJobEntry = entry
    const failed = FAILED_JOB.has(j.status)
    return {
      summary: (
        <>
          <span className={failed ? 'font-bold text-vault-danger' : 'text-vault-text-secondary'}>
            {j.status}
          </span>
          <span className="tabular-nums text-vault-text-muted">{formatDuration(j.dur_ms)}</span>
        </>
      ),
      text: (
        <>
          <span className="break-all">{j.fn}</span>
          {j.err && <span className="line-clamp-2 break-all text-vault-danger">{j.err}</span>}
        </>
      ),
      detail: fields([
        ['key', j.key],
        ['queue', j.queue],
        ['attempts', j.attempts],
        ['error', j.err],
      ]),
    }
  }
  const l: TraceLogEntry = entry
  return {
    summary: (
      <>
        <LevelBadge level={l.level} />
        <span className="min-w-0 break-all text-vault-accent">{l.logger}</span>
      </>
    ),
    text: <span className="line-clamp-3 break-all">{l.msg}</span>,
    detail: [l.msg, fields([['source', l.src]])].join('\n\n'),
    traceback: l.exc,
  }
}

export function TraceRow({ entry, onRid }: { entry: TraceEntry; onRid: (rid: string) => void }) {
  const [open, setOpen] = useState(false)
  const panelId = useId()
  const { summary, text, detail, traceback } = describe(entry)
  const { rid } = entry

  return (
    <li className="border-b border-vault-border last:border-b-0">
      <div className="flex items-start">
        <button
          type="button"
          aria-expanded={open}
          aria-controls={open ? panelId : undefined}
          onClick={() => setOpen(!open)}
          className="min-w-0 flex-1 min-h-11 flex flex-col gap-1 px-3 sm:px-4 py-2 text-xs text-left font-mono hover:bg-vault-card-hover"
        >
          <span className="flex w-full min-w-0 items-start gap-2">
            <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1">
              <span className="text-vault-text-muted tabular-nums">{formatTime(entry.ts)}</span>
              {summary}
            </span>
            <span className="shrink-0 text-vault-text-muted" aria-hidden="true">
              {open ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
            </span>
          </span>
          <span className="flex w-full min-w-0 flex-col text-vault-text">{text}</span>
        </button>
        {rid && (
          <button
            type="button"
            onClick={() => onRid(rid)}
            title={rid}
            aria-label={t('logs.filterByRid', { rid })}
            className="shrink-0 min-h-11 w-20 sm:w-40 truncate px-2 py-2 text-[11px] font-mono text-vault-accent hover:underline"
          >
            {rid}
          </button>
        )}
      </div>
      {open && (
        <div id={panelId} className="mx-3 sm:mx-4 mb-3 space-y-2 font-mono text-xs">
          <pre className="whitespace-pre-wrap break-all bg-vault-bg rounded p-3 text-vault-text">
            {detail}
          </pre>
          {traceback && (
            <pre className="whitespace-pre-wrap break-all bg-vault-danger/5 rounded p-3 text-vault-danger">
              {traceback}
            </pre>
          )}
        </div>
      )}
    </li>
  )
}
