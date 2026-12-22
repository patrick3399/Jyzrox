import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'

vi.mock('@/lib/i18n', () => ({
  t: (key: string, vars?: Record<string, string | number>) =>
    vars ? `${key} ${Object.values(vars).join(' ')}` : key,
}))
vi.mock('@/components/LoadingSpinner', () => ({ LoadingSpinner: () => null }))

const h = vi.hoisted(() => ({
  file: {
    path: 'Work/參考/a.txt',
    content: 'line one\nline two\n**not bold**',
    base_sha: 'abc',
    acts: [],
    backlinks: [],
    editable: false as boolean | undefined,
  },
}))
vi.mock('swr', () => ({
  default: () => ({ data: h.file, isLoading: false }),
  mutate: vi.fn(),
}))
vi.mock('@/lib/api', () => ({
  api: {
    novels: {
      readFile: vi.fn(),
      notes: vi.fn(),
      getPrefs: vi.fn().mockResolvedValue({ preferences: {} }),
      putPrefs: vi.fn().mockResolvedValue({ ok: true }),
      getProgress: vi.fn().mockResolvedValue({ position: null }),
      putProgress: vi.fn().mockResolvedValue({ ok: true }),
    },
  },
}))

import { Reader } from '@/components/novels/Reader'

describe('Reader with a read-only (.txt) file', () => {
  it('renders preformatted text with newlines kept, no markdown, no view toggle', () => {
    h.file.editable = false
    const { container } = render(<Reader path="Work/參考/a.txt" canEdit />)
    const pre = screen.getByTestId('reader-content').querySelector('pre') as HTMLElement
    expect(pre.textContent).toBe('line one\nline two\n**not bold**')
    expect(pre.className).toContain('whitespace-pre-wrap')
    expect(container.querySelector('strong')).toBeNull()
    expect(screen.queryByRole('button', { name: 'novels.viewRaw' })).toBeNull()
    expect(container.querySelector('.novel-editable')).toBeNull()
  })

  it('treats a missing editable flag as editable (older API)', () => {
    h.file.editable = undefined
    const { container } = render(<Reader path="Work/01.md" canEdit />)
    expect(container.querySelector('.novel-editable')).not.toBeNull()
    expect(screen.getByRole('button', { name: 'novels.viewRaw' })).toBeInTheDocument()
  })
})
