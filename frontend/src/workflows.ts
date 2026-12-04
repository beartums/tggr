// Settings → Workflows: saved ingest workflows (core/workflows.py), run on a
// schedule or by hand (Run now / Dry run), the running one's progress with
// Cancel, recent runs with each album's outcome, and where reports go
// (Apprise URLs). One workflow is edited at a time; Save writes it.
import { api, LibraryInfo, WfAlbum, WfRun, WfSchedule, WfStep, Workflow } from './api'
import { toast } from './toast'
import { esc } from './util'
import { errText, shortPath } from './staged'

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
const OUTCOME: Record<string, { label: string; cls: string; tip: string }> = {
  filed:    { label: 'filed', cls: 'mb-good', tip: 'Tags, lyrics and the move written' },
  tagged:   { label: 'tagged', cls: 'mb-good', tip: 'Tags and lyrics written (moving is off)' },
  review:   { label: 'to review', cls: 'mb-ok', tip: 'Tags staged: check them in Review, then write them' },
  held:     { label: 'not moved', cls: 'mb-ok', tip: 'Tags written; the move was held (see why)' },
  no_match: { label: 'no match', cls: 'mb-none', tip: 'Nothing on MusicBrainz fit well enough: left as it was' },
  error:    { label: 'failed', cls: 'mb-bad', tip: 'Something went wrong (see why)' },
  waiting:  { label: 'still copying', cls: 'mb-none', tip: 'Changed too recently: the next run looks again' },
  seen:     { label: 'seen before', cls: 'mb-none', tip: 'Handled by an earlier run and unchanged since: skipped' },
}
const ORDER = ['filed', 'tagged', 'review', 'held', 'no_match', 'error', 'waiting', 'seen']
const STATUS_CLS: Record<string, string> = { done: 'mb-good', running: 'mb-ok', cancelled: 'mb-none', interrupted: 'mb-bad', error: 'mb-bad' }

const fmtTime = (t: number | null) => t ? new Date(t * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '—'
const pct = (x: unknown) => Math.round(Number(x) * 100)
const step = (w: { steps: WfStep[] }, type: WfStep['type']) => w.steps.find(s => s.type === type)!

function scheduleText(s: WfSchedule | null): string {
  if (!s) return 'By hand only'
  const days = s.days.length === 7 ? 'Every day' : s.days.length === 5 && s.days.every(d => d < 5) ? 'Weekdays'
    : s.days.map(d => DAYS[d]).join(', ')
  return `${days} at ${s.time}`
}

function chips(counts: Record<string, number>, dry = false): string {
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
          libraries: [], clock: '', notifySet: false, publicUrl: '' }
  S.el = el
  try {
    const [l, runs, libs, cfg] = await Promise.all([api.workflows.list(), api.workflows.runs(), api.settings.libraries(),
                                                    api.settings.get()])
    Object.assign(S, { list: l.workflows, defaults: l.defaults, running: l.running, runs, libraries: libs,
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
    const scan = step(w, 'scan'), move = step(w, 'move')
    return `<div class="bg-card wf-card">
      <div class="bg-card-head">
        <span><span class="wf-dot ${w.enabled ? 'on' : ''}" title="${w.enabled ? 'On: runs on its schedule' : 'Off: runs only by hand'}"></span>
          <strong>${esc(w.name)}</strong></span>
        <span class="wf-actions">
          <button class="btn btn-primary btn-sm" data-wf-run="${w.id}" ${s.running ? 'disabled' : ''} title="Run it now">Run now</button>
          <button class="btn btn-ghost btn-sm" data-wf-dry="${w.id}" ${s.running ? 'disabled' : ''} title="Look everything up and report what would happen; change nothing">Dry run</button>
          <button class="btn btn-ghost btn-sm" data-wf-edit="${w.id}">Edit</button>
        </span>
      </div>
      <div class="ma-dim">${esc(scheduleText(w.schedule))}${w.enabled && w.next_run ? ` · next ${esc(fmtTime(w.next_run))}` : ''}</div>
      <div class="ma-dim">${esc(shortPath(String(scan.folder)) || String(scan.folder))} → MusicBrainz (write at ${pct(step(w, 'match').apply_at)}%)${step(w, 'lyrics').enabled ? ' → lyrics' : ''}${move.enabled ? ` → ${esc(shortPath(String(move.library)) || String(move.library))}` : ''}${step(w, 'notify').enabled ? ' → notify' : ''}</div>
      ${last ? `<div class="wf-last">Last: ${esc(fmtTime(last.started_at))} <span class="mb-score ${STATUS_CLS[last.status] ?? ''}">${esc(last.status)}</span> ${chips(last.counts, !!last.dry_run)}</div>` : ''}
    </div>`
  }).join('')
  const live = s.running ? s.runs.find(r => r.id === s.running) : null
  s.el.innerHTML = `
    ${live ? `<div class="settings-section"><div class="settings-section-title">Running</div>${liveCard(live)}</div>` : ''}
    <div class="settings-section">
      <div class="settings-section-title">Workflows</div>
      <p class="settings-hint">An ingest: scan a folder, match each album on MusicBrainz, then for the close matches look up lyrics, move them into a library and write it all — one History entry per run. Weaker matches are staged for Review. Schedules use the server's clock (now ${esc(s.clock)}).</p>
      ${cards || '<div class="settings-hint">None yet.</div>'}
      <button class="btn btn-ghost btn-sm" data-wf-new>New workflow</button>
    </div>
    <div class="settings-section">
      <div class="settings-section-title">Recent runs</div>
      ${runsTable()}
    </div>
    <div class="settings-section">
      <div class="settings-section-title">Notifications</div>
      <p class="settings-hint">Run reports go to a workflow's own targets (set in the workflow), else to these default ones. Targets are <span class="settings-link">Apprise</span> URLs, one per line — e.g. <code>discord://webhook_id/token</code>, <code>ntfys://ntfy.sh/topic</code>, <code>mailtos://user:pass@example.com</code>.</p>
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
        <td>${chips(r.counts, r.dry_run)}</td><td>${took}</td></tr>
      ${open ? `<tr class="wf-detail"><td colspan="5">${d ? detail(d) : '<span class="ma-dim">Loading…</span>'}</td></tr>` : ''}`
  }).join('')
  return `<table class="pr-table bg-jobs wf-runs"><thead><tr><th>Started</th><th>Workflow</th><th>Status</th><th>Albums</th><th>Took</th></tr></thead><tbody>${rows}</tbody></table>`
}

