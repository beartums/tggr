// Settings → Workflows: saved workflows (core/workflows.py), run on a schedule
// or by hand (Run now / Dry run), the running one's progress with Cancel,
// recent runs with each album's outcome, and where reports go (Apprise URLs).
// A workflow is Scan a folder + steps, each an action picked from the server's
// catalog (its fields drawn by kind below); folder fields have a Browse picker.
// One workflow is edited at a time; Save writes it.
import { api, LibraryInfo, TreeEntry, WfAction, WfAlbum, WfField, WfRun, WfSchedule, WfStep, Workflow } from './api'
import { toast } from './toast'
import { esc } from './util'
import { errText, shortPath } from './staged'

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
const OUTCOME: Record<string, { label: string; cls: string; tip: string }> = {
  filed:    { label: 'filed', cls: 'mb-good', tip: 'Its changes written and the album moved' },
  tagged:   { label: 'tagged', cls: 'mb-good', tip: 'Its changes written where it is' },
  unchanged:{ label: 'unchanged', cls: 'mb-none', tip: 'Went through every step with nothing to change' },
  review:   { label: 'to review', cls: 'mb-ok', tip: 'Tags staged: check them in Review, then write them' },
  skipped:  { label: 'skipped', cls: 'mb-none', tip: "Didn't qualify for an Only albums that… step: left as it was" },
  held:     { label: 'not moved', cls: 'mb-ok', tip: 'Changes written; the move was held (see why)' },
  no_match: { label: 'no match', cls: 'mb-none', tip: 'Nothing on MusicBrainz fit well enough: left as it was' },
  error:    { label: 'failed', cls: 'mb-bad', tip: 'Something went wrong (see why)' },
  waiting:  { label: 'still copying', cls: 'mb-none', tip: 'Changed too recently: the next run looks again' },
  seen:     { label: 'seen before', cls: 'mb-none', tip: 'Handled by an earlier run and unchanged since: skipped' },
}
const ORDER = ['filed', 'tagged', 'unchanged', 'review', 'held', 'skipped', 'no_match', 'error', 'waiting', 'seen']
const STATUS_CLS: Record<string, string> = { done: 'mb-good', running: 'mb-ok', cancelled: 'mb-none', interrupted: 'mb-bad', error: 'mb-bad' }

