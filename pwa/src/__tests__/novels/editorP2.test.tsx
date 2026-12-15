import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, createEvent, waitFor, within } from '@testing-library/react'

// Novel UX P2 Editor contract: Ctrl/Cmd+S saves, action row above the textarea,
// discard-confirm on dirty Cancel, beforeunload guard while dirty.

vi.mock('@/lib/i18n', () => ({ t: (key: string) => key }))
vi.mock('@/components/LoadingSpinner', () => ({
  LoadingSpinner: () => <span data-testid="loading-spinner" />,
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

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
vi.mock('swr', () => ({ default: () => ({ data: h.mockFile, isLoading: false }) }))
vi.mock('@/lib/api', () => ({
  api: { novels: { readFile: vi.fn().mockResolvedValue(h.mockFile), writeFile: h.writeFile } },
}))

import { Editor } from '@/components/novels/Editor'

const PATH = '作品A/第01章.md'
const textarea = () => screen.getByLabelText('novels.edit') as HTMLTextAreaElement
const type = (v: string) => fireEvent.change(textarea(), { target: { value: v } })

beforeEach(() => {
  vi.clearAllMocks()
  window.localStorage.clear()
  h.writeFile.mockResolvedValue({ ok: true, head: 'sha-200', pushed: true })
})

describe('Editor save shortcut', () => {
  for (const mod of ['ctrlKey', 'metaKey'] as const) {
    it(`${mod === 'ctrlKey' ? 'Ctrl' : 'Meta'}+S on the editor saves once and is preventDefault-ed`, async () => {
      render(<Editor path={PATH} onSaved={vi.fn()} onCancel={vi.fn()} />)
      type('edited')
      const ev = createEvent.keyDown(textarea(), { key: 's', [mod]: true })
      fireEvent(textarea(), ev)
      expect(ev.defaultPrevented).toBe(true)
      await waitFor(() => expect(h.writeFile).toHaveBeenCalledTimes(1))
      expect(h.writeFile).toHaveBeenCalledWith(expect.objectContaining({ content: 'edited' }))
    })
  }
})

describe('Editor layout', () => {
  it('commit-message input and Save button come before the textarea in DOM order', () => {
    render(<Editor path={PATH} onSaved={vi.fn()} onCancel={vi.fn()} />)
    const before = (el: Element) =>
      !!(el.compareDocumentPosition(textarea()) & Node.DOCUMENT_POSITION_FOLLOWING)
    expect(before(screen.getByPlaceholderText('novels.commitMessage'))).toBe(true)
    expect(before(screen.getByRole('button', { name: 'novels.save' }))).toBe(true)
  })
})

describe('Editor discard guard', () => {
  it('Cancel when not dirty calls onCancel immediately without a dialog', () => {
    const onCancel = vi.fn()
    render(<Editor path={PATH} onSaved={vi.fn()} onCancel={onCancel} />)
    fireEvent.click(screen.getByRole('button', { name: 'novels.cancel' }))
    expect(onCancel).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('alertdialog')).toBeNull()
  })

  it('Cancel when dirty opens an alertdialog; onCancel only fires after confirming novels.discardChanges', async () => {
    const onCancel = vi.fn()
    render(<Editor path={PATH} onSaved={vi.fn()} onCancel={onCancel} />)
    type('edited')
    fireEvent.click(screen.getByRole('button', { name: 'novels.cancel' }))
    const dialog = await screen.findByRole('alertdialog')
    expect(within(dialog).getByText('novels.discardChangesTitle')).toBeInTheDocument()
    expect(onCancel).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'novels.discardChanges' }))
    expect(onCancel).toHaveBeenCalledTimes(1)
  })
})

describe('Editor beforeunload guard', () => {
  const fire = () => {
    const ev = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(ev)
    return ev.defaultPrevented
  }

  it('beforeunload is default-prevented while dirty and not once the text is back to the server text', () => {
    render(<Editor path={PATH} onSaved={vi.fn()} onCancel={vi.fn()} />)
    expect(fire()).toBe(false)
    type('edited')
    expect(fire()).toBe(true)
    type('original body')
    expect(fire()).toBe(false)
  })
})