function albumLine(a: WfAlbum, dry: boolean): string {
  const o = OUTCOME[a.outcome] ?? { label: a.outcome, cls: '', tip: '' }
  const rel = a.release ? `<div class="ma-dim">MusicBrainz: ${esc(a.release.album)} · ${esc(a.release.artist)}${a.release.date ? ` · ${esc(a.release.date)}` : ''}${a.release.country ? ` · ${esc(a.release.country)}` : ''} · ${a.release.tracks} tracks${a.release.by_disc_id ? ' · by disc ID' : ''}${a.quality !== undefined ? ` · <span title="How well your tracks fit it: titles, numbers and lengths">fit ${pct(a.quality)}%</span>` : ''}</div>` : ''
  const why = [a.error, ...(a.reasons ?? [])].filter(Boolean).map(x => `<div class="pr-msg">${esc(String(x))}</div>`).join('')
  const extra = [a.dest ? `→ ${esc(shortPath(a.dest) || a.dest)}` : '', a.lyrics ? `${a.lyrics} lyrics` : ''].filter(Boolean).join(' · ')
  return `<div class="wf-album"><span class="mb-score ${o.cls}" title="${esc((dry ? 'Would be: ' : '') + o.tip)}">${o.label}</span>
    <strong>${esc(a.artist ?? '?')} — ${esc(a.album)}</strong> <span class="ma-dim">${a.tracks} tracks · ${esc(shortPath(a.directory) || a.directory)}</span>
    ${rel}${extra ? `<div class="ma-dim">${extra}</div>` : ''}${why}</div>`
}

function detail(r: WfRun): string {
  const albums = r.albums.map(a => albumLine(a, r.dry_run)).join('')
  const notes = [...(r.notes ?? []), ...(r.error ? [`Error: ${r.error}`] : [])].map(n => `<div class="pr-msg">${esc(n)}</div>`).join('')
  const hist = r.change_id ? '<div class="settings-hint">Undo the whole run from History.</div>' : ''
  return (albums || '<div class="ma-dim">No albums.</div>') + notes + hist
}

// ─── Editor ─────────────────────────────────────────────────────────────────