const fmtTime = (t: number | null) => t ? new Date(t * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '—'
const pct = (x: unknown) => Math.round(Number(x) * 100)

function scheduleText(s: WfSchedule | null): string {
  if (!s) return 'By hand only'
  const days = s.days.length === 7 ? 'Every day' : s.days.length === 5 && s.days.every(d => d < 5) ? 'Weekdays'
    : s.days.map(d => DAYS[d]).join(', ')
  return `${days} at ${s.time}`
}

export function chips(counts: Record<string, number>, dry = false): string {
  const parts = ORDER.filter(k => counts[k]).map(k => {
    const o = OUTCOME[k]
    return `<span class="mb-score ${o.cls}" title="${esc((dry ? 'Would be: ' : '') + o.tip)}">${counts[k]} ${o.label}</span>`
  })
  return parts.join(' ') || '<span class="ma-dim">nothing new</span>'
}

interface State {
  el: HTMLElement
  list: Workflow[]
  defaults: WfStep[]
  running: string | null
  runs: WfRun[]
  editing: { id: number | null; name: string; enabled: boolean; schedule: WfSchedule | null; steps: WfStep[] } | null
  actions: WfAction[]
  picker: { i: number; key: string; path: string; dirs: TreeEntry[]; error: string } | null
  roots: string[]                   // music folders: the picker's top
  open: Set<string>                 // runs expanded
  details: Map<string, WfRun>
  libraries: LibraryInfo[]
  clock: string
  notifySet: boolean
  publicUrl: string
}
let S: State | null = null
let timer: ReturnType<typeof setInterval> | null = null

/** Draw the pane (and keep it fresh while a run goes). */
export async function renderWorkflows(el: HTMLElement) {
  S ??= { el, list: [], defaults: [], running: null, runs: [], editing: null, open: new Set(), details: new Map(),
          libraries: [], clock: '', notifySet: false, publicUrl: '', actions: [], picker: null, roots: [] }
  S.el = el
  try {
    const [l, runs, libs, cfg] = await Promise.all([api.workflows.list(), api.workflows.runs(), api.settings.libraries(),
                                                    api.settings.get()])
    Object.assign(S, { list: l.workflows, defaults: l.defaults, actions: l.actions, running: l.running, runs, libraries: libs,
                       clock: `${l.server_time} ${l.server_tz}`, notifySet: !!cfg.secrets_set?.notify_urls,
                       publicUrl: cfg.public_url ?? '' })
  } catch (e) { el.innerHTML = `<div class="review-error">${esc(errText(e))}</div>`; return }
  draw()
  poll()
}

export function stopWorkflows() { if (timer) { clearInterval(timer); timer = null } }

function poll() {
  stopWorkflows()
  if (!S?.running) return
  timer = setInterval(async () => {
    if (!S || !S.el.isConnected || S.el.hidden) { stopWorkflows(); return }
    try {
      const run = await api.workflows.getRun(S.running!)
      if (run.status !== 'running') { stopWorkflows(); await renderWorkflows(S.el); return }
      const card = S.el.querySelector('#wf-live')
      if (card) card.outerHTML = liveCard(run)
    } catch { /* next tick */ }
  }, 1500)
}

function liveCard(r: WfRun): string {
  const p = r.total ? Math.min(100, (r.done / r.total) * 100) : 0
  return `<div class="bg-card" id="wf-live">
    <div class="bg-card-head"><strong>${esc(r.name)}${r.dry_run ? ' — dry run' : ''}</strong>
      <button class="btn btn-ghost btn-sm" data-wf-cancel="${esc(r.id)}" title="Stops before the next album; nothing is written">Cancel</button></div>
    <div class="bg-progress ${r.total ? '' : 'bg-indeterminate'}"><div style="width:${r.total ? p : 100}%"></div></div>
    <div class="ma-dim">${esc(r.phase ?? 'starting')}${r.total ? ` — ${r.done} of ${r.total}` : ''}</div>
    <div class="ma-dim">${chips(r.counts ?? {}, r.dry_run)}</div>
  </div>`
}

function draw() {
  const s = S!
  if (s.editing) { s.el.innerHTML = editor(); return }
  const cards = s.list.map(w => {
    const last = w.last_run
    return `<div class="bg-card wf-card">
      <div class="bg-card-head">
        <span>${onOff(w)} <strong>${esc(w.name)}</strong></span>
        <span class="wf-actions">
          ${runButtons(w, s.running)}
          <button class="btn btn-ghost btn-sm" data-wf-edit="${w.id}">Edit</button>
        </span>
      </div>
      <div class="ma-dim">${esc(scheduleText(w.schedule))}${w.enabled && w.next_run ? ` · next ${esc(fmtTime(w.next_run))}` : ''}</div>
      <div class="ma-dim">${esc(summary(w.steps))}</div>
      ${last ? `<div class="wf-last">Last: ${esc(fmtTime(last.started_at))} <span class="mb-score ${STATUS_CLS[last.status] ?? ''}">${esc(last.status)}</span> ${chips(last.counts, !!last.dry_run)}
        <button class="btn btn-link btn-sm" data-wf-report="${esc(last.id)}" title="Every album: what happened and why">Report</button></div>` : ''}
    </div>`
  }).join('')
  const live = s.running ? s.runs.find(r => r.id === s.running) : null
  s.el.innerHTML = `
    ${live ? `<div class="settings-section"><div class="settings-section-title">Running</div>${liveCard(live)}</div>` : ''}
    <div class="settings-section">
      <div class="settings-section-title">Workflows</div>
      <p class="settings-hint">Scan a folder, then the steps you pick — match on MusicBrainz, lyrics, ReplayGain, set tags, move, cover art, clean up, report — for each album still going. Changes are written together at the end: one History entry per run. Schedules use the server's clock (now ${esc(s.clock)}).</p>
      ${cards || '<div class="settings-hint">None yet.</div>'}
      <button class="btn btn-ghost btn-sm" data-wf-new>New workflow</button>
    </div>
    <div class="settings-section">
      <div class="settings-section-title">Recent runs</div>
      ${runsTable()}
    </div>
    <div class="settings-section">
      <div class="settings-section-title">Notifications</div>
      <p class="settings-hint">Run reports go to a workflow's own targets (set in the workflow), else to these default ones. Targets are <span class="settings-link">Apprise</span> URLs, one per line — e.g. <code>discord://webhook_id/token</code>, <code>ntfys://ntfy.sh/topic</code>, <code>mailtos://smtp.gmail.com:587?user=you%40gmail.com&amp;pass=app-password&amp;to=you%40example.com&amp;mode=starttls</code>. An @ in a user name or password is written <code>%40</code>.</p>
      <label class="field-label">Default targets
        <textarea id="wf-urls" rows="3" spellcheck="false" autocomplete="off" placeholder="${s.notifySet ? 'Saved — type to replace' : 'One URL per line'}"></textarea></label>
      <label class="field-label">tggr's address, for the link in each report
        <input id="wf-public" type="text" spellcheck="false" placeholder="https://tggr.example.com" value="${esc(s.publicUrl)}" /></label>
      <div class="wf-buttons">
        <button class="btn btn-primary btn-sm" data-wf-notify-save>Save</button>
        ${s.notifySet ? '<button class="btn btn-ghost btn-sm" data-wf-notify-remove title="Remove every target">Remove targets</button>' : ''}
        <button class="btn btn-ghost btn-sm" data-wf-notify-test ${s.notifySet ? '' : 'disabled'} title="Send a test message to every saved target">Send test</button>
      </div>
    </div>`
}

function runsTable(): string {
  const s = S!
  if (!s.runs.length) return '<div class="settings-hint">None yet.</div>'
  const rows = s.runs.map(r => {
    const open = s.open.has(r.id)
    const d = s.details.get(r.id)
    const trig = r.dry_run ? 'dry run' : r.trigger === 'schedule' ? 'scheduled' : 'by hand'
    const secs = r.finished_at ? Math.round(r.finished_at - r.started_at) : null
    const took = secs === null ? '…' : secs < 60 ? `${secs} s` : `${Math.round(secs / 60)} min`
    return `<tr class="wf-run" data-wf-open="${esc(r.id)}" title="Click for each album">
        <td>${esc(fmtTime(r.started_at))}</td><td>${esc(r.name)} <span class="ma-dim">${trig}</span></td>
        <td><span class="mb-score ${STATUS_CLS[r.status] ?? ''}">${esc(r.status)}</span></td>
        <td>${chips(r.counts, r.dry_run)}</td><td>${took}</td>
        <td><button class="btn btn-link btn-sm" data-wf-report="${esc(r.id)}" title="The full report: every album, Review for each">Report</button></td></tr>
      ${open ? `<tr class="wf-detail"><td colspan="6">${d ? detail(d) : '<span class="ma-dim">Loading…</span>'}</td></tr>` : ''}`
  }).join('')
  return `<table class="pr-table bg-jobs wf-runs"><thead><tr><th>Started</th><th>Workflow</th><th>Status</th><th>Albums</th><th>Took</th><th></th></tr></thead><tbody>${rows}</tbody></table>`
}

function albumLine(a: WfAlbum, dry: boolean): string {
  const o = OUTCOME[a.outcome] ?? { label: a.outcome, cls: '', tip: '' }
  const rel = a.release ? `<div class="ma-dim">MusicBrainz: ${esc(a.release.album)} · ${esc(a.release.artist)}${a.release.date ? ` · ${esc(a.release.date)}` : ''}${a.release.country ? ` · ${esc(a.release.country)}` : ''} · ${a.release.tracks} tracks${a.release.by_disc_id ? ' · by disc ID' : ''}${a.quality !== undefined ? ` · <span title="How well your tracks fit it: titles, numbers and lengths">fit ${pct(a.quality)}%</span>` : ''}</div>` : ''
  const why = [a.error, ...(a.reasons ?? [])].filter(Boolean).map(x => `<div class="pr-msg">${esc(String(x))}</div>`).join('')
  const extra = [a.changes ? `<span title="Tag changes ${dry ? 'it would stage' : 'staged or written'}, lyrics included">${a.changes} change${a.changes !== 1 ? 's' : ''}</span>` : '',
                 a.dest ? `→ ${esc(shortPath(a.dest) || a.dest)}` : '', a.lyrics ? `${a.lyrics} lyrics` : '',
                 a.replaygain ? 'ReplayGain' : '', a.cover ? `cover: ${esc(a.cover)}` : ''].filter(Boolean).join(' · ')
  return `<div class="wf-album"><span class="mb-score ${o.cls}" title="${esc((dry ? 'Would be: ' : '') + o.tip)}">${o.label}</span>
    <strong>${esc(a.artist ?? '?')} — ${esc(a.album)}</strong> <span class="ma-dim">${a.tracks} tracks · ${esc(shortPath(a.directory) || a.directory)}</span>
    ${rel}${extra ? `<div class="ma-dim">${extra}</div>` : ''}${why}</div>`
}

function detail(r: WfRun): string {
  const albums = r.albums.map(a => albumLine(a, r.dry_run)).join('')
  const notes = [...(r.notes ?? []), ...(r.error ? [`Error: ${r.error}`] : [])].map(n => `<div class="pr-msg">${esc(n)}</div>`).join('')
  const hist = r.change_id ? '<div class="settings-hint">Undo the whole run from History.</div>' : ''
  return (albums || '<div class="ma-dim">No albums.</div>') + notes + hist
    + `<button class="btn btn-link btn-sm" data-wf-report="${esc(r.id)}">Full report, with Review for each album</button>`
}

// ─── Shared with Home: on/off, Run now / Dry run, the report ────────────────

/** Scheduled runs on/off: a pressed button, saved at once (it's one setting). */
export function onOff(w: Workflow): string {
  if (!w.schedule) return `<button type="button" class="tog wf-onoff" aria-pressed="false" disabled title="No schedule: runs only by hand">By hand</button>`
  return `<button type="button" class="tog wf-onoff" data-wf-enable="${w.id}" aria-pressed="${w.enabled}"
    title="${w.enabled ? 'On: runs on its schedule' : 'Off: runs only by hand'}">Scheduled</button>`
}

export function runButtons(w: Workflow, running: string | null): string {
  const busy = running ? 'disabled' : ''
  return `<button class="btn btn-primary btn-sm" data-wf-run="${w.id}" ${busy} title="${running ? 'A workflow is running' : 'Run it now'}">Run now</button>
    <button class="btn btn-ghost btn-sm" data-wf-dry="${w.id}" ${busy} title="Look everything up and report what would happen; change nothing">Dry run</button>`
}

/** A Run now / Dry run / on-off / Report button, wherever it is: true when handled. */
export async function workflowAction(b: HTMLElement): Promise<boolean> {
  const d = b.dataset
  if (d.wfReport) { await openRunReport(d.wfReport); return true }
  if (d.wfEnable) {
    const on = b.getAttribute('aria-pressed') !== 'true'
    b.setAttribute('aria-pressed', String(on))
    b.title = on ? 'On: runs on its schedule' : 'Off: runs only by hand'
    try {
      const w = await api.workflows.setEnabled(Number(d.wfEnable), on)
      if (S) S.list = S.list.map(x => x.id === w.id ? w : x)
      toast(`“${w.name}”: ${on ? 'runs on its schedule' : 'runs only by hand'}`, 'info')
    } catch (e) {
      b.setAttribute('aria-pressed', String(!on))
      throw e
    }
    return true
  }
  if (d.wfRun || d.wfDry) {
    const dry = !!d.wfDry
    const { run_id } = await api.workflows.run(Number(d.wfRun ?? d.wfDry), dry)
    toast(dry ? 'Dry run started — nothing will change' : 'Workflow started', 'info')
    if (S) S.running = run_id
    hooks.started(run_id)
    return true
  }
  return false
}

/** What the report needs from the page (main.ts). */
export interface WorkflowHooks {
  review(ids: number[], label: string): void    // Review, only these tracks
  open(directory: string): void                  // the album folder in Files
  history(): void
  started(runId: string): void                   // a run started from a button
}
let hooks: WorkflowHooks = { review() {}, open() {}, history() {}, started() {} }
export function setWorkflowHooks(h: WorkflowHooks) { hooks = h }

/** The settings pane is showing (and not editing): redraw it with fresh data. */
export async function refreshWorkflowsPane() {
  if (S && S.el.isConnected && !S.el.hidden && S.el.offsetParent !== null && !S.editing) await renderWorkflows(S.el)
}

/** "Workflow Ingest: 4 filed, 7 to review, 3 no match". */
export function runSummary(r: { name: string; status: string; dry_run: boolean; counts: Record<string, number> }): string {
  const parts = ORDER.filter(k => r.counts[k] && k !== 'seen').map(k => `${r.counts[k]} ${OUTCOME[k].label}`)
  const status = r.status === 'done' ? '' : ` (${r.status})`
  return `Workflow ${r.name}${r.dry_run ? ' (dry run)' : ''}: ${parts.join(', ') || 'nothing new'}${status}`
}

/** A run's full report: every album with its outcome and why, Review for each album waiting. */
export async function openRunReport(runId: string) {
  document.querySelector('.wf-report-overlay')?.remove()
  const overlay = document.createElement('div')
  overlay.className = 'fix-confirm-overlay wf-report-overlay'
  overlay.innerHTML = `<div class="fix-confirm-modal review-modal wf-report" role="dialog" aria-label="Workflow report">
      <div class="fix-confirm-header"><span class="fix-confirm-title">Workflow report</span>
        <button class="btn btn-ghost btn-icon fix-confirm-close" aria-label="Close" title="Close">✕</button></div>
      <div class="fix-confirm-body"><div class="ma-dim">Loading…</div></div>
      <div class="fix-confirm-footer"></div></div>`
  document.body.appendChild(overlay)
  const body = overlay.querySelector<HTMLElement>('.fix-confirm-body')!
  const footer = overlay.querySelector<HTMLElement>('.fix-confirm-footer')!
  const title = overlay.querySelector<HTMLElement>('.fix-confirm-title')!
  const close = () => { overlay.remove(); document.removeEventListener('keydown', onKey) }
  const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !document.querySelector('.review-modal:not(.wf-report)')) close() }
  document.addEventListener('keydown', onKey)
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })
  overlay.querySelector('.fix-confirm-close')!.addEventListener('click', close)

  const draw = async () => {
    let r: WfRun, staged: Set<number>
    try {
      const [run, st] = await Promise.all([api.workflows.getRun(runId), api.staged.list()])
      r = run; staged = new Set(st.tracks.map(t => t.id))
    } catch (e) { body.innerHTML = `<div class="review-error">${esc(errText(e))}</div>`; return }
    const trig = r.dry_run ? 'dry run' : r.trigger === 'schedule' ? 'scheduled' : 'by hand'
    const secs = r.finished_at ? Math.round(r.finished_at - r.started_at) : null
    const took = secs === null ? 'running' : secs < 60 ? `took ${secs} s` : `took ${Math.round(secs / 60)} min`
    title.textContent = `${r.name} — ${fmtTime(r.started_at)}`
    const rank = (a: WfAlbum) => { const i = ORDER.indexOf(a.outcome); return i < 0 ? 99 : i }
    const albums = [...r.albums].sort((a, b) => rank(a) - rank(b))
    const rows = albums.map((a, i) => {
      const ids = a.ids ?? []
      const waiting = ids.filter(id => staged.has(id)).length
      const btns: string[] = []
      if (a.outcome === 'review' && !r.dry_run) {
        btns.push(waiting
          ? `<button class="btn btn-review btn-sm" data-rep-review="${i}" title="Review only this album's staged changes, then write or discard them">Review ${waiting} track${waiting !== 1 ? 's' : ''}</button>`
          : `<span class="mb-score mb-none" title="Its staged changes were written or discarded since">reviewed</span>`)
      }
      const dir = a.dest || a.directory
      btns.push(`<button class="btn btn-ghost btn-sm" data-rep-open="${i}" title="${esc(dir)}">Show</button>`)
      return `<div class="wf-rep-album">${albumLine(a, r.dry_run)}<div class="wf-rep-btns">${btns.join('')}</div></div>`
    }).join('')
    const notes = [...(r.notes ?? []), ...(r.error ? [`Error: ${r.error}`] : [])].map(n => `<div class="pr-msg">${esc(n)}</div>`).join('')
    body.innerHTML = `<div class="wf-rep-head">
        <span class="mb-score ${STATUS_CLS[r.status] ?? ''}">${esc(r.status)}</span>
        <span class="ma-dim">${esc(trig)} · ${esc(took)}${r.change_id ? ' · one History entry' : ''}</span></div>
      <div class="wf-rep-chips">${chips(r.counts, r.dry_run)}</div>
      ${notes ? `<div class="wf-rep-notes">${notes}</div>` : ''}
      ${rows || '<div class="ma-dim">No albums.</div>'}`
    footer.innerHTML = `${r.change_id ? '<button class="btn btn-ghost" data-rep-history title="Undo the whole run from History">History</button>' : ''}
      <button class="btn btn-ghost" data-rep-close>Close</button>`
    body.onclick = (e) => {
      const b = (e.target as HTMLElement).closest<HTMLElement>('[data-rep-review], [data-rep-open]')
      if (!b) return
      const a = albums[Number(b.dataset.repReview ?? b.dataset.repOpen)]
      if (b.dataset.repReview !== undefined) hooks.review(a.ids ?? [], `${a.artist ?? '?'} — ${a.album}`)
      else { close(); hooks.open(a.dest || a.directory) }
    }
    footer.onclick = (e) => {
      const b = (e.target as HTMLElement).closest<HTMLElement>('button')
      if (!b) return
      if (b.dataset.repHistory !== undefined) { close(); hooks.history() } else close()
    }
  }
  reportRedraw = () => { if (overlay.isConnected) void draw() }
  await draw()
}
/** Redraw an open report (after a Review from it wrote or discarded something). */
let reportRedraw: () => void = () => {}
export function refreshRunReport() { reportRedraw() }

