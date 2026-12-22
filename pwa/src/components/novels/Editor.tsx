'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import useSWR from 'swr'
import { api, type NovelFile } from '@/lib/api'
import { t } from '@/lib/i18n'
import { LoadingSpinner } from '@/components/LoadingSpinner'
import { Button } from '@/components/ui/button'
import { AlertDialog } from '@/components/ui/alert-dialog'

const draftKey = (path: string, baseSha: string) => `novel:draft:${path}:${baseSha}`

export function Editor({
  path,
  onSaved,
  onCancel,
}: {
  path: string
  onSaved: () => void
  onCancel: () => void
}) {
  const { data, isLoading } = useSWR<NovelFile>(path ? ['novel-edit', path] : null, ([, p]) =>
    api.novels.readFile(p as string),
  )
  const [content, setContent] = useState('')
  const [message, setMessage] = useState('')
  const [conflict, setConflict] = useState<{ current: string; current_sha: string } | null>(null)
  const [draftFound, setDraftFound] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  // Server text the editor was seeded with (or adopted via "load latest"): the dirty baseline.
  const [serverText, setServerText] = useState('')
  const [discardOpen, setDiscardOpen] = useState(false)
  const baseShaRef = useRef<string>('')
  const draftTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)

  // Seed from server; detect a saved draft for this exact base_sha.
  useEffect(() => {
    if (!data) return
    baseShaRef.current = data.base_sha
    setContent(data.content)
    setServerText(data.content)
    try {
      const draft = window.localStorage.getItem(draftKey(path, data.base_sha))
      if (draft !== null && draft !== data.content) setDraftFound(draft)
    } catch {
      // ignore
    }
  }, [data, path])

  const scheduleDraft = useCallback(
    (next: string) => {
      if (draftTimer.current) clearTimeout(draftTimer.current)
      draftTimer.current = setTimeout(() => {
        try {
          window.localStorage.setItem(draftKey(path, baseShaRef.current), next)
        } catch {
          // ignore quota
        }
      }, 500)
    },
    [path],
  )

  const onContentChange = useCallback(
    (value: string) => {
      setContent(value)
      scheduleDraft(value)
    },
    [scheduleDraft],
  )

  const clearDraft = useCallback(() => {
    try {
      window.localStorage.removeItem(draftKey(path, baseShaRef.current))
    } catch {
      // ignore
    }
  }, [path])

  const moveDraft = useCallback(
    (toSha: string, keep: boolean) => {
      try {
        const from = draftKey(path, baseShaRef.current)
        const draft = window.localStorage.getItem(from)
        window.localStorage.removeItem(from)
        if (keep && draft !== null) window.localStorage.setItem(draftKey(path, toSha), draft)
      } catch {
        // ignore
      }
    },
    [path],
  )

  const handleSave = useCallback(async () => {
    setSaving(true)
    setConflict(null)
    try {
      const result = await api.novels.writeFile({
        path,
        content,
        base_sha: baseShaRef.current,
        message: message || undefined,
      })
      if (result.ok) {
        clearDraft()
        toast.success(t('novels.saved'))
        onSaved()
      } else if (result.conflict) {
        setConflict(result.conflict)
      } else {
        toast.error(result.message || t('novels.saveFailed'))
      }
    } catch {
      toast.error(t('novels.saveFailed'))
    } finally {
      setSaving(false)
    }
  }, [path, content, message, clearDraft, onSaved])

  // Keep my text: rebase it onto the server's sha and save again.
  const overwrite = () => {
    if (!conflict) return
    moveDraft(conflict.current_sha, true)
    baseShaRef.current = conflict.current_sha
    void handleSave()
  }

  // Take the server's text and drop my edits.
  const loadLatest = () => {
    if (!conflict) return
    if (draftTimer.current) clearTimeout(draftTimer.current)
    moveDraft(conflict.current_sha, false)
    setContent(conflict.current)
    setServerText(conflict.current)
    baseShaRef.current = conflict.current_sha
    setConflict(null)
  }

  const dirty = content !== serverText

  // Browser-level guard (reload / tab close) while there are unsaved edits.
  useEffect(() => {
    if (!dirty) return
    const guard = (e: BeforeUnloadEvent) => e.preventDefault()
    window.addEventListener('beforeunload', guard)
    return () => window.removeEventListener('beforeunload', guard)
  }, [dirty])

  const handleCancel = () => {
    if (dirty) setDiscardOpen(true)
    else onCancel()
  }

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
      e.preventDefault()
      if (!saving) void handleSave()
    }
  }

  useEffect(() => {
    return () => {
      if (draftTimer.current) clearTimeout(draftTimer.current)
    }
  }, [])

  if (isLoading) return <LoadingSpinner />

  return (
    <div className="flex flex-col gap-3" onKeyDown={handleKeyDown}>
      {draftFound !== null && (
        <div
          role="alert"
          className="flex items-center justify-between gap-2 rounded-lg border border-vault-accent bg-vault-card px-3 py-2 text-sm"
        >
          <span className="text-vault-text">{t('novels.draftRestored')}</span>
          <span className="flex gap-2">
            <Button
              variant="secondary"
              size="sm"
              className="text-xs border-vault-accent"
              onClick={() => {
                setContent(draftFound)
                setDraftFound(null)
              }}
            >
              {t('novels.restoreDraft')}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              className="text-xs"
              onClick={() => {
                clearDraft()
                setDraftFound(null)
              }}
            >
              {t('novels.discardDraft')}
            </Button>
          </span>
        </div>
      )}

      {conflict && (
        <div className="rounded-lg border border-red-500/50 bg-vault-card p-3 text-sm">
          <p className="mb-2 font-medium text-red-400">{t('novels.staleConflict')}</p>
          <p className="mb-1 text-xs text-vault-text-muted">{t('novels.currentVersion')}</p>
          <pre className="max-h-48 overflow-auto whitespace-pre-wrap rounded bg-black/20 p-2 text-xs text-vault-text">
            {conflict.current}
          </pre>
          <div className="mt-3 flex flex-wrap justify-end gap-2">
            <Button variant="secondary" size="sm" disabled={saving} onClick={loadLatest}>
              {t('novels.conflictLoadLatest')}
            </Button>
            <Button variant="primary" size="sm" disabled={saving} onClick={overwrite}>
              {t('novels.conflictOverwrite')}
            </Button>
          </div>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <input
          type="text"
          placeholder={t('novels.commitMessage')}
          className="min-w-0 flex-1 rounded-lg border border-vault-border bg-vault-input px-3 py-2 text-sm text-vault-text"
          value={message}
          onChange={(e) => setMessage(e.target.value)}
        />
        <Button variant="secondary" size="md" onClick={handleCancel}>
          {t('novels.cancel')}
        </Button>
        <Button variant="primary" size="md" disabled={saving} onClick={handleSave}>
          {t('novels.save')}
        </Button>
      </div>

      <textarea
        aria-label={t('novels.edit')}
        className="min-h-[50vh] w-full rounded-lg border border-vault-border bg-vault-input p-3 font-mono text-sm text-vault-text"
        value={content}
        onChange={(e) => onContentChange(e.target.value)}
      />

      <AlertDialog
        open={discardOpen}
        onOpenChange={setDiscardOpen}
        title={t('novels.discardChangesTitle')}
        confirmLabel={t('novels.discardChanges')}
        destructive
        onConfirm={() => {
          setDiscardOpen(false)
          if (draftTimer.current) clearTimeout(draftTimer.current)
          clearDraft()
          onCancel()
        }}
      />
    </div>
  )
}
