import { useEffect, useRef, useState } from 'react'
import { DEMO, recent, type Config } from './api'
import Compare from './Compare'
import { useI18n, type Key } from './i18n'

const DEMOS = [
  { key: 'form', label: 'demoForm', lang: 'ro', ratio: 612 / 792 },
  { key: 'table', label: 'demoColumns', lang: 'ru', ratio: 612 / 792 },
  { key: 'report', label: 'demoReport', lang: 'de', ratio: 612 / 792 },
] as const
const FACTS: [Key, Key][] = [['factCutT', 'factCut'], ['factCheckT', 'factCheck'], ['factScanT', 'factScan'], ['factPriceT', 'factPrice']]

function Demo({ n, setN }: { n: number; setN: (n: number) => void }) {
  const { t, lang } = useI18n()
  const [pos, setPos] = useState(100)
  const touched = useRef(false)
  const d = DEMOS[n]

  // the opening cut: the knife crosses the page once
  useEffect(() => {
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) return setPos(48)
    let raf = 0
    const t0 = performance.now() + 500
    const step = (now: number) => {
      if (touched.current) return
      const k = Math.min(1, Math.max(0, (now - t0) / 1700))
      setPos(100 - 58 * (1 - (1 - k) ** 4))
      if (k < 1) raf = requestAnimationFrame(step)
    }
    raf = requestAnimationFrame(step)
    return () => cancelAnimationFrame(raf)
  }, [])

  return (
    <section className="demo" aria-label={t('demoHint')}>
      <div className="demo-sheet">
        <Compare before={`/samples/${d.key}-a.webp`} after={`/samples/${d.key}-b.webp`} ratio={d.ratio} pos={pos} anywhere
          onPos={(p) => { touched.current = true; setPos(p) }} label={t('demoHint')} />
      </div>
      <div className="demo-bar">
        {DEMOS.map((x, i) => (
          <button key={x.key} aria-pressed={i === n} onClick={() => setN(i)}>
            {t(x.label)}<small>{lang('en')} → {lang(x.lang)}</small>
          </button>
        ))}
      </div>
      <p className="demo-note">{t('demoNote')}</p>
    </section>
  )
}

export default function Home({ config, onFile, onSample, sending, onOpen }: {
  config: Config; onFile: (f: File) => void; onSample: (key: string) => void; sending: number | null; onOpen: (id: string) => void
}) {
  const { t, lang, ui } = useI18n()
  const [n, setN] = useState(0)
  const input = useRef<HTMLInputElement>(null)
  const [list, setList] = useState(recent.list)
  const fresh = list.filter((r) => Date.now() - r.at < config.keep_hours * 3600e3)
  return (
    <main className="home">
      <div className="hero">
        <div className="pitch">
          <h1><span>{t('title1')}</span> <span>{t('title2')}</span></h1>
          <p className="lead">{t('lead')}</p>
          {!config.configured && <p className="alert inline" role="status">{t('notConfigured')}</p>}
          <button className="pick" onClick={() => (DEMO ? onSample(DEMOS[n].key) : input.current?.click())} disabled={sending !== null}>
            {sending === null ? <b>{t(DEMO ? 'demoOpen' : 'choose')}</b> : <b>{sending < 1 ? `${t('uploading')} ${Math.round(sending * 100)}%` : t('opening')}</b>}
            <span>{DEMO ? `${t(DEMOS[n].label)}, ${lang('en')} → ${lang(DEMOS[n].lang)}` : t('dropHint')}</span>
            {sending !== null && <i style={{ transform: `scaleX(${sending})` }} />}
          </button>
          <p className="limits">{t(DEMO ? 'demoPick' : 'limits')}</p>
          <input ref={input} type="file" accept="application/pdf,.pdf" hidden onChange={(e) => {
            const f = e.target.files?.[0]
            e.target.value = ''
            if (f) onFile(f)
          }} />
          {fresh.length > 0 && (
            <section className="recent">
              <h2>{t('recent')}</h2>
              <ul>
                {fresh.slice(0, 5).map((r) => (
                  <li key={r.id}>
                    <a href={`/j/${r.id}`} onClick={(e) => { e.preventDefault(); onOpen(r.id) }}>
                      <b>{r.name}</b>
                      <span>{lang(r.lang)}, {new Intl.DateTimeFormat(ui, { hour: '2-digit', minute: '2-digit', day: 'numeric', month: 'short' }).format(r.at)}</span>
                    </a>
                    <button aria-label={t('remove')} title={t('remove')} onClick={() => { recent.drop(r.id); setList(recent.list()) }}>×</button>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
        <Demo n={n} setN={setN} />
      </div>
      <section className="facts">
        {FACTS.map(([a, b]) => <div key={a}><h2>{t(a)}</h2><p>{t(b)}</p></div>)}
      </section>
    </main>
  )
}
