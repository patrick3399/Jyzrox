/**
 * E-Hentai browse cards — the uploader name is plain text.
 *
 * It used to be a button that searched `uploader:<name>` and stopped the card
 * click. Its row sits right under the title, so taps meant to open the gallery
 * kept landing on it and replaced the current search. A tap anywhere on the
 * card, the name included, now opens the gallery.
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { GridCard, ListCard } from '@/components/eh/EhBrowseCards'
import type { EhGallery } from '@/lib/types'

vi.mock('@/lib/i18n', () => ({
  t: (key: string, params?: Record<string, string>) =>
    params ? `${key}:${Object.values(params).join(',')}` : key,
}))

const gallery = {
  gid: 12345,
  token: 'abcdef',
  title: 'Test Gallery',
  title_jpn: '',
  category: 'Doujinshi',
  pages: 30,
  rating: 4.43,
  tags: [],
  thumb: 'https://ehgt.org/thumb/001.jpg',
  uploader: 'some uploader',
  posted_at: 1700000000,
  expunged: false,
} as unknown as EhGallery

describe.each([
  ['GridCard', GridCard],
  ['ListCard', ListCard],
])('EH %s uploader', (_name, Card) => {
  it('test_tapping_uploader_name_opens_the_gallery_instead_of_searching_the_uploader', () => {
    const onClick = vi.fn()
    render(<Card gallery={gallery} onClick={onClick} />)

    const uploader = screen.getByText('some uploader')
    expect(uploader.closest('button')).toBeNull()
    expect(screen.queryByRole('button')).toBeNull()

    fireEvent.click(uploader)
    expect(onClick).toHaveBeenCalledTimes(1)
  })
})