// ─── Editor ─────────────────────────────────────────────────────────────────

const act = (type: string) => S!.actions.find(a => a.type === type)
const short = (p: unknown) => shortPath(String(p ?? '')) || String(p ?? '')

/** One line for a workflow card: Ingest → MusicBrainz 98% → lyrics → Shared. */
function summary(steps: WfStep[]): string {
  return steps.map(s => {
    if (s.type === 'scan') return short(s.folder)
    if (s.type === 'match') return `MusicBrainz ${pct(s.apply_at)}%`
    if (s.type === 'move') return short(s.library)
    if (s.type === 'move_folder') return short(s.folder)
    return (act(s.type)?.label ?? s.type).replace(/…$/, '').toLowerCase()
  }).join(' → ')
}

const tog = (attr: string, on: boolean, label: string, tip: string) =>
  `<button type="button" class="tog" ${attr} aria-pressed="${on}" title="${esc(tip)}">${esc(label)}</button>`

/** A field's row: its label on the left, the control on the right. */
const row = (label: string, control: string, hint = '') =>
  `<div class="wf-field"><span class="wf-field-label">${esc(label)}</span><span class="wf-field-control">${control}${hint ? ` <span class="settings-hint">${esc(hint)}</span>` : ''}</span></div>`

function field(s: WfStep, i: number, f: WfField): string {
  const v = s[f.key]
  const at = `data-wf-i="${i}" data-wf-k="${esc(f.key)}"`
  switch (f.kind) {
    case 'folder': {
      const open = S!.picker && S!.picker.i === i && S!.picker.key === f.key
      return row(f.label, `<span class="wf-folder"><input type="text" spellcheck="false" ${at} aria-label="${esc(f.label)}" value="${esc(String(v ?? ''))}" placeholder="/music/Ingest" />
          <button type="button" class="btn btn-ghost btn-sm" data-wf-browse="${i}" data-k="${esc(f.key)}" aria-pressed="${!!open}" title="Pick a folder from the music folders">Browse…</button></span>`, f.hint)
        + (open ? picker() : '')
    }
    case 'library': {
      const libs = S!.libraries.filter(l => l.active)
      return row(f.label, `<select ${at} aria-label="${esc(f.label)}"><option value="">Pick one…</option>
        ${libs.map(l => `<option value="${esc(l.path)}" ${l.path === v ? 'selected' : ''} title="${esc(l.path)}">${esc(l.name)}</option>`).join('')}</select>`, f.hint)
    }
    case 'int':
      return row(f.label, `<input type="number" class="wf-num" ${at} aria-label="${esc(f.label)}" min="${f.min ?? 0}" max="${f.max ?? ''}" value="${Number(v)}" />${f.unit ? ` ${esc(f.unit)}` : ''}`, f.hint)
    case 'percent':
      return row(f.label, `<input type="number" class="wf-num" ${at} aria-label="${esc(f.label)}" min="${Math.round((f.min ?? 0) * 100)}" max="${Math.round((f.max ?? 1) * 100)}" value="${pct(v)}" />%`, f.hint)
    case 'bool':
      return row('', tog(`data-wf-bool="${i}" data-k="${esc(f.key)}"`, !!v, f.label, f.tip ?? ''), f.hint)
    case 'choice':
      return row(f.label, `<span class="tog-row">${(f.choices as [string, string, string][]).map(([cv, label, tip]) =>
        tog(`data-wf-choice="${i}" data-k="${esc(f.key)}" data-v="${esc(cv)}"`, v === cv, label, tip)).join('')}</span>`, f.hint)
    case 'multi': {
      const on = (v as string[]) ?? []
      return row(f.label, `<span class="tog-row">${(f.choices as [string, string, string][]).map(([cv, label, tip]) =>
        tog(`data-wf-multi="${i}" data-k="${esc(f.key)}" data-v="${esc(cv)}"`, on.includes(cv), label, tip)).join('')}</span>`, f.hint)
    }
    case 'tagset': {
      const tags = (v as { field: string; value: string }[]) ?? []
      const opts = (cur: string) => (f.choices as string[]).map(c => `<option value="${esc(c)}" ${c === cur ? 'selected' : ''}>${esc(c.replace(/_/g, ' '))}</option>`).join('')
      const rows = tags.map((t, j) => `<span class="wf-tagrow">
          <select data-wf-i="${i}" data-wf-k="tags" data-wf-j="${j}" data-wf-part="field" aria-label="Tag">${opts(t.field)}</select>
          <input type="text" data-wf-i="${i}" data-wf-k="tags" data-wf-j="${j}" data-wf-part="value" aria-label="Value" value="${esc(t.value)}" placeholder="value" />
          <button type="button" class="btn btn-ghost btn-sm" data-wf-tagdel="${i}" data-j="${j}" title="Remove this tag">✕</button></span>`).join('')
      return row(f.label, `${rows}<button type="button" class="btn btn-ghost btn-sm" data-wf-tagadd="${i}" title="Another tag to set">Add tag</button>`, f.hint)
    }
    case 'urls': {
      const set = !!s.urls_set
      return row(f.label, `<textarea ${at} rows="2" spellcheck="false" autocomplete="off" aria-label="${esc(f.label)}" placeholder="${set ? 'Saved — type to replace' : `Empty: the default targets${S!.notifySet ? '' : ' (none set yet)'}`}">${typeof v === 'string' ? esc(v) : ''}</textarea>
        <span class="wf-buttons">${set ? `<button type="button" class="btn btn-ghost btn-sm" data-wf-wurls-remove="${i}" title="Use the default targets instead">Remove its targets</button>` : ''}
        <button type="button" class="btn btn-ghost btn-sm" data-wf-wurls-test="${i}" title="Send a test message where this workflow's reports would go (what you typed, else the saved targets)">Send test</button></span>`)
    }
  }
  return ''
}

