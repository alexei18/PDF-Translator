import { useCallback, useRef, type KeyboardEvent, type PointerEvent, type ReactNode } from 'react'
import { useI18n } from './i18n'

type Props = {
  before: string; after: string; ratio: number; pos: number; onPos: (p: number) => void
  /** drag anywhere on the sheet, not only on the knife */
  anywhere?: boolean; label: string; children?: ReactNode; lazy?: boolean
}

/** Two states of the same page; a cutter blade marks where one becomes the other. */
export default function Compare({ before, after, ratio, pos, onPos, anywhere, label, children, lazy }: Props) {
  const { t } = useI18n()
  const box = useRef<HTMLDivElement>(null)
  const set = useCallback((x: number) => {
    const r = box.current!.getBoundingClientRect()
    onPos(Math.min(100, Math.max(0, ((x - r.left) / r.width) * 100)))
  }, [onPos])
  const down = (e: PointerEvent<HTMLElement>) => {
    if (e.button) return
    e.currentTarget.setPointerCapture(e.pointerId)
    set(e.clientX)
  }
  const move = (e: PointerEvent<HTMLElement>) => { if (e.currentTarget.hasPointerCapture(e.pointerId)) set(e.clientX) }
  const key = (e: KeyboardEvent) => {
    const d = { ArrowLeft: -2, ArrowRight: 2, PageDown: -20, PageUp: 20, Home: -100, End: 100 }[e.key]
    if (d) { e.preventDefault(); onPos(Math.min(100, Math.max(0, pos + d))) }
  }
  const drag = { onPointerDown: down, onPointerMove: move }
  return (
    <div ref={box} className={'compare' + (anywhere ? ' anywhere' : '')} style={{ aspectRatio: ratio }} {...(anywhere ? drag : {})}>
      <img src={before} alt={t('original')} draggable={false} loading={lazy ? 'lazy' : 'eager'} />
      <img src={after} alt={t('translated')} draggable={false} loading={lazy ? 'lazy' : 'eager'} style={{ clipPath: `inset(0 0 0 ${pos}%)` }} />
      {children}
      <div className="blade" style={{ left: `${pos}%` }} role="slider" tabIndex={0} aria-label={label} aria-valuemin={0} aria-valuemax={100}
        aria-valuenow={Math.round(pos)} onKeyDown={key} {...(anywhere ? {} : drag)}>
        <i aria-hidden="true" />
      </div>
    </div>
  )
}
