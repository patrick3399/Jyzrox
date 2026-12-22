import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render } from '@testing-library/react'

// Graph chapter nodes carry repo-relative file paths as ids; clicking one must open
// that chapter (not be ignored as it was before novel UX P2).

const h = vi.hoisted(() => ({
  push: vi.fn(),
  props: null as null | { onNodeClick: (n: Record<string, unknown>) => void },
}))
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: h.push, replace: vi.fn(), back: vi.fn() }),
}))
// KnowledgeGraph imports ForceGraph2D via next/dynamic; capture the props it is given.
vi.mock('next/dynamic', () => ({
  default: () => (props: { onNodeClick: (n: Record<string, unknown>) => void }) => {
    h.props = props
    return null
  },
}))

import { KnowledgeGraph } from '@/components/novels/KnowledgeGraph'
import { graphNodeHref } from '@/lib/novels/graphModel'
import { novelChapterHref, novelNoteHref } from '@/lib/novels'

beforeEach(() => {
  vi.clearAllMocks()
  h.props = null
})

describe('graphNodeHref', () => {
  it('a note node id maps to the note card href', () => {
    expect(graphNodeHref({ id: '作品A/Setting/設定-張三.md', type: 'note' })).toBe(
      novelNoteHref('作品A/Setting/設定-張三.md'),
    )
  })

  it('a chapter node id (nested path) maps to the chapter href with work = first segment and the .md stem', () => {
    expect(graphNodeHref({ id: '作品A/Extra/番外1.md', type: 'chapter' })).toBe(
      novelChapterHref('作品A', '番外1', '作品A/Extra/番外1.md'),
    )
  })

  it('a .txt chapter id has its .txt extension stripped from the stem', () => {
    expect(graphNodeHref({ id: '作品A/參考.txt', type: 'chapter' })).toBe(
      novelChapterHref('作品A', '參考', '作品A/參考.txt'),
    )
  })
})

describe('KnowledgeGraph node click', () => {
  const data = { nodes: [], edges: [] }

  it('clicking a chapter node pushes the chapter href', () => {
    render(<KnowledgeGraph data={data} />)
    h.props?.onNodeClick({ id: '作品A/Extra/番外1.md', type: 'chapter', label: '番外1.md' })
    expect(h.push).toHaveBeenCalledWith(novelChapterHref('作品A', '番外1', '作品A/Extra/番外1.md'))
  })

  it('clicking a note node still pushes the note href', () => {
    render(<KnowledgeGraph data={data} />)
    h.props?.onNodeClick({ id: '作品A/Setting/設定-張三.md', type: 'note', label: '張三' })
    expect(h.push).toHaveBeenCalledWith(novelNoteHref('作品A/Setting/設定-張三.md'))
  })
})
