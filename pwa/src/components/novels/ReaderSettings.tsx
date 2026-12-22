'use client'

import { useRef, useState } from 'react'
import { Minus, Plus, Type } from 'lucide-react'
import { t } from '@/lib/i18n'
import { Button } from '@/components/ui/button'
import { Popover } from '@/components/ui/popover'

export type ReaderTheme = 'light' | 'dark' | 'sepia'
export type ReaderLineHeight = 1.6 | 1.8 | 2
export type ReaderWidth = 'narrow' | 'medium' | 'wide'

export interface ReaderPrefs {
  fontSize: number
  theme: ReaderTheme
  lineHeight: ReaderLineHeight
  width: ReaderWidth
}

export const DEFAULT_READER_PREFS: ReaderPrefs = {
  fontSize: 18,
  theme: 'dark',
  lineHeight: 1.8,
  width: 'medium',
}

/** Article max-width per width pref. */
export const READER_WIDTH_CSS: Record<ReaderWidth, string> = {
  narrow: '36rem',
  medium: '44rem',
  wide: 'none',
}

const THEMES: { key: ReaderTheme; labelKey: string }[] = [
  { key: 'light', labelKey: 'novels.themeLight' },
  { key: 'dark', labelKey: 'novels.themeDark' },
  { key: 'sepia', labelKey: 'novels.themeSepia' },
]

const LINE_HEIGHTS: { value: ReaderLineHeight; label: string }[] = [
  { value: 1.6, label: '1.6' },
  { value: 1.8, label: '1.8' },
  { value: 2, label: '2.0' },
]

const WIDTHS: { key: ReaderWidth; labelKey: string }[] = [
  { key: 'narrow', labelKey: 'novels.widthNarrow' },
  { key: 'medium', labelKey: 'novels.widthMedium' },
  { key: 'wide', labelKey: 'novels.widthWide' },
]

const segmentClass = (active: boolean) =>
  `rounded border px-2 py-1 text-xs ${
    active ? 'border-vault-accent text-vault-text' : 'border-vault-border text-vault-text-muted'
  }`

export function ReaderSettings({
  prefs,
  onChange,
}: {
  prefs: ReaderPrefs
  onChange: (next: ReaderPrefs) => void
}) {
  const [open, setOpen] = useState(false)
  // Open state at pointer-down: the trigger is not a Base UI Trigger, so a tap on it is an
  // outside press that closes the popover before click; click must not reopen it.
  const openAtPointerDownRef = useRef<boolean | null>(null)
  const [anchor, setAnchor] = useState<HTMLElement | null>(null)

  return (
    <>
      <Button
        ref={setAnchor}
        variant="secondary"
        size="sm"
        className="shrink-0 text-xs"
        aria-label={t('novels.readerSettings')}
        aria-expanded={open}
        onPointerDownCapture={() => {
          openAtPointerDownRef.current = open
        }}
        onClick={() => {
          const wasOpen = openAtPointerDownRef.current ?? open
          openAtPointerDownRef.current = null
          setOpen(!wasOpen)
        }}
      >
        <Type className="size-3" />
        <span className="hidden sm:inline">{t('novels.readerSettings')}</span>
      </Button>
      <Popover
        open={open}
        onOpenChange={setOpen}
        anchor={anchor}
        ariaLabel={t('novels.readerSettings')}
        className="flex w-72 max-w-[calc(100vw-1rem)] flex-col gap-3 p-3"
      >
        <div className="flex items-center justify-between gap-2" aria-label={t('novels.fontSize')}>
          <span className="text-xs text-vault-text-muted">{t('novels.fontSize')}</span>
          <div className="flex items-center gap-2">
            <Button
              variant="secondary"
              size="icon-sm"
              aria-label={`${t('novels.fontSize')} -`}
              onClick={() => onChange({ ...prefs, fontSize: Math.max(12, prefs.fontSize - 1) })}
            >
              <Minus className="size-3" />
            </Button>
            <span
              className="w-6 text-center text-sm text-vault-text"
              data-testid="reader-font-size"
            >
              {prefs.fontSize}
            </span>
            <Button
              variant="secondary"
              size="icon-sm"
              aria-label={`${t('novels.fontSize')} +`}
              onClick={() => onChange({ ...prefs, fontSize: Math.min(32, prefs.fontSize + 1) })}
            >
              <Plus className="size-3" />
            </Button>
          </div>
        </div>

        <div className="flex items-center justify-between gap-2">
          <span className="text-xs text-vault-text-muted">{t('novels.lineHeight')}</span>
          <div className="flex items-center gap-1" role="group" aria-label={t('novels.lineHeight')}>
            {LINE_HEIGHTS.map((lh) => (
              <button
                key={lh.value}
                type="button"
                aria-pressed={prefs.lineHeight === lh.value}
                className={segmentClass(prefs.lineHeight === lh.value)}
                onClick={() => onChange({ ...prefs, lineHeight: lh.value })}
              >
                {lh.label}
              </button>
            ))}
          </div>
        </div>

        <div className="flex items-center justify-between gap-2">
          <span className="text-xs text-vault-text-muted">{t('novels.readingWidth')}</span>
          <div
            className="flex items-center gap-1"
            role="group"
            aria-label={t('novels.readingWidth')}
          >
            {WIDTHS.map((w) => (
              <button
                key={w.key}
                type="button"
                aria-pressed={prefs.width === w.key}
                className={segmentClass(prefs.width === w.key)}
                onClick={() => onChange({ ...prefs, width: w.key })}
              >
                {t(w.labelKey)}
              </button>
            ))}
          </div>
        </div>

        <div className="flex items-center gap-1" role="group" aria-label={t('novels.theme')}>
          {THEMES.map((th) => (
            <button
              key={th.key}
              type="button"
              aria-pressed={prefs.theme === th.key}
              className={segmentClass(prefs.theme === th.key)}
              onClick={() => onChange({ ...prefs, theme: th.key })}
            >
              {t(th.labelKey)}
            </button>
          ))}
        </div>
      </Popover>
    </>
  )
}
