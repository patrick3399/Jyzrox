import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, act } from '@testing-library/react'

// Guards the reading-progress contract (novel UX P1, section A):
//  - position format `line:<N>|act:<K>|pct:<P>` (legacy `act:K|offset:Y` still restores)
//  - restore scrolls to the last block with data-line-start <= saved line
//  - NOTHING is saved for a path before its restore step finished (Next scroll-to-top race)
//  - ?line= target (search hit) wins over saved progress and is highlighted for 2.5 s
//  - successful saves refresh the work / works-list SWR caches
// jsdom has no layout, so rects / scroll metrics are stubbed per element.

vi.mock('@/lib/i18n', () => ({
  t: (key: string, vars?: Record<string, string | number>) =>
    vars ? `${key} ${Object.values(vars).join(' ')}` : key,
}))
vi.mock('@/components/LoadingSpinner', () => ({
  LoadingSpinner: () => <span data-testid="loading-spinner" />,
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const h = vi.hoisted(() => {
  const mockFile = {
    path: '作品A/第01章.md',
    // line 1 h1 | 3 h3(act-0) | 5 p | 7 p | 9 h3(act-1) | 11 p
    content: '# 第一章\n\n### 幕一\n\n正文一。\n\n正文二。\n\n### 幕二\n\n正文三。\n',
    base_sha: 'abc1234',
    acts: [
      { index: 0, title: '幕一', line: 2 },
      { index: 1, title: '幕二', line: 8 },
    ],
    backlinks: [],
  }
  return {
    mockFile,
    mutate: vi.fn(),
    getProgress: vi.fn(),
    putProgress: vi.fn(),
    scrollIntoView: vi.fn(),
  }
})

vi.mock('swr', () => ({
  default: (key: unknown) => {
    if (Array.isArray(key) && key[0] === 'novel-file') return { data: h.mockFile, isLoading: false }
    return { data: { notes: [] }, isLoading: false }
  },
  mutate: h.mutate,
}))

vi.mock('@/lib/api', () => ({
  api: {
    novels: {
      readFile: vi.fn(),
      notes: vi.fn().mockResolvedValue({ notes: [] }),
      getPrefs: vi.fn().mockResolvedValue({ preferences: {} }),
      putPrefs: vi.fn().mockResolvedValue({ ok: true }),
      getProgress: h.getProgress,
      putProgress: h.putProgress,
    },
  },
}))

import { Reader } from '@/components/novels/Reader'

const PATH = '作品A/第01章.md'
const WORK = '作品A'
const POSITION_RE = /^line:\d+\|act:\d+\|pct:\d+$/

function defer<T>() {
  let resolve!: (v: T) => void
  const promise = new Promise<T>((r) => {
    resolve = r
  })
  return { promise, resolve }
}

async function flush() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(50)
  })
}

async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

function scrolledElements(): Element[] {
  return h.scrollIntoView.mock.contexts as Element[]
}

const origRect = Element.prototype.getBoundingClientRect
const origScrollIntoView = Element.prototype.scrollIntoView

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers()
  window.localStorage.clear()
  Object.defineProperty(window, 'innerHeight', { value: 800, configurable: true, writable: true })
  Object.defineProperty(window, 'scrollY', { value: 0, configurable: true, writable: true })
  // Every block sits at y = lineStart * 50 (viewport coords at scrollY 0); the article
  // is 4000px tall starting at 0, so pct stays well below 100 without scrolling.
  Element.prototype.getBoundingClientRect = function (this: Element) {
    const el = this as HTMLElement
    const ls = el.dataset?.lineStart
    const y = ls ? Number(ls) * 50 : 0
    if (
      el.dataset?.testid === 'reader-content' ||
      el.getAttribute?.('data-testid') === 'reader-content'
    ) {
      return {
        top: 0,
        bottom: 4000,
        left: 0,
        right: 800,
        width: 800,
        height: 4000,
        x: 0,
        y: 0,
        toJSON() {},
      }
    }
    return {
      top: y,
      bottom: y + 40,
      left: 0,
      right: 800,
      width: 800,
      height: 40,
      x: 0,
      y,
      toJSON() {},
    }
  }
  Element.prototype.scrollIntoView = h.scrollIntoView
  h.putProgress.mockResolvedValue({ ok: true })
  h.getProgress.mockResolvedValue({ path: PATH, position: null })
})