function picker(): string {
  const p = S!.picker!
  const top = !p.path || (S!.roots.includes(p.path) && S!.roots.length === 1)
  const dirs = p.dirs.map(d => `<button type="button" class="wf-pick-dir" data-wf-go="${esc(d.path)}" title="${esc(d.path)}">
      <span>📁 ${esc(d.name)}</span>${d.tracks ? `<span class="ma-dim">${d.tracks.toLocaleString()} tracks</span>` : ''}</button>`).join('')
  return `<div class="wf-picker">
    <div class="wf-pick-head">
      <button type="button" class="btn btn-ghost btn-sm" data-wf-up ${top ? 'disabled' : ''} title="Up a folder">↑</button>
      <code class="wf-pick-path" title="${esc(p.path)}">${esc(p.path ? short(p.path) : 'Music folders')}</code>
      <button type="button" class="btn btn-primary btn-sm" data-wf-use ${p.path ? '' : 'disabled'} title="Put this folder in the field">Use this folder</button>
      <button type="button" class="btn btn-ghost btn-sm" data-wf-pick-close title="Close">✕</button>
    </div>
    ${p.error ? `<div class="review-error">${esc(p.error)}</div>` : ''}
    <div class="wf-pick-list">${dirs || '<span class="ma-dim">No folders in it.</span>'}</div>
  </div>`
}

