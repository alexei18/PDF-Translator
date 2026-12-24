import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, DEMO, api, type Config, type FileInfo } from './api'
import Home from './Home'
import Job from './Job'
import { sample } from './demo'
import Setup from './Setup'
import { useI18n, type Ui } from './i18n'

type View = { at: 'home' } | { at: 'setup'; file: FileInfo } | { at: 'job'; id: string }
const parse = (): View => {
  const m = location.pathname.match(/^\/j\/([0-9a-f]{32})$/)
  return m ? { at: 'job', id: m[1] } : { at: 'home' }
}

export default function App({ config }: { config: Config }) {
  const { t, ui, setUi, err } = useI18n()
  const [view, setView] = useState<View>(parse)
  const [over, setOver] = useState(false)
  const [sending, setSending] = useState<number | null>(null)
  const [error, setError] = useState('')
  const [locked, setLocked] = useState<{ file: File; wrong: boolean } | null>(null)
  const depth = useRef(0)

  useEffect(() => {
    const pop = () => setView(parse())
    addEventListener('popstate', pop)
    return () => removeEventListener('popstate', pop)
  }, [])
  const go = useCallback((v: View) => {
    const path = v.at === 'job' ? `/j/${v.id}` : '/'
    if (path !== location.pathname) history.pushState(null, '', path)
    setView(v)
    setError('')
    scrollTo(0, 0)
  }, [])

  const send = useCallback(async (file: File, password = '') => {
    setError('')
    if (file.size > config.max_mb * 1024 * 1024) return setError('too_large')
    setSending(0)
    try {
      const info = await api.upload(file, password, setSending)
      setLocked(null)
      go({ at: 'setup', file: info })
    } catch (e) {
      const code = e instanceof ApiError ? e.code : 'internal'
      if (code === 'password' || code === 'password_wrong') setLocked({ file, wrong: code === 'password_wrong' })
      else { setLocked(null); setError(code) }
    } finally {
      setSending(null)
    }
  }, [config.max_mb, go])

  // a PDF can be dropped anywhere, on any screen
  useEffect(() => {
    const files = (e: DragEvent) => e.dataTransfer?.types.includes('Files')
    const enter = (e: DragEvent) => { if (files(e)) { depth.current++; setOver(true) } }
    const leave = (e: DragEvent) => { if (files(e) && --depth.current <= 0) { depth.current = 0; setOver(false) } }
    const move = (e: DragEvent) => { if (files(e)) e.preventDefault() }
    const drop = (e: DragEvent) => {
      if (!files(e)) return
      e.preventDefault()
      depth.current = 0
      setOver(false)
      const f = e.dataTransfer?.files[0]
      if (f) void send(f)
    }
    addEventListener('dragenter', enter); addEventListener('dragleave', leave)
    addEventListener('dragover', move); addEventListener('drop', drop)
    return () => {
      removeEventListener('dragenter', enter); removeEventListener('dragleave', leave)
      removeEventListener('dragover', move); removeEventListener('drop', drop)
    }
  }, [send])

  return (
    <div className="mat">
      <header className="top">
        <a className="brand" href="/" onClick={(e) => { e.preventDefault(); go({ at: 'home' }) }}>
          <img src="/favicon.svg" alt="" width="30" height="30" />PDF Translator
        </a>
        <div className="uis" role="group" aria-label="Interface language">
          {(['en', 'ro', 'ru'] as Ui[]).map((u) => (
            <button key={u} aria-pressed={u === ui} onClick={() => setUi(u)}>{u.toUpperCase()}</button>
          ))}
        </div>
      </header>

      {DEMO && <p className="demo-strip">{t('demoStrip')}</p>}

      {error && (
        <p className="alert" role="alert">{err(error)}
          <button aria-label={t('cancel')} onClick={() => setError('')}>×</button>
        </p>
      )}

      {view.at === 'home' && <Home config={config} onFile={send} onSample={(k) => void sample(k).then((file) => go({ at: 'setup', file }))} sending={sending} onOpen={(id) => go({ at: 'job', id })} />}
      {view.at === 'setup' && (
        <Setup key={view.file.id} file={view.file} config={config} onBack={() => go({ at: 'home' })} onStarted={(id) => go({ at: 'job', id })} />
      )}
      {view.at === 'job' && <Job key={view.id} id={view.id} onHome={() => go({ at: 'home' })} />}

      {over && <div className="drop-veil"><span>{t('dropNow')}</span></div>}
      {locked && (
        <div className="modal" role="dialog" aria-modal="true" aria-labelledby="pw">
          <form className="sheet pw" onSubmit={(e) => {
            e.preventDefault()
            void send(locked.file, String(new FormData(e.currentTarget).get('pw') ?? ''))
          }}>
            <p id="pw" role={locked.wrong ? 'alert' : undefined}>{locked.wrong ? t('e_password_wrong') : t('password')}</p>
            <input name="pw" type="password" autoFocus required placeholder={t('passwordPh')} aria-label={t('passwordPh')} autoComplete="off" />
            <div className="row">
              <button type="button" className="ghost" onClick={() => setLocked(null)}>{t('cancel')}</button>
              <button className="knife" disabled={sending !== null}>{t('open')}</button>
            </div>
          </form>
        </div>
      )}
    </div>
  )
}
