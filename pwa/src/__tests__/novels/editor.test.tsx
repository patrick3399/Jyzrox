import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'

vi.mock('@/lib/i18n', () => ({
  t: (key: string) => key,
}))

vi.mock('@/components/LoadingSpinner', () => ({
  LoadingSpinner: () => <span data-testid="loading-spinner" />,
}))

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}))

const h = vi.hoisted(() => {
  const mockFile = {
    path: '作品A/第01章.md',
    content: 'original body',
    base_sha: 'sha-100',
    acts: [],
    backlinks: [],
  }
  return { mockFile, writeFile: vi.fn() }
})

vi.mock('swr', () => ({
  default: () => ({ data: h.mockFile, isLoading: false }),
}))

vi.mock('@/lib/api', () => ({
  api: {
    novels: {
      readFile: vi.fn().mockResolvedValue(h.mockFile),
      writeFile: h.writeFile,
    },
  },
}))

import { Editor } from '@/components/novels/Editor'

describe('Editor', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    window.localStorage.clear()
  })

  it('saves with the loaded base_sha', async () => {
    h.writeFile.mockResolvedValue({ ok: true, head: 'sha-200', pushed: true })
    render(<Editor path="作品A/第01章.md" onSaved={vi.fn()} onCancel={vi.fn()} />)
    fireEvent.change(screen.getByLabelText('novels.edit'), { target: { value: 'new body' } })
    fireEvent.click(screen.getByRole('button', { name: 'novels.save' }))
    await waitFor(() =>
      expect(h.writeFile).toHaveBeenCalledWith(
        expect.objectContaining({
          path: '作品A/第01章.md',
          content: 'new body',
          base_sha: 'sha-100',
        }),
      ),
    )
  })

  it('surfaces the stale-conflict hint with the server version on 409', async () => {
    h.writeFile.mockResolvedValue({
      ok: false,
      status: 409,
      conflict: { current: 'server body', current_sha: 'sha-999' },
    })
    render(<Editor path="作品A/第01章.md" onSaved={vi.fn()} onCancel={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: 'novels.save' }))
    await screen.findByText('novels.staleConflict')
    expect(screen.getByText('server body')).toBeInTheDocument()
  })

  it('detects a saved draft for the same base_sha and offers restore', async () => {
    window.localStorage.setItem('novel:draft:作品A/第01章.md:sha-100', 'draft body')
    render(<Editor path="作品A/第01章.md" onSaved={vi.fn()} onCancel={vi.fn()} />)
    await screen.findByText('novels.draftRestored')
    fireEvent.click(screen.getByRole('button', { name: 'novels.restoreDraft' }))
    expect((screen.getByLabelText('novels.edit') as HTMLTextAreaElement).value).toBe('draft body')
  })
})

describe('Editor 409 conflict resolution', () => {
  const conflictResult = {
    ok: false,
    status: 409,
    conflict: { current: 'server body', current_sha: 'sha-999' },
  }

  beforeEach(() => {
    vi.clearAllMocks()
    h.writeFile.mockReset() // drop unconsumed mockResolvedValueOnce entries between tests
    window.localStorage.clear()
  })

  it('after a 409, "overwrite" re-saves the user text with base_sha = the conflict current_sha', async () => {
    h.writeFile
      .mockResolvedValueOnce(conflictResult)
      .mockResolvedValueOnce({ ok: true, head: 'sha-1000', pushed: true })
    const onSaved = vi.fn()
    render(<Editor path="作品A/第01章.md" onSaved={onSaved} onCancel={vi.fn()} />)
    fireEvent.change(screen.getByLabelText('novels.edit'), { target: { value: 'my version' } })
    fireEvent.click(screen.getByRole('button', { name: 'novels.save' }))
    await screen.findByText('novels.staleConflict')

    fireEvent.click(screen.getByRole('button', { name: 'novels.conflictOverwrite' }))
    await waitFor(() => expect(h.writeFile).toHaveBeenCalledTimes(2))
    expect(h.writeFile.mock.calls[0][0]).toEqual(
      expect.objectContaining({ content: 'my version', base_sha: 'sha-100' }),
    )
    expect(h.writeFile.mock.calls[1][0]).toEqual(
      expect.objectContaining({ content: 'my version', base_sha: 'sha-999' }),
    )
    await waitFor(() => expect(onSaved).toHaveBeenCalled())
  })

  it('after a 409, "load latest" puts the server text in the textarea, clears the panel, and the next save uses the server sha', async () => {
    h.writeFile
      .mockResolvedValueOnce(conflictResult)
      .mockResolvedValueOnce({ ok: true, head: 'sha-1000', pushed: true })
    render(<Editor path="作品A/第01章.md" onSaved={vi.fn()} onCancel={vi.fn()} />)
    fireEvent.change(screen.getByLabelText('novels.edit'), { target: { value: 'my version' } })
    fireEvent.click(screen.getByRole('button', { name: 'novels.save' }))
    await screen.findByText('novels.staleConflict')

    fireEvent.click(screen.getByRole('button', { name: 'novels.conflictLoadLatest' }))
    expect((screen.getByLabelText('novels.edit') as HTMLTextAreaElement).value).toBe('server body')
    expect(screen.queryByText('novels.staleConflict')).toBeNull()
    // loading the latest does not itself save
    expect(h.writeFile).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByRole('button', { name: 'novels.save' }))
    await waitFor(() => expect(h.writeFile).toHaveBeenCalledTimes(2))
    expect(h.writeFile.mock.calls[1][0]).toEqual(
      expect.objectContaining({ content: 'server body', base_sha: 'sha-999' }),
    )
  })

  it('the conflict panel only offers the two resolution buttons once a 409 happened', async () => {
    h.writeFile.mockResolvedValueOnce(conflictResult)
    render(<Editor path="作品A/第01章.md" onSaved={vi.fn()} onCancel={vi.fn()} />)
    expect(screen.queryByRole('button', { name: 'novels.conflictOverwrite' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'novels.save' }))
    await screen.findByText('novels.staleConflict')
    expect(screen.getByRole('button', { name: 'novels.conflictOverwrite' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'novels.conflictLoadLatest' })).toBeInTheDocument()
  })
})
