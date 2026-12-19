import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'

vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/components/AppImage', () => ({ AppImage: () => null }))
vi.mock('@/components/VirtualGrid', () => ({
  VirtualGrid: ({
    items,
    renderItem,
  }: {
    items: unknown[]
    renderItem: (item: unknown) => React.ReactNode
  }) => <div>{items.map((item) => renderItem(item))}</div>,
}))
vi.mock('@/lib/api', () => ({
  api: {
    history: {
      list: vi.fn(async () => ({
        total: 3,
        items: [
          { id: 1, source: 'fanbox', source_id: 'a', title: 'A', thumb: null, viewed_at: null },
          { id: 2, source: 'local', source_id: 'b', title: 'B', thumb: null, viewed_at: null },
          { id: 3, source: 'exhentai', source_id: 'c', title: 'C', thumb: null, viewed_at: null },
        ],
      })),
      delete: vi.fn(),
      clear: vi.fn(),
    },
  },
}))

import HistoryPage from '@/app/history/page'

describe('history page source names', () => {
  it('names a fanbox, local and exhentai entry like the gallery cards do, not the raw key', async () => {
    render(<HistoryPage />)
    expect(await screen.findByText('Fanbox')).toBeTruthy()
    expect(screen.getByText('Local')).toBeTruthy()
    expect(screen.getByText('ExHentai')).toBeTruthy()
    expect(screen.queryByText('fanbox')).toBeNull()
  })
})
