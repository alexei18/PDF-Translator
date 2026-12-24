import { StrictMode, useEffect, useMemo, useState } from 'react'
import { createRoot } from 'react-dom/client'
import '@fontsource-variable/sofia-sans/wght.css'
import '@fontsource-variable/sofia-sans-condensed/wght.css'
import '@fontsource-variable/sofia-sans-extra-condensed/wght.css'
import './style.css'
import App from './App'
import { api, type Config } from './api'
import { I18nProvider } from './i18n'

const FALLBACK: Config = {
  languages: ['ro', 'en', 'ru', 'uk', 'de', 'fr', 'es', 'it'], max_mb: 100, max_pages: 500, keep_hours: 24, configured: true,
}

function Root() {
  const [config, setConfig] = useState<Config>(FALLBACK)
  useEffect(() => { api.config().then(setConfig).catch(() => {}) }, [])
  const vars = useMemo(() => ({ mb: config.max_mb, pages: config.max_pages, h: config.keep_hours }), [config])
  return (
    <I18nProvider vars={vars}>
      <App config={config} />
    </I18nProvider>
  )
}

createRoot(document.getElementById('root')!).render(<StrictMode><Root /></StrictMode>)
