// Settings → Log: tggr's own log (core/logbuffer.py), the last few thousand
// records kept in memory since it started. Level and request lines are pressed
// buttons; the search box filters as you type; Follow keeps the newest in view
// and fetches only what's new every 2 s. Secrets are masked by the server.
import { api, LogRecord } from './api'
import { esc } from './util'
import { errText } from './staged'

const LEVELS = ['DEBUG', 'INFO', 'WARNING', 'ERROR']
const LEVEL_TIP: Record<string, string> = {
  DEBUG: 'Show everything from Debug up', INFO: 'Show Info and worse', WARNING: 'Show warnings and errors', ERROR: 'Show errors only',
}

interface State {
  el: HTMLElement; level: string; q: string; access: boolean; follow: boolean
  rows: LogRecord[]; last: number; info: string
}
let S: State | null = null
let timer: ReturnType<typeof setInterval> | null = null
const MAX_ROWS = 5000

const fmt = (t: number) => new Date(t * 1000).toLocaleTimeString([], { hour12: false }) + '.' + String(Math.floor((t % 1) * 1000)).padStart(3, '0')

function line(r: LogRecord): string {
  return `<div class="log-row log-${r.level.toLowerCase()}"><span class="log-ts" title="${esc(new Date(r.ts * 1000).toLocaleString())}">${fmt(r.ts)}</span>`
    + `<span class="log-lvl">${esc(r.level)}</span><span class="log-name">${esc(r.name)}</span><span class="log-msg">${esc(r.msg)}</span></div>`
}

export async function renderLogs(el: HTMLElement) {
  S ??= { el, level: 'INFO', q: '', access: false, follow: true, rows: [], last: 0, info: '' }
  S.el = el
  el.innerHTML = `
    <div class="settings-section log-pane">
      <div class="log-bar">
        <span class="tog-row log-levels">${LEVELS.map(l => `<button type="button" class="tog" data-log-level="${l}" aria-pressed="${LEVELS.indexOf(l) >= LEVELS.indexOf(S!.level)}" title="${LEVEL_TIP[l]}">${l[0] + l.slice(1).toLowerCase()}</button>`).join('')}</span>
        <button type="button" class="tog" data-log-access aria-pressed="${S.access}" title="Every request to tggr's API (busy: the page polls)">Requests</button>
        <input id="log-q" type="text" placeholder="Filter…" value="${esc(S.q)}" />
        <button type="button" class="tog" data-log-follow aria-pressed="${S.follow}" title="Keep fetching and scroll to the newest">Follow</button>
        <a class="btn btn-ghost btn-sm" id="log-dl" title="Save what's shown as a text file">Download</a>
      </div>
      <div class="log-box" id="log-box"></div>
      <div class="settings-hint" id="log-info"></div>
    </div>`
  await reload()
  start()
}

export function stopLogs() { if (timer) { clearInterval(timer); timer = null } }

function start() {
  stopLogs()
  if (!S?.follow) return
  timer = setInterval(() => {
    if (!S || !S.el.isConnected || S.el.hidden) { stopLogs(); return }
    fetchNew().catch(() => { /* next tick */ })
  }, 2000)
}

function query() { return { level: S!.level, q: S!.q, access: S!.access } }

function dlLink() {
  const a = S!.el.querySelector<HTMLAnchorElement>('#log-dl')
  if (a) a.href = '/api/logs/download?' + new URLSearchParams({ level: S!.level, q: S!.q, access: String(S!.access) })
}

async function reload() {
  const s = S!, box = s.el.querySelector<HTMLElement>('#log-box')!
  try {
    const r = await api.logs.get({ ...query(), after: 0 })
    s.rows = r.records
    s.last = r.last
    s.info = `${r.kept.toLocaleString()} records kept (up to ${r.capacity.toLocaleString()}) since ${new Date(r.since * 1000).toLocaleString()}. Older ones, and anything from before the last restart, are in the container log.`
    box.innerHTML = s.rows.map(line).join('') || '<div class="ma-dim">Nothing matches.</div>'
    s.el.querySelector('#log-info')!.textContent = s.info
    if (s.follow) box.scrollTop = box.scrollHeight
  } catch (e) { box.innerHTML = `<div class="review-error">${esc(errText(e))}</div>` }
  dlLink()
}

async function fetchNew() {
  const s = S!, box = s.el.querySelector<HTMLElement>('#log-box')
  if (!box) return
  const r = await api.logs.get({ ...query(), after: s.last })
  s.last = r.last
  if (!r.records.length) return
  if (!s.rows.length) box.innerHTML = ''
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 40
  s.rows.push(...r.records)
  box.insertAdjacentHTML('beforeend', r.records.map(line).join(''))
  while (s.rows.length > MAX_ROWS) { s.rows.shift(); box.firstElementChild?.remove() }
  if (s.follow && atEnd) box.scrollTop = box.scrollHeight
}

export function wireLogs(el: HTMLElement) {
  let t: ReturnType<typeof setTimeout> | null = null
  el.addEventListener('input', (e) => {
    if ((e.target as HTMLElement).id !== 'log-q' || !S) return
    S.q = (e.target as HTMLInputElement).value
    if (t) clearTimeout(t)
    t = setTimeout(() => { reload() }, 250)
  })
  el.addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest<HTMLElement>('button')
    if (!b || !S) return
    if (b.dataset.logLevel) {
      S.level = b.dataset.logLevel
      el.querySelectorAll<HTMLElement>('[data-log-level]').forEach(x => x.setAttribute('aria-pressed', String(LEVELS.indexOf(x.dataset.logLevel!) >= LEVELS.indexOf(S!.level))))
      reload()
    } else if (b.dataset.logAccess !== undefined) {
      S.access = !S.access
      b.setAttribute('aria-pressed', String(S.access))
      reload()
    } else if (b.dataset.logFollow !== undefined) {
      S.follow = !S.follow
      b.setAttribute('aria-pressed', String(S.follow))
      if (S.follow) { fetchNew(); start() } else stopLogs()
    }
  })
}