function editor(): string {
  const e = S!.editing!
  const g = (t: WfStep['type']) => step(e, t)
  const scan = g('scan'), m = g('match'), ly = g('lyrics'), mv = g('move'), nt = g('notify')
  const tog = (attr: string, on: boolean, label: string, tip: string) =>
    `<button type="button" class="tog" ${attr} aria-pressed="${on}" title="${esc(tip)}">${label}</button>`
  const pick = (name: string, value: string, opts: [string, string, string][]) =>
    opts.map(([v, label, tip]) => tog(`data-wf-pick="${name}" data-v="${v}"`, value === v, label, tip)).join('')
  const libs = S!.libraries.filter(l => l.active)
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

    <div class="wf-sub">1 · Scan</div>
    <label class="field-label">Folder <input id="wf-folder" type="text" spellcheck="false" value="${esc(String(scan.folder))}" placeholder="/music/Ingest" /></label>
    <label class="field-label">Leave folders changed in the last <input id="wf-settle" type="number" min="0" max="1440" value="${Number(scan.settle_minutes)}" class="wf-num" /> minutes <span class="settings-hint">(still copying)</span></label>

    <div class="wf-sub">2 · Match on MusicBrainz</div>
    <label class="field-label">Stage at <input id="wf-stage" type="number" min="50" max="100" value="${pct(m.stage_at)}" class="wf-num" />%
      <span class="settings-hint">tags staged for Review; below this the album is left alone</span></label>
    <label class="field-label">Write at <input id="wf-apply" type="number" min="50" max="100" value="${pct(m.apply_at)}" class="wf-num" />%
      <span class="settings-hint">and every track paired, the same track count, no close runner-up: written and moved</span></label>
    <label class="field-label">Runner-up margin <input id="wf-margin" type="number" min="0" max="50" value="${pct(m.margin)}" class="wf-num" />%
      <span class="settings-hint">a different album this close behind sends it to Review</span></label>
    <label class="field-label">Releases scored per album <input id="wf-tries" type="number" min="1" max="20" value="${Number(m.tries)}" class="wf-num" />
      <span class="settings-hint">about a second each</span></label>
    <div class="tog-row">${tog('data-wf-flag="original_year"', !!m.original_year, 'Original year', "The album's first release year, not this edition's")}</div>

    <div class="wf-sub">3 · Lyrics</div>
    <div class="tog-row">${tog('data-wf-flag="lyrics"', !!ly.enabled, 'Look up lyrics', 'LRCLIB, for the albums being written')}
      ${pick('prefer', String(ly.prefer), [['synced', 'Prefer synced', 'Timed lyrics when there are any'], ['plain', 'Prefer plain', 'Plain text even when timed exist']])}</div>

    <div class="wf-sub">4 · Move</div>
    <div class="tog-row">${tog('data-wf-flag="move"', !!mv.enabled, 'Move into a library', "Where the library's layout puts each file")}</div>
    <label class="field-label">Library <select id="wf-library" ${mv.enabled ? '' : 'disabled'}>
      <option value="">Pick one…</option>
      ${libs.map(l => `<option value="${esc(l.path)}" ${l.path === mv.library ? 'selected' : ''}>${esc(l.name)}</option>`).join('')}
    </select></label>

    <div class="wf-sub">5 · Notify</div>
    <div class="tog-row">${tog('data-wf-flag="notify"', !!nt.enabled, 'Send a report', "To this workflow's targets, else the default ones")}
      ${pick('when', String(nt.when), [['always', 'Every run', 'Even when there was nothing new'], ['changes', 'When something changed', 'Something filed, staged or failed'], ['problems', 'Only problems', 'Something to review, unmatched, held or failed']])}</div>
    <label class="field-label">This workflow's targets
      <textarea id="wf-wurls" rows="2" spellcheck="false" autocomplete="off" placeholder="${nt.urls_set ? 'Saved — type to replace' : `Empty: the default targets${S!.notifySet ? '' : ' (none set yet)'}`}">${typeof nt.urls === 'string' ? esc(nt.urls) : ''}</textarea></label>
    <div class="wf-buttons">
      ${nt.urls_set ? '<button type="button" class="btn btn-ghost btn-sm" data-wf-wurls-remove title="Use the default targets instead">Remove its targets</button>' : ''}
      <button type="button" class="btn btn-ghost btn-sm" data-wf-wurls-test title="Send a test message where this workflow's reports would go (what you typed, else the saved targets)">Send test</button>
    </div>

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
  Object.assign(step(e, 'scan'), { folder: v('wf-folder').trim(), settle_minutes: Number(v('wf-settle')) || 0 })
  Object.assign(step(e, 'match'), { stage_at: Number(v('wf-stage')) / 100, apply_at: Number(v('wf-apply')) / 100,
                                    margin: Number(v('wf-margin')) / 100, tries: Number(v('wf-tries')) || 6 })
  step(e, 'move').library = v('wf-library')
  // Targets: sent only when typed (replace) or removed (""); left out, the saved ones stay.
  const typed = v('wf-wurls').trim(), nt = step(e, 'notify')
  if (typed) nt.urls = typed
  else if (nt.urls !== '') delete nt.urls
}

