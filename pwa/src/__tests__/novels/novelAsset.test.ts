import { describe, it, expect } from 'vitest'
import { resolveNovelAssetPath, novelAssetUrl } from '@/lib/novelAsset'

describe('resolveNovelAssetPath', () => {
  it('resolves a chapter-relative image against the chapter directory', () => {
    expect(resolveNovelAssetPath('Work/05.md', 'images/a.png')).toBe('Work/images/a.png')
    expect(resolveNovelAssetPath('Work/05.md', './images/a.png')).toBe('Work/images/a.png')
  })
  it('allows .. from a Setting/ note while staying inside the repo', () => {
    expect(resolveNovelAssetPath('Work/Setting/x.md', '../images/a.png')).toBe('Work/images/a.png')
  })
  it('rejects paths that escape the repo root', () => {
    expect(resolveNovelAssetPath('Work/01.md', '../../x.png')).toBeNull()
    expect(resolveNovelAssetPath('01.md', '../x.png')).toBeNull()
  })
  it('rejects absolute, scheme, protocol-relative and empty srcs', () => {
    expect(resolveNovelAssetPath('Work/01.md', 'https://example.com/a.png')).toBeNull()
    expect(resolveNovelAssetPath('Work/01.md', 'data:image/png;base64,AAAA')).toBeNull()
    expect(resolveNovelAssetPath('Work/01.md', 'pixivimage:123')).toBeNull()
    expect(resolveNovelAssetPath('Work/01.md', '//evil.com/a.png')).toBeNull()
    expect(resolveNovelAssetPath('Work/01.md', '/etc/a.png')).toBeNull()
    expect(resolveNovelAssetPath('Work/01.md', '')).toBeNull()
  })
  it('builds an encoded asset url', () => {
    expect(novelAssetUrl('作品/images/a b.png')).toBe(
      `/api/novels/asset?path=${encodeURIComponent('作品/images/a b.png')}`,
    )
  })
})
