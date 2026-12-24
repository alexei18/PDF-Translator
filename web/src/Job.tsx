import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, api, recent, type Block, type JobMeta, type Snapshot } from './api'
import Result from './Result'
import Working from './Working'
import { useI18n } from './i18n'

export type Live = Snapshot & { readySet: Set<number>; byPage: Map<number, Block[]> }

function group(blocks: Block[]) {
  const m = new Map<number, Block[]>()
  for (const b of blocks) (m.get(b[1]) ?? m.set(b[1], []).get(b[1])!).push(b)
  return m
}

export default function Job({ id, onHome }: { id: string; onHome: () => void }) {
  const { t, err } = useI18n()
  const [meta, setMeta] = useState<JobMeta | null>(null)
  const [live, setLive] = useState<Live | null>(null)
  const [gone, setGone] = useState('')
  const stop = useRef<() => void>(undefined)

  const listen = useCallback(() => {
    stop.current?.()
    stop.current = api.events(id, (e) => setLive((s) => {
      if (e.type === 'snapshot') return { ...e, readySet: new Set(e.ready), byPage: group(e.blocks) }
      if (!s) return s
      switch (e.type) {
        case 'stage': return { ...s, stage: e.stage, done: 0, total: 0 }
        case 'progress': return { ...s, stage: e.stage, done: e.done, total: e.total }
        case 'blocks': return { ...s, blocks: e.items, scanned: e.scanned, byPage: group(e.items), readySet: new Set() }
        case 'segments': return { ...s, readySet: new Set([...s.readySet, ...e.ids]) }
      }
    }))
  }, [id])

  useEffect(() => {
    let on = true
    api.job(id).then((s) => {
      if (!on) return
      setMeta(s.job)
      setLive({ ...s, readySet: new Set(s.ready), byPage: group(s.blocks) })
      if (s.status === 'running' || s.status === 'queued') listen()
    }).catch((e) => {
      if (!on) return
      const code = e instanceof ApiError ? e.code : 'internal'
      if (code === 'gone') recent.drop(id)
      setGone(code)
    })
    return () => { on = false; stop.current?.() }
  }, [id, listen])

  useEffect(() => {
    if (!meta) return
    const pct = live?.status === 'running' ? Math.round(overall(live) * 100) + '% · ' : ''
    document.title = `${pct}${meta.name} · PDF Translator`
    return () => { document.title = 'PDF Translator' }
  }, [meta, live])

  const failed = gone || (live && (live.status === 'error' || live.status === 'cancelled') && !live.version ? live.error || 'stopped' : '')
  if (failed) {
    return (
      <main className="failed">
        <div className="sheet">
          <h1>{failed === 'stopped' ? t('stopped') : t('failed')}</h1>
          {failed !== 'stopped' && <p>{err(failed)}</p>}
          <button className="knife" onClick={onHome}>{t('home')}</button>
        </div>
      </main>
    )
  }
  if (!meta || !live) return <main className="failed" aria-busy="true" />
  // a finished job stays on screen while corrections are being applied
  if (live.version > 0) return <Result id={id} meta={meta} live={live} onHome={onHome} onApplied={listen} />
  return <Working id={id} meta={meta} live={live} />
}

/** One number for the whole job; translation is most of the wait. */
export function overall(s: Live): number {
  const f = s.total ? s.done / s.total : 0
  switch (s.stage) {
    case 'read': return 0.12 * f
    case 'translate': return 0.12 + 0.7 * f
    case 'polish': return 0.85
    case 'build': return 0.88 + 0.12 * f
    default: return 0
  }
}