function stepCard(s: WfStep, i: number, steps: WfStep[]): string {
  const a = act(s.type)
  if (!a) return `<div class="wf-step"><div class="review-error">Unknown step ${esc(s.type)}</div></div>`
  const same = (j: number) => j > 0 && j < steps.length && act(steps[j].type)?.phase === a.phase
  const up = i > 1 && same(i - 1), down = i > 0 && same(i + 1)
  return `<div class="wf-step">
    <div class="wf-step-head"><span class="wf-step-n">${i + 1}</span><strong>${esc(a.label)}</strong><span class="wf-spacer"></span>
      ${i > 0 ? `<button type="button" class="btn btn-ghost btn-sm" data-wf-up-step="${i}" ${up ? '' : 'disabled'} title="Earlier">↑</button>
      <button type="button" class="btn btn-ghost btn-sm" data-wf-down-step="${i}" ${down ? '' : 'disabled'} title="Later">↓</button>
      <button type="button" class="btn btn-ghost btn-sm" data-wf-del-step="${i}" title="Remove this step">✕</button>` : ''}
    </div>
    <div class="settings-hint">${esc(a.desc)}</div>
    ${a.fields.map(f => field(s, i, f)).join('')}
  </div>`
}

function addMenu(steps: WfStep[]): string {
  const used = (a: WfAction) => steps.filter(s => (act(s.type)?.group ?? s.type) === (a.group ?? a.type)).length
  const opts = S!.actions.filter(a => a.phase > 0).map(a => {
    const full = a.max !== null && used(a) >= a.max
    return `<option value="${esc(a.type)}" ${full ? 'disabled' : ''} title="${esc(a.desc)}">${esc(a.label)}${full ? ' (already in it)' : ''}</option>`
  }).join('')
  return `<label class="wf-add"><select id="wf-add" aria-label="Add a step"><option value="">Add a step…</option>${opts}</select></label>`
}

