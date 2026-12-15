/**
 * The reader-settings trigger is not a Base UI Trigger, so on touch the popover
 * counts a tap on it as an outside press and closes on pointer-down; the click
 * that follows must not reopen it. The stub popover exposes `onOpenChange` so the
 * test can play that dismissal.
 */
import { act, fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/lib/i18n', () => ({ t: (key: string) => key }))

const pop = vi.hoisted(() => ({
  onOpenChange: null as null | ((open: boolean) => void),
}))

vi.mock('@/components/ui/popover', () => ({
  Popover: (props: { open: boolean; onOpenChange: (open: boolean) => void }) => {
    pop.onOpenChange = props.onOpenChange
    return <div data-testid="stub-popover" data-open={String(props.open)} />
  },
}))

import { ReaderSettings, DEFAULT_READER_PREFS } from '@/components/novels/ReaderSettings'

function renderSettings() {
  render(<ReaderSettings prefs={DEFAULT_READER_PREFS} onChange={vi.fn()} />)
  return screen.getByRole('button', { name: 'novels.readerSettings' })
}

/** One tap: pointerdown, (optional outside-press dismissal), then click. */
function tap(button: HTMLElement, dismissOnPress: boolean) {
  fireEvent.pointerDown(button)
  if (dismissOnPress) act(() => pop.onOpenChange?.(false))
  fireEvent.click(button)
}

const isOpen = () => screen.getByTestId('stub-popover').getAttribute('data-open')

beforeEach(() => {
  pop.onOpenChange = null
})

describe('ReaderSettings trigger toggle', () => {
  it('test_second_tap_on_trigger_stays_closed_after_outside_press_dismissal', () => {
    const button = renderSettings()

    tap(button, false)
    expect(isOpen()).toBe('true')
    expect(button).toHaveAttribute('aria-expanded', 'true')

    // Second tap: pointer-down dismisses (outside press), then click arrives.
    tap(button, true)

    expect(isOpen()).toBe('false')
    expect(button).toHaveAttribute('aria-expanded', 'false')
  })

  it('test_tap_while_open_without_dismissal_closes_it', () => {
    const button = renderSettings()
    tap(button, false)
    expect(isOpen()).toBe('true')

    tap(button, false)

    expect(isOpen()).toBe('false')
    expect(button).toHaveAttribute('aria-expanded', 'false')
  })

  it('test_tap_after_dismissed_close_reopens_it', () => {
    const button = renderSettings()
    tap(button, false)
    tap(button, true)
    expect(isOpen()).toBe('false')

    tap(button, false)

    expect(isOpen()).toBe('true')
  })
})