function startEdit(w: Workflow | null) {
  const s = S!
  const base = w ?? { id: null, name: 'Ingest', enabled: true, schedule: { time: '01:00', days: [0, 1, 2, 3, 4, 5, 6] }, steps: s.defaults }
  s.editing = JSON.parse(JSON.stringify({ id: base.id, name: base.name, enabled: base.enabled, schedule: base.schedule, steps: base.steps }))
  draw()
}

export function wireWorkflows(el: HTMLElement) {
  el.addEventListener('click', async (ev) => {
    const t = (ev.target as HTMLElement)
    const s = S
    if (!s) return
    const b = t.closest<HTMLElement>('button, tr[data-wf-open]')
    if (!b) return
    const d = b.dataset
    try {
      if (d.wfNew !== undefined) startEdit(null)
      else if (d.wfEdit) startEdit(s.list.find(w => w.id === Number(d.wfEdit)) ?? null)
      else if (d.wfClose !== undefined) { s.editing = null; draw() }
      else if (d.wfRun || d.wfDry) {
        const id = Number(d.wfRun ?? d.wfDry), dry = !!d.wfDry
        const { run_id } = await api.workflows.run(id, dry)
        toast(dry ? 'Dry run started — nothing will change' : 'Workflow started', 'info')
        s.running = run_id
        s.open.add(run_id)
        await renderWorkflows(el)
      } else if (d.wfCancel) {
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
        const e = s.editing
        if (d.wfFlag || d.wfDay || d.wfPick || d.wfWurlsRemove !== undefined || d.wfWurlsTest !== undefined) readForm()
        if (d.wfFlag === 'enabled') e.enabled = !e.enabled
        else if (d.wfFlag === 'manual') e.schedule = e.schedule ? null : { time: '01:00', days: [0, 1, 2, 3, 4, 5, 6] }
        else if (d.wfWurlsRemove !== undefined) { step(e, 'notify').urls = ''; step(e, 'notify').urls_set = false }
        else if (d.wfWurlsTest !== undefined) {
          const typed = step(e, 'notify').urls
          const urls = typeof typed === 'string' && typed ? typed : undefined
          const r = e.id !== null ? await api.workflows.testWorkflowNotify(e.id, urls) : await api.workflows.testNotify(urls)
          toast(`Test sent to ${r.sent} target${r.sent !== 1 ? 's' : ''}`, 'success')
          return
        }
        else if (d.wfFlag === 'original_year') step(e, 'match').original_year = !step(e, 'match').original_year
        else if (d.wfFlag === 'lyrics' || d.wfFlag === 'move' || d.wfFlag === 'notify') step(e, d.wfFlag).enabled = !step(e, d.wfFlag).enabled
        else if (d.wfDay) {
          const day = Number(d.wfDay)
          e.schedule ??= { time: '01:00', days: [] }
          e.schedule.days = e.schedule.days.includes(day) ? e.schedule.days.filter(x => x !== day) : [...e.schedule.days, day].sort()
          if (!e.schedule.days.length) e.schedule = null
        } else if (d.wfPick) step(e, d.wfPick === 'prefer' ? 'lyrics' : 'notify')[d.wfPick] = d.v
        else if (d.wfSave !== undefined) {
          readForm()
          const saved = await api.workflows.save(e.id, { name: e.name, enabled: e.enabled, schedule: e.schedule, steps: e.steps })
          toast(`Saved “${saved.name}”`, 'success')
          s.editing = null
          await renderWorkflows(el)
          return
        } else if (d.wfForget !== undefined && e.id !== null) {
          const r = await api.workflows.forget(e.id)
          toast(`The next run looks at ${r.forgotten} handled folder${r.forgotten !== 1 ? 's' : ''} again`, 'info')
          return
        } else if (d.wfDelete !== undefined && e.id !== null) {
          if (b.dataset.armed !== '1') { b.dataset.armed = '1'; b.textContent = 'Delete — sure?'; return }
          await api.workflows.remove(e.id)
          toast(`Deleted “${e.name}” (its past runs stay listed)`, 'success')
          s.editing = null
          await renderWorkflows(el)
          return
        } else return
        draw()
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
