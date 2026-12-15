import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'

// The bug this guards: the bottom prev/next row of the chapter page only reserved
// `--fab-offset` (4.5rem) under itself, but the floating button stack (scroll-to-top
// shifted up by --fab-offset, plus the BackButton) reaches higher than that, so the
// "next chapter" link ended up under the FABs at the end of the page. The row must
// reserve `--fab-stack-clearance`, and that token must stay derived from the real
// FAB geometry (second describe block).

vi.mock('@/lib/i18n', () => ({ t: (key: string) => key }))
vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => 'en' }))
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), back: vi.fn(), replace: vi.fn() }),
  usePathname: () => '/novels/作品A/第02章',
  useParams: () => ({ work: '作品A', chapter: '第02章' }),
  useSearchParams: () => new URLSearchParams('path=作品A/第02章.md'),
}))
vi.mock('swr', () => ({
  default: () => ({
    data: {
      chapters: [
        { name: '第01章', path: '作品A/第01章.md' },
        { name: '第02章', path: '作品A/第02章.md' },
        { name: '第03章', path: '作品A/第03章.md' },
      ],
    },
    isLoading: false,
  }),
  mutate: vi.fn(),
}))
vi.mock('@/hooks/useProfile', () => ({ useProfile: () => ({ data: { role: 'admin' } }) }))
vi.mock('@/lib/api', () => ({
  api: { novels: { listChapters: vi.fn(), readFile: vi.fn(), listWorkFiles: vi.fn() } },
}))
vi.mock('@/components/novels/Reader', () => ({ Reader: () => <div /> }))
vi.mock('@/components/novels/Editor', () => ({ Editor: () => <div /> }))
vi.mock('@/components/novels/HistoryPanel', () => ({ HistoryPanel: () => <div /> }))
vi.mock('@/components/novels/FormatPanel', () => ({ FormatPanel: () => <div /> }))

import NovelChapterPage from '@/app/novels/[work]/[chapter]/page'

describe('chapter page bottom nav clearance', () => {
  it('reserves --fab-stack-clearance, not just --fab-offset, under the bottom prev/next row', () => {
    render(<NovelChapterPage />)
    const bottom = screen.getByTestId('chapter-nav-bottom')
    expect(bottom.className).toContain('var(--fab-stack-clearance)')
    expect(bottom.className).not.toContain('var(--fab-offset)')
  })
})

const SRC = path.resolve(__dirname, '../..')
const read = (rel: string) => readFileSync(path.resolve(SRC, rel), 'utf8')

function grab(src: string, re: RegExp, what: string): number {
  const m = re.exec(src)
  if (!m) {
    throw new Error(
      `FAB geometry changed: could not find ${what} (${re}). ` +
        'Re-derive --fab-stack-clearance in globals.css and update this test.',
    )
  }
  return Number(m[1])
}

describe('--fab-stack-clearance covers the FAB stack on both breakpoints', () => {
  const floating = read('components/FloatingActions.tsx')
  const back = read('components/BackButton.tsx')
  const shell = read('components/LayoutShell.tsx')
  const css = read('app/globals.css')

  const fabMobileBottom = grab(
    floating,
    /bottom-\[calc\(\s*([\d.]+)rem\s*\+/,
    'FloatingActions mobile bottom',
  )
  const fabSize = grab(floating, /\bw-(\d+)\b/, 'FloatingActions size') * 0.25
  const fabDesktopBottom = grab(floating, /lg:bottom-(\d+)\b/, 'FloatingActions lg:bottom') * 0.25
  const backBottom = grab(back, /bottom-\[calc\(\s*([\d.]+)rem\s*\+/, 'BackButton bottom')
  const backSize = grab(back, /\bw-(\d+)\b/, 'BackButton size') * 0.25
  const offset = grab(back, /--fab-offset',\s*'([\d.]+)rem'/, 'BackButton --fab-offset value')
  const shellMainPad = grab(
    shell,
    /pb-\[calc\(\s*([\d.]+)rem\s*\+\s*var\(--sab\)\s*\)\]/,
    'LayoutShell main mobile padding',
  )
  const shellInnerPad = grab(shell, /\bpy-(\d+)\b/, 'LayoutShell inner py') * 0.25

  const clearanceRe =
    /--fab-stack-clearance:\s*calc\(\s*([\d.]+)rem\s*\+\s*var\(--fab-offset,\s*0rem\)\s*\)/g
  const defs = [...css.matchAll(clearanceRe)].map((m) => Number(m[1]))

  it('defines the token for the base and the lg breakpoint', () => {
    expect(
      defs.length,
      'globals.css must define --fab-stack-clearance twice (base :root, then lg media block) as calc(Xrem + var(--fab-offset, 0rem))',
    ).toBe(2)
  })

  it('mobile: clearance clears the scroll-to-top button lifted by the BackButton offset', () => {
    const stackTop = fabMobileBottom + offset + fabSize
    const shellPadding = shellMainPad + shellInnerPad
    const need = stackTop - shellPadding
    expect(defs[0] + offset, 'mobile clearance (rem)').toBeGreaterThanOrEqual(need)
  })

  it('desktop: clearance clears the BackButton and the scroll-to-top button', () => {
    const stackTop = Math.max(backBottom + backSize, fabDesktopBottom + fabSize)
    const need = stackTop - shellInnerPad
    expect(defs[1] + offset, 'desktop clearance (rem)').toBeGreaterThanOrEqual(need)
  })
})
