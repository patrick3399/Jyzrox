import { describe, it, expect, vi } from 'vitest'
import { render } from '@testing-library/react'

vi.mock('@/lib/i18n', () => ({ t: (key: string) => key }))

import { MarkdownView } from '@/components/novels/MarkdownView'

describe('MarkdownView images', () => {
  it('points a relative image at the asset endpoint, lazy and width-capped', () => {
    const { container } = render(
      <MarkdownView content={'![圖](images/a.png)'} acts={[]} path="Work/05.md" />,
    )
    const img = container.querySelector('img') as HTMLImageElement
    expect(img.getAttribute('src')).toBe(
      `/api/novels/asset?path=${encodeURIComponent('Work/images/a.png')}`,
    )
    expect(img.getAttribute('loading')).toBe('lazy')
    expect(img.style.maxWidth).toBe('100%')
  })

  it('resolves .. against a Setting note directory', () => {
    const { container } = render(
      <MarkdownView content={'![](../images/a.png)'} acts={[]} path="Work/Setting/x.md" />,
    )
    expect(container.querySelector('img')?.getAttribute('src')).toContain(
      encodeURIComponent('Work/images/a.png'),
    )
  })

  it.each(['https://example.com/a.png', 'pixivimage:123', '../../x.png'])(
    'renders only the alt text (no img) for %s',
    (src) => {
      const { container } = render(
        <MarkdownView content={`![替代文字](${src})`} acts={[]} path="Work/01.md" />,
      )
      expect(container.querySelector('img')).toBeNull()
      expect(container.textContent).toContain('替代文字')
    },
  )
})
