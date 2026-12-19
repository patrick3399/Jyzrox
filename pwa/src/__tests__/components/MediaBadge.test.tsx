import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'

import { MediaBadge } from '@/components/MediaBadge'

describe('MediaBadge', () => {
  it('shows the formatted duration for a video', () => {
    render(<MediaBadge mediaType="video" duration={83.4} />)
    expect(screen.getByTestId('image-video-badge')).toHaveTextContent(/^1:23$/)
  })

  it('falls back to the video label while the duration is unknown', () => {
    render(<MediaBadge mediaType="video" duration={null} />)
    expect(screen.getByTestId('image-video-badge')).toHaveTextContent(/^Video/)
  })

  it('labels a GIF', () => {
    render(<MediaBadge mediaType="gif" duration={null} />)
    expect(screen.getByTestId('image-gif-badge')).toHaveTextContent(/^GIF$/)
  })

  it('renders nothing for a still image', () => {
    const { container } = render(<MediaBadge mediaType="image" duration={null} />)
    expect(container).toBeEmptyDOMElement()
  })
})