function editor(): string {
  const e = S!.editing!
  const sched = e.schedule
  return `<div class="settings-section wf-editor">
    <div class="settings-section-title">${e.id === null ? 'New workflow' : 'Edit workflow'}</div>
    <label class="field-label">Name <input id="wf-name" type="text" value="${esc(e.name)}" /></label>
    <div class="tog-row">${tog('data-wf-flag="enabled"', e.enabled, 'Scheduled runs on', 'Off: it runs only when you press Run now')}</div>

    <div class="wf-sub">When</div>
    <div class="tog-row">${tog('data-wf-flag="manual"', !sched, 'By hand only', 'No schedule: Run now only')}
      ${DAYS.map((d, i) => tog(`data-wf-day="${i}"`, !!sched?.days.includes(i), d, `Run on ${d}`)).join('')}</div>
    <label class="field-label">At <input id="wf-time" type="time" value="${esc(sched?.time ?? '01:00')}" ${sched ? '' : 'disabled'} />
      <span class="settings-hint">server time (now ${esc(S!.clock)})</span></label>

    <div class="wf-sub">Steps</div>
    <p class="settings-hint">Each step works on the albums still going. Everything up to the moves is staged and written together; cover art and clean-up come after, the report last.</p>
    ${e.steps.map((s, i) => stepCard(s, i, e.steps)).join('')}
    ${addMenu(e.steps)}

    <div class="wf-buttons">
      <button class="btn btn-primary btn-sm" data-wf-save>Save</button>
      <button class="btn btn-ghost btn-sm" data-wf-close>Cancel</button>
      ${e.id !== null ? `<span class="wf-spacer"></span>
        <button class="btn btn-ghost btn-sm" data-wf-forget title="The next run looks at every album folder again, even ones an earlier run handled">Forget handled folders</button>
        <button class="btn btn-ghost btn-sm wf-danger" data-wf-delete>Delete</button>` : ''}
    </div>
  </div>`
}

