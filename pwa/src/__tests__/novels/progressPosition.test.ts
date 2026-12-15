import { describe, it, expect } from 'vitest'
import {
  parseProgressPosition,
  formatProgressPosition,
  novelChapterHref,
  NOVEL_READ_DONE_PCT,
} from '@/lib/novels'

describe('parseProgressPosition', () => {
  it('new format line|act|pct parses all three integers', () => {
    expect(parseProgressPosition('line:12|act:1|pct:40')).toEqual({ line: 12, act: 1, pct: 40 })
  })

  it('legacy act|offset format still parses (no line, no pct)', () => {
    const p = parseProgressPosition('act:2|offset:300')
    expect(p).toEqual({ act: 2, offset: 300 })
    expect(p.line).toBeUndefined()
    expect(p.pct).toBeUndefined()
  })

  it('null, undefined and empty string give an empty object', () => {
    expect(parseProgressPosition(null)).toEqual({})
    expect(parseProgressPosition(undefined)).toEqual({})
    expect(parseProgressPosition('')).toEqual({})
  })

  it('unknown keys and non-integer values are ignored', () => {
    expect(parseProgressPosition('foo:1|line:abc|act:3|pct:1.5|bogus|pct:50')).toEqual({
      act: 3,
      pct: 50,
    })
  })
})

describe('formatProgressPosition', () => {
  it('includes line when given', () => {
    expect(formatProgressPosition({ line: 12, act: 1, pct: 40 })).toBe('line:12|act:1|pct:40')
  })
  it('omits line when undefined', () => {
    expect(formatProgressPosition({ act: 0, pct: 0 })).toBe('act:0|pct:0')
  })
  it('round-trips through parseProgressPosition', () => {
    expect(parseProgressPosition(formatProgressPosition({ line: 7, act: 2, pct: 95 }))).toEqual({
      line: 7,
      act: 2,
      pct: 95,
    })
  })
})

describe('NOVEL_READ_DONE_PCT', () => {
  it('is 95', () => {
    expect(NOVEL_READ_DONE_PCT).toBe(95)
  })
})

describe('novelChapterHref line param', () => {
  const base = novelChapterHref('作品A', '第01章', '作品A/第01章.md')

  it('3-arg and 4-arg outputs are unchanged', () => {
    expect(base).toBe(
      `/novels/${encodeURIComponent('作品A')}/${encodeURIComponent('第01章')}?path=${encodeURIComponent('作品A/第01章.md')}`,
    )
    expect(novelChapterHref('作品A', '第01章', '作品A/第01章.md', 'extra')).toBe(
      base + '&cat=extra',
    )
  })

  it('line without cat appends &line=N', () => {
    expect(novelChapterHref('作品A', '第01章', '作品A/第01章.md', undefined, 12)).toBe(
      base + '&line=12',
    )
  })

  it('line with cat appends &cat= first, then &line=', () => {
    expect(novelChapterHref('作品A', '第01章', '作品A/第01章.md', 'extra', 12)).toBe(
      base + '&cat=extra&line=12',
    )
  })

  it('zero, negative and non-integer line is ignored', () => {
    expect(novelChapterHref('作品A', '第01章', '作品A/第01章.md', undefined, 0)).toBe(base)
    expect(novelChapterHref('作品A', '第01章', '作品A/第01章.md', undefined, -3)).toBe(base)
    expect(novelChapterHref('作品A', '第01章', '作品A/第01章.md', undefined, 1.5)).toBe(base)
  })
})
