import { useEffect, useRef } from 'react'
import type { Segment } from './api'
import { useI18n } from './i18n'

const TAG = /<(\/?)([sm]\d+)>/g

/** Tagged text → nodes. Styled words stay styled, formulas are solid pieces that can be moved but not retyped. */
function fill(root: HTMLElement, text: string) {
  root.replaceChildren()
  let at: HTMLElement = root, last = 0
  for (const m of text.matchAll(TAG)) {
    if (m.index > last) at.append(text.slice(last, m.index))
    last = m.index + m[0].length
    if (m[1]) { at = at.parentElement && at !== root ? at.parentElement : root; continue }
    const el = document.createElement('span')
    el.dataset.tag = m[2]
    if (m[2][0] === 'm') el.contentEditable = 'false'
    at.append(el)
    at = el
  }
  if (last < text.length) at.append(text.slice(last))
}

function read(n: Node): string {
  if (n.nodeType === 3) return n.textContent ?? ''
  const inner = [...n.childNodes].map(read).join('')
  const tag = n instanceof HTMLElement ? n.dataset.tag : undefined
  return tag ? `<${tag}>${inner}</${tag}>` : inner
}

function Rich({ text }: { text: string }) {
  const ref = useRef<HTMLParagraphElement>(null)
  useEffect(() => fill(ref.current!, text), [text])
  return <p ref={ref} className="rich" />
}

export default function Editor({ seg, value, onSave, onClose }: {
  seg: Segment; value: string; onSave: (t: string) => void; onClose: () => void
}) {
  const { t } = useI18n()
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    fill(ref.current!, value)
    ref.current!.focus({ preventScroll: true })
    getSelection()?.selectAllChildren(ref.current!)
    getSelection()?.collapseToEnd()
  }, [seg.id, value])
  const save = () => {
    const out = read(ref.current!).replace(/\u00a0/g, ' ').replace(/\s+/g, ' ').trim()
    if (out && out !== value) onSave(out)
    else onClose()
  }
  return (
    <section className="editor" aria-label={t('editT')} onKeyDown={(e) => {
      if (e.key === 'Escape') onClose()
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); save() }
    }}>
      <h2>{t('editT')}</h2>
      <h3>{t('original')}</h3>
      <Rich text={seg.src} />
      <h3 id="ed">{t('translated')}</h3>
      <div ref={ref} className="rich field" contentEditable suppressContentEditableWarning role="textbox" aria-multiline="true" aria-labelledby="ed"
        onPaste={(e) => { e.preventDefault(); document.execCommand('insertText', false, e.clipboardData.getData('text/plain')) }} />
      <div className="row">
        <button className="ghost" onClick={onClose}>{t('cancel')}</button>
        <button className="knife" onClick={save}>{t('keep')}</button>
      </div>
    </section>
  )
}