/** The editor's fields into S.editing (before a redraw or Save). */
function readForm() {
  const s = S!, e = s.editing!
  const v = (id: string) => (s.el.querySelector<HTMLInputElement>(`#${id}`)?.value ?? '')
  e.name = v('wf-name')
  if (e.schedule) e.schedule.time = v('wf-time') || '01:00'
  s.el.querySelectorAll<HTMLInputElement>('[data-wf-i]').forEach(inp => {
    const i = Number(inp.dataset.wfI), k = inp.dataset.wfK!, st = e.steps[i]
    const f = act(st.type)?.fields.find(x => x.key === k)
    if (!f) return
    if (f.kind === 'tagset') {
      const tags = st.tags as { field: string; value: string }[]
      const t = tags[Number(inp.dataset.wfJ)]
      if (t) t[inp.dataset.wfPart as 'field' | 'value'] = inp.value
    } else if (f.kind === 'int') st[k] = Number(inp.value) || 0
    else if (f.kind === 'percent') st[k] = Number(inp.value) / 100
    else if (f.kind === 'urls') {
      // Targets: sent only when typed (replace) or removed (""); left out, the saved ones stay.
      if (inp.value.trim()) st[k] = inp.value.trim()
      else if (st[k] !== '') delete st[k]
    } else st[k] = inp.value.trim()
  })
}

function defaults(a: WfAction): WfStep {
  const s: WfStep = { type: a.type }
  for (const f of a.fields) s[f.key] = JSON.parse(JSON.stringify(f.default))
  return s
}

function startEdit(w: Workflow | null) {
  const s = S!
  const base = w ?? { id: null, name: 'Ingest', enabled: true, schedule: { time: '01:00', days: [0, 1, 2, 3, 4, 5, 6] }, steps: s.defaults }
  s.editing = JSON.parse(JSON.stringify({ id: base.id, name: base.name, enabled: base.enabled, schedule: base.schedule, steps: base.steps }))
  s.picker = null
  draw()
}

async function openPicker(i: number, key: string, path: string) {
  const s = S!
  if (!s.roots.length) {
    const top = await api.fs.tree()
    s.roots = top.path ? [top.path] : top.dirs.map(d => d.path)
  }
  s.picker = { i, key, path: '', dirs: [], error: '' }
  await goTo(path)
}

async function goTo(path: string) {
  const p = S!.picker!
  try {
    const r = await api.fs.tree(path || undefined)
    Object.assign(p, { path: r.path, dirs: r.dirs, error: '' })
  } catch (err) {
    if (path) { await goTo(''); p.error = `${short(path)}: ${errText(err)}`; return }
    p.error = errText(err)
  }
}

function parentOf(path: string): string {
  if (S!.roots.includes(path)) return ''
  const up = path.replace(/\/+$/, '').replace(/\/[^/]*$/, '')
  return up || ''
}

