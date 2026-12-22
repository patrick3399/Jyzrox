/**
 * The first-visit help says "press any key to close". The key must do only that:
 * the Reader's own shortcuts listen on the same `window`, where stopPropagation()
 * does not keep them from running, so Escape also left the Reader.
 */
import { describe, it, expect, vi, beforeAll, beforeEach, afterEach } from 'vitest'
import { render, fireEvent, screen } from '@testing-library/react'
import Reader from '@/components/Reader'
import type { GalleryImage } from '@/lib/types'

const nav = vi.hoisted(() => ({ back: vi.fn(), push: vi.fn(), replace: vi.fn() }))

vi.mock('next/navigation', () => ({
  useRouter: () => nav,
  useParams: () => ({}),
  useSearchParams: () => new URLSearchParams(''),
  usePathname: () => '/reader/local/1',
}))

vi.mock('@/lib/i18n', () => ({ t: (key: string) => key }))

vi.mock('@/lib/api', () => ({
  api: {
    library: {
      saveProgress: vi.fn().mockResolvedValue(undefined),
      deleteImage: vi.fn().mockResolvedValue(undefined),
      favoriteImage: vi.fn().mockResolvedValue(undefined),
      unfavoriteImage: vi.fn().mockResolvedValue(undefined),
      getProgress: vi.fn().mockResolvedValue(null),
    },
  },
}))

vi.mock('@/components/AppImage', () => ({
  AppImage: ({ src, alt }: { src: string; alt: string }) => <img src={src} alt={alt} />,
}))

class AutoFireResizeObserver {
  private callback: ResizeObserverCallback
  constructor(callback: ResizeObserverCallback) {
    this.callback = callback
  }
  observe(target: Element) {
    const rect = {
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON() {},
    }
    this.callback(
      [{ target, contentRect: rect } as unknown as ResizeObserverEntry],
      this as unknown as ResizeObserver,
    )
  }
  unobserve() {}
  disconnect() {}
}

beforeAll(() => {
  vi.stubGlobal('ResizeObserver', AutoFireResizeObserver)
  vi.stubGlobal('matchMedia', () => ({ matches: false }))
  vi.stubGlobal(
    'Image',
    class {
      src = ''
      onload: (() => void) | null = null
      onerror: (() => void) | null = null
    },
  )
})

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
})

const IMAGES = [1, 2, 3].map((page) => ({
  id: page,
  gallery_id: 1,
  page_num: page,
  filename: `${page}.png`,
  width: 800,
  height: 1200,
  file_path: `/data/test/${page}.png`,
  thumb_path: `/data/test/thumbs/${page}.png`,
  file_size: 1000,
  file_hash: `hash${page}`,
  media_type: 'image' as const,
  duration: null,
})) as GalleryImage[]

function renderReader() {
  render(
    <Reader
      source="local"
      sourceId="1"
      backHref="/library/local/1"
      downloadStatus="complete"
      images={IMAGES}
      totalPages={3}
      initialPage={1}
    />,
  )
}

const left = () =>
  nav.back.mock.calls.length + nav.push.mock.calls.length + nav.replace.mock.calls.length
const help = () => screen.queryByText('reader.helpTapCenter')
const counter = () => screen.getByTitle('reader.jumpToPage').textContent

describe('Reader first-visit help', () => {
  it.each(['Escape', 'ArrowUp', 'ArrowRight', 'ArrowDown'])(
    '%s closes the help without acting on the Reader behind it',
    (key) => {
      renderReader()
      expect(help()).not.toBeNull()

      fireEvent.keyDown(document.body, { key })

      expect(help()).toBeNull()
      expect(left()).toBe(0)
      expect(counter()).toBe('1 / 3')
    },
  )

  it('Escape leaves the Reader once the help is closed', () => {
    renderReader()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(left()).toBe(1)
  })
})
