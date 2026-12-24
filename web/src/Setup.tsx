import { useMemo, useState } from 'react'
import { ApiError, api, recent, type Config, type FileInfo } from './api'
import { useI18n } from './i18n'

const POPULAR = ['ro', 'en', 'ru', 'uk', 'de', 'fr', 'it', 'es']
const LAST = 'pdf_translator_target'

/** Same rules as the server; null when the text is not a valid selection. */
function countPages(text: string, n: number): number | null {
  if (!text.trim()) return n
  const got = new Set<number>()
  for (const p of text.trim().replace(/\s*[-–—]\s*/g, '-').split(/[,;\s]+/)) {
    const m = p.match(/^(\d+)(?:-(\d*))?$/)
    if (!m) return null
    const a = +m[1], b = m[2] === undefined ? a : +(m[2] || n)
    if (a < 1 || a > n || b < a) return null
    for (let i = a; i <= Math.min(b, n); i++) got.add(i)
  }
  return got.size
}

function terms(text: string) {
  return text.split('\n').map((l) => l.split(/\s*(?:=|→|\t)\s*/)).filter((p) => p.length >= 2 && p[0].trim() && p[1].trim())
    .map((p) => ({ s: p[0].trim(), t: p[1].trim() })).slice(0, 200)
}

export default function Setup({ file, config, onBack, onStarted }: {
  file: FileInfo; config: Config; onBack: () => void; onStarted: (id: string) => void
}) {
  const { t, lang, money, ui, num, err } = useI18n()
  const [target, setTarget] = useState(() => {
    if (file.lang) return file.lang
    let s: string | null = null
    try { s = localStorage.getItem(LAST) } catch { /* private mode */ }
    return s && config.languages.includes(s) ? s : ui
  })
  const [tier, setTier] = useState<'standard' | 'precise'>('standard')
  const [pages, setPages] = useState('')
  const [notes, setNotes] = useState('')
  const [gloss, setGloss] = useState('')
  const [source, setSource] = useState('')
  const [figures, setFigures] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const quick = useMemo(() => POPULAR.filter((l) => config.languages.includes(l)), [config])
  const all = useMemo(() => [...config.languages].sort((a, b) => lang(a).localeCompare(lang(b), ui)), [config, lang, ui])
  const count = countPages(pages, file.pages)
  const share = (count ?? file.pages) / file.pages
  const [w, h] = file.sizes[0]
  const wide = w > h

  const start = async () => {
    if (count === null) return setError('bad_pages')
    setBusy(true)
    setError('')
    try {
      const { id } = await api.create({ file: file.id, lang: target, tier, pages, instructions: notes, glossary: terms(gloss), source, figures })
      try { localStorage.setItem(LAST, target) } catch { /* private mode */ }
      recent.add({ id, name: file.name, lang: target, pages: count, at: Date.now() })
      onStarted(id)
    } catch (e) {
      setError(e instanceof ApiError ? e.code : 'internal')
      setBusy(false)
    }
  }

  return (
    <main className="setup">
      <div className={'stack' + (wide ? ' wide' : '')}>
        {[2, 1, 0].filter((i) => i < file.pages).map((i) => (
          <img key={i} className={`s${i}`} src={api.filePage(file.id, i, i ? 600 : 1200)} alt={i ? '' : file.name}
            style={{ aspectRatio: file.sizes[i][0] / file.sizes[i][1] }} />
        ))}
      </div>

      <form className="ticket" onSubmit={(e) => { e.preventDefault(); void start() }}>
        <header>
          <h1 title={file.name}>{file.name}</h1>
          <p>
            {file.pages === 1 ? t('pages1') : t('pagesN', { n: num(file.pages) })}, {num(file.bytes / 1048576, 1)} MB
            {file.scanned && <mark>{t('scannedTag')}</mark>}
          </p>
        </header>

        <fieldset>
          <legend>{t('into')}</legend>
          <div className="langs">
            {quick.map((l) => (
              <label key={l}><input type="radio" name="lang" value={l} checked={target === l} onChange={() => setTarget(l)} /><span>{lang(l)}</span></label>
            ))}
            <select aria-label={t('other')} value={quick.includes(target) ? '' : target} data-on={!quick.includes(target)}
              onChange={(e) => e.target.value && setTarget(e.target.value)}>
              <option value="">{t('other')}</option>
              {all.filter((l) => !quick.includes(l)).map((l) => <option key={l} value={l}>{lang(l)}</option>)}
            </select>
          </div>
        </fieldset>

        <fieldset>
          <legend>{t('quality')}</legend>
          <div className="tiers">
            {(['standard', 'precise'] as const).map((k) => (
              <label key={k}>
                <input type="radio" name="tier" checked={tier === k} onChange={() => setTier(k)} />
                <span><b>{t(k)}</b><em>{t('about', { x: money(file.estimate[k] * share) })}</em><small>{t(k === 'standard' ? 'standardD' : 'preciseD')}</small></span>
              </label>
            ))}
          </div>
        </fieldset>

        {file.images && (
          <label className="opt"><input type="checkbox" checked={figures} onChange={(e) => setFigures(e.target.checked)} /><span>{t('figures')}<small>{t('figuresD')}</small></span></label>
        )}

        <details>
          <summary>{t('more')}</summary>
          <label>{t('range')}
            <input value={pages} onChange={(e) => setPages(e.target.value)} placeholder={t('rangeAll')} aria-invalid={count === null} />
          </label>
          <label>{t('source')}
            <select value={source} onChange={(e) => setSource(e.target.value)}>
              <option value="">{t('auto')}</option>
              {all.map((l) => <option key={l} value={l}>{lang(l)}</option>)}
            </select>
          </label>
          <label>{t('notes')}<textarea rows={2} maxLength={2000} value={notes} onChange={(e) => setNotes(e.target.value)} placeholder={t('notesPh')} /></label>
          <label>{t('terms')}<textarea rows={3} value={gloss} onChange={(e) => setGloss(e.target.value)} placeholder={t('termsPh')} /></label>
        </details>

        {error && <p className="alert inline" role="alert">{err(error)}</p>}
        <button className="knife big" disabled={busy || !config.configured}>{busy ? t('starting') : t('go', { lang: lang(target) })}</button>
        {!config.configured && <p className="alert inline">{t('notConfigured')}</p>}
        <button type="button" className="link" onClick={onBack}>{t('back')}</button>
      </form>
    </main>
  )
}