/** Editor clicks; true when handled. */
async function editClick(b: HTMLElement): Promise<boolean> {
  const s = S!, e = s.editing!, d = b.dataset
  const n = (x?: string) => Number(x)
  readForm()
  if (d.wfFlag === 'enabled') e.enabled = !e.enabled
  else if (d.wfFlag === 'manual') e.schedule = e.schedule ? null : { time: '01:00', days: [0, 1, 2, 3, 4, 5, 6] }
  else if (d.wfDay) {
    const day = n(d.wfDay)
    e.schedule ??= { time: '01:00', days: [] }
    e.schedule.days = e.schedule.days.includes(day) ? e.schedule.days.filter(x => x !== day) : [...e.schedule.days, day].sort()
    if (!e.schedule.days.length) e.schedule = null
  }
  else if (d.wfBool) { const st = e.steps[n(d.wfBool)]; st[d.k!] = !st[d.k!] }
  else if (d.wfChoice) e.steps[n(d.wfChoice)][d.k!] = d.v
  else if (d.wfMulti) {
    const st = e.steps[n(d.wfMulti)], cur = (st[d.k!] as string[]) ?? []
    st[d.k!] = cur.includes(d.v!) ? cur.filter(x => x !== d.v) : [...cur, d.v!]
  }
  else if (d.wfTagadd) {
    const st = e.steps[n(d.wfTagadd)], f = act(st.type)!.fields.find(x => x.kind === 'tagset')!
    const tags = (st.tags as { field: string; value: string }[]) ?? (st.tags = [])
    tags.push({ field: (f.choices as string[])[0], value: '' })
  }
  else if (d.wfTagdel) (e.steps[n(d.wfTagdel)].tags as unknown[]).splice(n(d.j), 1)
  else if (d.wfUpStep || d.wfDownStep) {
    const i = n(d.wfUpStep ?? d.wfDownStep), j = d.wfUpStep ? i - 1 : i + 1;
    [e.steps[i], e.steps[j]] = [e.steps[j], e.steps[i]]
    s.picker = null
  }
  else if (d.wfDelStep) { e.steps.splice(n(d.wfDelStep), 1); s.picker = null }
  else if (d.wfBrowse) {
    const i = n(d.wfBrowse)
    if (s.picker && s.picker.i === i && s.picker.key === d.k) s.picker = null
    else await openPicker(i, d.k!, String(e.steps[i][d.k!] ?? ''))
  }
  else if (d.wfGo !== undefined) await goTo(d.wfGo)
  else if (d.wfUp !== undefined && s.picker) await goTo(parentOf(s.picker.path))
  else if (d.wfUse !== undefined && s.picker) { e.steps[s.picker.i][s.picker.key] = s.picker.path; s.picker = null }
  else if (d.wfPickClose !== undefined) s.picker = null
  else if (d.wfWurlsRemove) { const st = e.steps[n(d.wfWurlsRemove)]; st.urls = ''; st.urls_set = false }
  else if (d.wfWurlsTest) {
    const typed = e.steps[n(d.wfWurlsTest)].urls
    const urls = typeof typed === 'string' && typed ? typed : undefined
    const r = e.id !== null ? await api.workflows.testWorkflowNotify(e.id, urls) : await api.workflows.testNotify(urls)
    toast(`Test sent to ${r.sent} target${r.sent !== 1 ? 's' : ''}`, 'success')
    return true
  }
  else if (d.wfSave !== undefined) {
    const saved = await api.workflows.save(e.id, { name: e.name, enabled: e.enabled, schedule: e.schedule, steps: e.steps })
    toast(`Saved “${saved.name}”`, 'success')
    s.editing = null
    await renderWorkflows(s.el)
    return true
  } else if (d.wfForget !== undefined && e.id !== null) {
    const r = await api.workflows.forget(e.id)
    toast(`The next run looks at ${r.forgotten} handled folder${r.forgotten !== 1 ? 's' : ''} again`, 'info')
    return true
  } else if (d.wfDelete !== undefined && e.id !== null) {
    if (b.dataset.armed !== '1') { b.dataset.armed = '1'; b.textContent = 'Delete — sure?'; return true }
    await api.workflows.remove(e.id)
    toast(`Deleted “${e.name}” (its past runs stay listed)`, 'success')
    s.editing = null
    await renderWorkflows(s.el)
    return true
  } else return false
  draw()
  return true
}

export function wireWorkflows(el: HTMLElement) {
  el.addEventListener('change', (ev) => {
    const t = ev.target as HTMLSelectElement
    if (t.id !== 'wf-add' || !S?.editing || !t.value) return
    readForm()
    const a = act(t.value)!, steps = S.editing.steps
    // After the last step of the same or an earlier phase.
    let at = steps.length
    while (at > 1 && (act(steps[at - 1].type)?.phase ?? 0) > a.phase) at--
    steps.splice(at, 0, defaults(a))
    draw()
  })
  el.addEventListener('click', async (ev) => {
    const t = (ev.target as HTMLElement)
    const s = S
    if (!s) return
    const b = t.closest<HTMLElement>('button, tr[data-wf-open]')
    if (!b) return
    const d = b.dataset
    try {
      if (await workflowAction(b)) { if (d.wfEnable || d.wfRun || d.wfDry) await renderWorkflows(el); return }
      if (d.wfNew !== undefined) startEdit(null)
      else if (d.wfEdit) startEdit(s.list.find(w => w.id === Number(d.wfEdit)) ?? null)
      else if (d.wfClose !== undefined) { s.editing = null; s.picker = null; draw() }
      else if (d.wfCancel) {
        await api.workflows.cancel(d.wfCancel)
        toast('Cancelling — it stops before the next album', 'info')
      } else if (d.wfOpen) {
        const id = d.wfOpen
        if (s.open.has(id)) s.open.delete(id)
        else {
          s.open.add(id)
          draw()
          s.details.set(id, await api.workflows.getRun(id))
        }
        draw()
      } else if (s.editing) {
        await editClick(b)
      } else if (d.wfNotifySave !== undefined || d.wfNotifyRemove !== undefined) {
        const urls = (el.querySelector<HTMLTextAreaElement>('#wf-urls')?.value ?? '').trim()
        const publicUrl = (el.querySelector<HTMLInputElement>('#wf-public')?.value ?? '').trim()
        const body: Record<string, string> = { public_url: publicUrl }
        if (d.wfNotifyRemove !== undefined) body.notify_urls = ''
        else if (urls) body.notify_urls = urls
        await api.settings.update(body)
        toast(d.wfNotifyRemove !== undefined ? 'Notification targets removed' : 'Notifications saved', 'success')
        await renderWorkflows(el)
      } else if (d.wfNotifyTest !== undefined) {
        const r = await api.workflows.testNotify()
        toast(`Test sent to ${r.sent} target${r.sent !== 1 ? 's' : ''}`, 'success')
      }
    } catch (err) {
      toast(errText(err), 'error')
    }
  })
}
