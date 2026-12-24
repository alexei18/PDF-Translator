import { ApiError, type Api, type Event, type FileInfo, type JobMeta, type Segment, type Snapshot } from './api'

/** Stand-in for the server: real results saved under /demo, replayed with the same events. */
type Doc = { file: FileInfo; snapshot: Snapshot & { job: JobMeta }; segments: Segment[] }

const KEYS: Record<string, string> = {
  fd74382856f54604a29678a9c0224039: 'form',
  '1afac2839505420d96c7ae1a304e819e': 'table',
  '5df81f347ba04364857e9e85e0e129c0': 'report',
}
const cache = new Map<string, Promise<Doc>>()
const running = new Set<string>()       // jobs whose replay has not reached the end
const stops = new Map<string, () => void>()

function load(key: string | undefined): Promise<Doc> {
  if (!key) return Promise.reject(new ApiError('gone'))
  let d = cache.get(key)
  if (!d) {
    d = fetch(`/demo/${key}/data.json`).then((r) => r.json() as Promise<Doc>).catch(() => {
      cache.delete(key)
      throw new ApiError('offline')
    })
    cache.set(key, d)
  }
  return d
}
const doc = (id: string) => load(KEYS[id])
const start = (s: Snapshot): Snapshot => ({
  ...s, status: 'running', stage: 'read', done: 0, total: 0, blocks: [], ready: [], report: null, version: 0,
})

export async function sample(key: string): Promise<FileInfo> {
  const d = await load(key)
  return { ...d.file, lang: d.snapshot.job.lang }
}

export const demo: Api = {
  config: () => Promise.reject(new ApiError('offline')),      // the built-in defaults are used
  job: async (id) => {
    const s = (await doc(id)).snapshot
    return running.has(id) ? { ...start(s), job: s.job } : s
  },
  segments: async (id) => (await doc(id)).segments,
  create: async (b) => {
    const q = b as { file: string; lang: string; tier: string; pages: string }
    const d = await doc(q.file)
    if (q.lang !== d.snapshot.job.lang || q.tier !== 'standard' || q.pages.trim()) throw new ApiError('demo_only')
    running.add(q.file)
    return { id: q.file }
  },
  edits: () => Promise.reject(new ApiError('demo_edit')),
  cancel: async (id) => stops.get(id)?.(),
  remove: async () => {},
  filePage: (id, i) => `/demo/${KEYS[id]}/a${i}.webp`,
  jobPage: (id, i, _w, side) => `/demo/${KEYS[id]}/${side === 'original' ? 'a' : 'b'}${i}.webp`,
  pdf: (id, kind) => `/demo/${KEYS[id]}/${kind}.pdf`,
  upload: () => sample('form'),

  events(id, on) {
    const timers: ReturnType<typeof setTimeout>[] = []
    const clear = () => timers.forEach(clearTimeout)
    const at = (ms: number, f: () => void) => timers.push(setTimeout(f, ms))
    void doc(id).then(({ snapshot: s }) => {
      const say = (ms: number, e: Event) => at(ms, () => on(e))
      const n = s.job.pages.length, parts = 14
      on(start(s))
      for (let i = 1; i <= n; i++) say((1100 * i) / n, { type: 'progress', stage: 'read', done: i, total: n })
      say(1200, { type: 'blocks', items: s.blocks, scanned: s.scanned })
      say(1200, { type: 'stage', stage: 'translate' })
      for (let i = 1; i <= parts; i++) {
        const ms = 1500 + 330 * i, a = Math.floor(((i - 1) * s.blocks.length) / parts), b = Math.floor((i * s.blocks.length) / parts)
        say(ms, { type: 'segments', ids: s.blocks.slice(a, b).map((x) => x[0]) })
        say(ms, { type: 'progress', stage: 'translate', done: i, total: parts })
      }
      say(6400, { type: 'stage', stage: 'polish' })
      for (let i = 1; i <= n; i++) say(6900 + (900 * i) / n, { type: 'progress', stage: 'build', done: i, total: n })
      at(8000, () => { running.delete(id); on(s) })
      stops.set(id, () => { clear(); running.delete(id); on({ ...start(s), status: 'cancelled' }) })
    }).catch(() => {})
    return clear
  },
}
