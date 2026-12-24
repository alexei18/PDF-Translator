import { memo, useCallback, useEffect, useMemo, useState } from 'react'
import { ApiError, api, type Issue, type JobMeta, type Segment } from './api'
import Compare from './Compare'
import Editor from './Editor'
import type { Live } from './Job'
import { overall } from './Job'
import { useI18n, type Key } from './i18n'

type Mode = 'compare' | 'side' | 'only'
const strip = (s: string) => s.replace(/<\/?[sm]\d+>/g, '')
const KIND: Record<string, Key> = { numbers: 'isNumbers', untranslated: 'isUntranslated', tags: 'isTags', empty: 'isEmpty' }

const Spots = memo(function Spots({ segs, sel, flagged, edited, from, onPick }: {
  segs: Segment[]; sel: number | null; flagged: Set<number>; edited: Record<number, string>; from: number; onPick: (id: number) => void
}) {
  const { t } = useI18n()
  return (
    <div className="spots">
      {segs.map((s) => {
        const [x, y, w, h] = s.box!
        if ((x + w / 2) * 100 < from) return null      // still under the original side of the knife
        const c = (s.id === sel ? 'sel ' : '') + (s.id in edited ? 'edited ' : flagged.has(s.id) ? 'flag' : '')
        return <button key={s.id} className={c} tabIndex={-1} aria-label={`${t('editT')}: ${strip(s.out).slice(0, 60)}`} onClick={() => onPick(s.id)}
          style={{ left: `${x * 100}%`, top: `${y * 100}%`, width: `${w * 100}%`, height: `${h * 100}%` }} />
      })}
    </div>
  )
})