afterEach(() => {
  Element.prototype.getBoundingClientRect = origRect
  Element.prototype.scrollIntoView = origScrollIntoView
  vi.useRealTimers()
})

describe('Reader progress restore', () => {
  it('saved line:8 scrolls to the block with the last data-line-start <= 8 (line 7), not the act heading', async () => {
    h.getProgress.mockResolvedValue({ path: PATH, position: 'line:8|act:0|pct:30' })
    const { container } = render(<Reader path={PATH} />)
    await flush()
    const expected = container.querySelector('[data-line-start="7"]')
    expect(expected).not.toBeNull()
    expect(scrolledElements()).toEqual([expected])
    expect(h.scrollIntoView).toHaveBeenCalledWith({ block: 'start' })
  })

  it('legacy act:1|offset:999 position scrolls to #act-1', async () => {
    h.getProgress.mockResolvedValue({ path: PATH, position: 'act:1|offset:999' })
    const { container } = render(<Reader path={PATH} />)
    await flush()
    expect(scrolledElements()).toEqual([container.querySelector('#act-1')])
  })
})

describe('Reader progress save', () => {
  it('a scroll event before getProgress resolves is not saved (restore race), a scroll after is', async () => {
    const d = defer<{ path: string; position: string | null }>()
    h.getProgress.mockReturnValue(d.promise)
    render(<Reader path={PATH} />)
    await flush()

    act(() => {
      window.dispatchEvent(new Event('scroll'))
    })
    await advance(1500)
    expect(h.putProgress).not.toHaveBeenCalled()

    d.resolve({ path: PATH, position: null })
    await flush()

    act(() => {
      window.dispatchEvent(new Event('scroll'))
    })
    await advance(1500)
    expect(h.putProgress).toHaveBeenCalledTimes(1)
    expect(h.putProgress.mock.calls[0][0]).toBe(PATH)
    expect(h.putProgress.mock.calls[0][1]).toMatch(POSITION_RE)
  })

  it('a failed getProgress still unlocks saving (restore step finished)', async () => {
    h.getProgress.mockRejectedValue(new Error('offline'))
    render(<Reader path={PATH} />)
    await flush()
    act(() => {
      window.dispatchEvent(new Event('scroll'))
    })
    await advance(1500)
    expect(h.putProgress).toHaveBeenCalledTimes(1)
    expect(h.putProgress.mock.calls[0][1]).toMatch(POSITION_RE)
  })

  it('after a successful putProgress the work and works-list progress caches are revalidated', async () => {
    render(<Reader path={PATH} />)
    await flush()
    act(() => {
      window.dispatchEvent(new Event('scroll'))
    })
    await advance(1500)
    expect(h.putProgress).toHaveBeenCalled()
    expect(h.mutate).toHaveBeenCalledWith(['novel-progress', WORK])
    expect(h.mutate).toHaveBeenCalledWith('novel-progress-all')
  })
})

describe('Reader targetLine (search hit)', () => {
  it('targetLine scrolls to that block once, ignores saved progress, highlights then clears after 2500 ms', async () => {
    h.getProgress.mockResolvedValue({ path: PATH, position: 'line:1|act:1|pct:50' })
    const { container } = render(<Reader path={PATH} targetLine={7} />)
    await flush()
    const target = container.querySelector('[data-line-start="7"]') as HTMLElement
    expect(target).not.toBeNull()
    expect(scrolledElements()).toEqual([target])
    expect(target.getAttribute('data-search-target')).toBe('true')
    expect(container.querySelectorAll('[data-search-target]')).toHaveLength(1)

    await advance(2600)
    expect(container.querySelector('[data-search-target]')).toBeNull()
    // still exactly one scroll: the saved line:1 / act:1 restore never ran
    expect(scrolledElements()).toEqual([target])
  })

  it('targetLine inside a block (line 6, blank) lands on the last block starting <= 6 (line 5)', async () => {
    const { container } = render(<Reader path={PATH} targetLine={6} />)
    await flush()
    expect(scrolledElements()).toEqual([container.querySelector('[data-line-start="5"]')])
  })
})
