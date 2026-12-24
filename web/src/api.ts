import { demo } from './demo'

export type FileInfo = {
  id: string; name: string; pages: number; bytes: number; chars: number; scanned: boolean; images?: boolean; lang?: string
  sizes: [number, number][]; estimate: { standard: number; precise: number }
}
export type Config = { languages: string[]; max_mb: number; max_pages: number; keep_hours: number; configured: boolean }
export type Block = [id: number, page: number, x: number, y: number, w: number, h: number]
export type Issue = { id: number; page: number; kind: string; source: string; target: string }
export type Report = {
  cost: number; seconds: number; pages: number; segments: number; source_language: string; document: string
  glossary: { s: string; t: string }[]; issues: Issue[]; scanned: number[]; untouched: number | null
  edited: number[]; repaired: number; reviewed: number; cached: number; unique: number
}
export type Snapshot = {
  type: 'snapshot'; id: string; status: 'queued' | 'running' | 'done' | 'error' | 'cancelled'
  stage: string; done: number; total: number; blocks: Block[]; scanned: number[]; ready: number[]
  report: Report | null; error: string; version: number
}
export type JobMeta = {
  name: string; lang: string; tier: string; pages: number[]; sizes: [number, number][]; count: number; bilingual: boolean
}
export type Segment = { id: number; page: number; src: string; out: string; kind: string; box: [number, number, number, number] | null }
export type Event =
  | Snapshot
  | { type: 'stage'; stage: string }
  | { type: 'progress'; stage: string; done: number; total: number }
  | { type: 'blocks'; items: Block[]; scanned: number[] }
  | { type: 'segments'; ids: number[] }

export class ApiError extends Error {
  code: string
  constructor(code: string) {
    super(code)
    this.code = code
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let r: Response
  try {
    r = await fetch('/api' + path, init)
  } catch {
    throw new ApiError('offline')
  }
  const d = await r.json().catch(() => null)
  if (!r.ok) throw new ApiError(typeof d?.detail === 'string' ? d.detail : 'internal')
  return d as T
}
const post = (body: unknown): RequestInit => ({
  method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
})

const server = {
  config: () => call<Config>('/config'),
  job: (id: string) => call<Snapshot & { job: JobMeta }>(`/jobs/${id}`),
  segments: (id: string) => call<Segment[]>(`/jobs/${id}/segments`),
  create: (b: object) => call<{ id: string }>('/jobs', post(b)),
  edits: (id: string, edits: Record<number, string>) => call(`/jobs/${id}/edits`, post({ edits })),
  cancel: (id: string) => call(`/jobs/${id}/cancel`, { method: 'POST' }),
  remove: (id: string) => call(`/jobs/${id}`, { method: 'DELETE' }),
  filePage: (id: string, i: number, w: number) => `/api/files/${id}/page/${i}?w=${w}`,
  jobPage: (id: string, i: number, w: number, side: 'original' | 'translated', v = 0) =>
    `/api/jobs/${id}/page/${i}?w=${w}&side=${side}&v=${v}`,
  pdf: (id: string, kind: 'translated' | 'bilingual') => `/api/jobs/${id}/pdf?kind=${kind}`,

  upload(file: File, password: string, onProgress: (f: number) => void): Promise<FileInfo> {
    return new Promise((ok, no) => {
      const x = new XMLHttpRequest()
      x.open('POST', '/api/files')
      x.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total)
      x.onerror = () => no(new ApiError('offline'))
      x.onload = () => {
        let d: { detail?: unknown } | null = null
        try { d = JSON.parse(x.responseText) } catch { /* not JSON */ }
        if (x.status === 200 && d) ok(d as FileInfo)
        else no(new ApiError(typeof d?.detail === 'string' ? d.detail : x.status === 413 ? 'too_large' : 'internal'))
      }
      const f = new FormData()
      f.append('file', file)
      f.append('password', password)
      x.send(f)
    })
  },

  events(id: string, on: (e: Event) => void): () => void {
    const es = new EventSource(`/api/jobs/${id}/events`)
    es.onmessage = (m) => {
      const e = JSON.parse(m.data) as Event
      if (e.type === 'snapshot' && ['done', 'error', 'cancelled'].includes(e.status)) es.close()
      on(e)
    }
    return () => es.close()
  },
}

export type Api = typeof server
/** Built with VITE_DEMO=1 the page runs without a server, on translations made beforehand. */
export const DEMO = import.meta.env.VITE_DEMO === '1'
export const api: Api = DEMO ? demo : server

export type Recent = { id: string; name: string; lang: string; pages: number; at: number }
const KEY = 'pdf_translator_recent'
export const recent = {
  list(): Recent[] {
    try { return JSON.parse(localStorage.getItem(KEY) ?? '[]') } catch { return [] }
  },
  add(r: Recent) {
    try { localStorage.setItem(KEY, JSON.stringify([r, ...recent.list().filter((x) => x.id !== r.id)].slice(0, 12))) } catch { /* private mode */ }
  },
  drop(id: string) {
    try { localStorage.setItem(KEY, JSON.stringify(recent.list().filter((x) => x.id !== id))) } catch { /* private mode */ }
  },
}
