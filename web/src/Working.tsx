import { memo } from 'react'
import { api, type Block, type JobMeta } from './api'
import { overall, type Live } from './Job'
import { useI18n, type Key } from './i18n'

const STAGE: Record<string, Key> = { read: 'stRead', translate: 'stTranslate', polish: 'stPolish', build: 'stBuild' }

const Page = memo(function Page({ id, page, ratio, blocks, done, wide }: {
  id: string; page: number; ratio: number; blocks: Block[]; done: string; wide: number
}) {
  const ready = new Set(done.split(',').map(Number))
  return (
    <div className="wpage" style={{ aspectRatio: ratio }}>
      <img src={api.jobPage(id, page, wide, 'original')} alt="" loading="lazy" />
      {blocks.map(([n, , x, y, w, h]) => (
        <i key={n} className={ready.has(n) ? 'on' : ''} style={{
          left: `${x * 100}%`, top: `${y * 100}%`, width: `${w * 100}%`, height: `${h * 100}%`, transitionDelay: `${y * 420}ms`,
        }} />
      ))}
      <b>{page + 1}</b>
    </div>
  )
})

export default function Working({ id, meta, live }: { id: string; meta: JobMeta; live: Live }) {
  const { t, lang } = useI18n()
  const f = overall(live)
  const pct = Math.round(f * 100)
  const n = meta.pages.length
  return (
    <main className="working">
      <div className="wbar">
        <div>
          <h1>{live.status === 'queued' ? t('stQueued') : t(STAGE[live.stage] ?? 'stRead')}</h1>
          <p>{meta.name}, {lang(meta.lang)}</p>
        </div>
        <output aria-live="off">{pct}%</output>
        <button className="ghost light" onClick={() => void api.cancel(id)}>{t('stop')}</button>
        <div className="ruler" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label={t('stTranslate')}>
          <i style={{ transform: `scaleX(${f})` }} />
        </div>
      </div>
      <p className="note">{t('keepOpen')}</p>
      <div className={'wpages' + (n === 1 ? ' one' : n < 4 ? ' few' : '')}>
        {meta.pages.map((p) => {
          const b = live.byPage.get(p) ?? []
          return <Page key={p} id={id} page={p} ratio={meta.sizes[p][0] / meta.sizes[p][1]} blocks={b} wide={n === 1 ? 1200 : n < 4 ? 900 : 500}
            done={b.filter((x) => live.readySet.has(x[0])).map((x) => x[0]).join()} />
        })}
      </div>
    </main>
  )
}