export default function Result({ id, meta, live, onHome, onApplied }: {
  id: string; meta: JobMeta; live: Live; onHome: () => void; onApplied: () => void
}) {
  const { t, lang, money, num, err } = useI18n()
  const [mode, setMode] = useState<Mode>(() => (innerWidth < 760 ? 'only' : 'compare'))
  const [pos, setPos] = useState(50)
  const [segs, setSegs] = useState<Segment[]>([])
  const [sel, setSel] = useState<number | null>(null)
  const [edits, setEdits] = useState<Record<number, string>>({})
  const [error, setError] = useState('')
  const [copied, setCopied] = useState(false)
  const v = live.version
  const busy = live.status === 'running' || live.status === 'queued'
  const rep = live.report

  useEffect(() => {
    api.segments(id).then((s) => { setSegs(s); setEdits({}); setSel(null) }).catch(() => {})
  }, [id, v])

  const byPage = useMemo(() => {
    const m = new Map<number, Segment[]>()
    for (const s of segs) if (s.box) (m.get(s.page) ?? m.set(s.page, []).get(s.page)!).push(s)
    return m
  }, [segs])
  const flagged = useMemo(() => new Set(rep?.issues.map((i) => i.id)), [rep])
  const seg = sel === null ? undefined : segs.find((s) => s.id === sel)
  const changed = Object.keys(edits).length

  // pictures are requested at the size they are shown
  const width = useMemo(() => {
    const css = Math.min(mode === 'side' ? 620 : 900, innerWidth) * Math.min(2, devicePixelRatio)
    return Math.min(2000, Math.max(800, Math.ceil(css / 400) * 400))
  }, [mode])

  const show = useCallback((i: Issue) => {
    setSel(i.id)
    if (mode === 'compare') setPos(0)
    document.getElementById(`p${i.page - 1}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [mode])

  const apply = async () => {
    setError('')
    setSel(null)
    try {
      await api.edits(id, edits)
      onApplied()
    } catch (e) { setError(e instanceof ApiError ? e.code : 'internal') }
  }
  useEffect(() => {
    if (!changed) return
    const warn = (e: BeforeUnloadEvent) => e.preventDefault()
    addEventListener('beforeunload', warn)
    return () => removeEventListener('beforeunload', warn)
  }, [changed])

  const time = (s: number) => (s < 60 ? t('sec', { n: num(s, s < 10 ? 1 : 0) }) : t('min', { m: Math.floor(s / 60), s: Math.round(s % 60) }))

  let from = ''
  try { from = rep?.source_language ? lang(rep.source_language.split('-')[0]) : '' } catch { /* not a language code */ }

  return (
    <main className="result">
      <div className="tools">
        <div className="modes" role="group" aria-label={t('compare')}>
          {(['compare', 'side', 'only'] as Mode[]).map((m) => <button key={m} aria-pressed={m === mode} onClick={() => setMode(m)}>{t(m)}</button>)}
        </div>
        <h1 title={meta.name}>{meta.name}</h1>
        <div className="gets">
          {meta.bilingual && <a className="ghost light" href={api.pdf(id, 'bilingual')} download>{t('downloadBi')}</a>}
          <a className="knife" href={api.pdf(id, 'translated')} download>{t('download')}</a>
        </div>
      </div>

      <div className="bench">
        <div className={'pages in-' + mode}>
          {meta.pages.map((p, i) => {
            const ratio = meta.sizes[p][0] / meta.sizes[p][1]
            const a = api.jobPage(id, p, width, 'original'), b = api.jobPage(id, p, width, 'translated', v)
            const spots = (from: number) => (
              <Spots segs={byPage.get(p) ?? []} sel={sel} flagged={flagged} edited={edits} from={from} onPick={setSel} />
            )
            return (
              <figure key={p} id={`p${p}`}>
                {mode === 'compare' && (
                  <Compare before={a} after={b} ratio={ratio} pos={pos} onPos={setPos} label={t('demoHint')} lazy={i > 1}>{spots(pos)}</Compare>
                )}
                {mode === 'side' && (
                  <div className="pair">
                    <div style={{ aspectRatio: ratio }}><img src={a} alt={t('original')} loading={i ? 'lazy' : 'eager'} /></div>
                    <div style={{ aspectRatio: ratio }}><img src={b} alt={t('translated')} loading={i ? 'lazy' : 'eager'} />{spots(0)}</div>
                  </div>
                )}
                {mode === 'only' && (
                  <div className="single" style={{ aspectRatio: ratio }}><img src={b} alt={t('translated')} loading={i ? 'lazy' : 'eager'} />{spots(0)}</div>
                )}
                {meta.pages.length > 1 && <figcaption>{t('page', { n: p + 1 })}</figcaption>}
              </figure>
            )
          })}
        </div>

        <aside className="rail">
          {seg ? (
            <Editor key={seg.id} seg={seg} value={edits[seg.id] ?? seg.out} onClose={() => setSel(null)}
              onSave={(x) => { setEdits((e) => ({ ...e, [seg.id]: x })); setSel(null) }} />
          ) : rep && (
            <section className="report">
              <dl>
                <div><dt>{t(from ? 'from' : 'into')}</dt><dd>{from && `${from} → `}{lang(meta.lang)}</dd></div>
                <div><dt>{t('cost')}</dt><dd>{rep.cost > 0 ? money(rep.cost) : t('fromCache')}</dd></div>
                <div><dt>{t('time')}</dt><dd>{time(rep.seconds)}</dd></div>
                {rep.untouched !== null && <div className="wide"><dt>{t('same')}</dt><dd>{num(rep.untouched, 2)}% <small>{t('sameD')}</small></dd></div>}
              </dl>
              <h2>{t('check')}</h2>
              {rep.issues.length ? (
                <ul className="issues">
                  {rep.issues.map((i, k) => (
                    <li key={k}><button onClick={() => show(i)}>
                      <b>{t(KIND[i.kind] ?? 'check')}</b><small>{t('page', { n: i.page })}</small>
                      <span>{i.target || i.source}</span>
                    </button></li>
                  ))}
                </ul>
              ) : <p>{t('checkNone')}</p>}
              <p className="hint">{t('editHint')}</p>
              {rep.glossary.length > 0 && (
                <details>
                  <summary>{t('glossary')}</summary>
                  <table><tbody>{rep.glossary.map((g, k) => <tr key={k}><td>{g.s}</td><td>{g.t}</td></tr>)}</tbody></table>
                </details>
              )}
              <div className="row">
                <button className="link" onClick={() => { void navigator.clipboard?.writeText(location.href).then(() => { setCopied(true); setTimeout(() => setCopied(false), 2000) }) }}>
                  {copied ? t('copied') : t('copyLink')}
                </button>
                <button className="link" onClick={onHome}>{t('newFile')}</button>
              </div>
            </section>
          )}
        </aside>
      </div>

      {(changed > 0 || busy || error || live.error) && (
        <div className="applybar" role="status">
          {busy ? <><span>{t('applying')}</span><progress max={1} value={overall(live)} /></> : (
            <>
              <span>{error || live.error ? err(error || live.error) : changed === 1 ? t('pending1') : t('pendingN', { n: changed })}</span>
              {changed > 0 && <button className="ghost light" onClick={() => setEdits({})}>{t('discard')}</button>}
              {changed > 0 && <button className="knife" onClick={() => void apply()}>{t('apply')}</button>}
            </>
          )}
        </div>
      )}
    </main>
  )
}
