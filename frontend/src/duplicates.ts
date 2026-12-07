// Duplicate tracks, reviewed in a dense table: one row per copy, groups
// banded, the keeper picked (core/duplicates.py: keep-first libraries, then
// the fuller album, then quality). Columns resize (drag a header's edge) and
// reorder (drag a header); both are remembered. Nothing starts ticked: tick
// groups by likelihood or evidence, or one by one; groups whose trashing
// would leave a gap in an album are never ticked in bulk. Opened with tracks
// selected, it shows only their groups, those copies kept and the groups
// ticked. Apply shows a summary first, then moves the other copies' files to
// the trash, one History entry, undoable.
import { api, DuplicateGroup, DuplicateTrack } from './api'
import { toast } from './toast'
import { esc, fmtBitrate, fmtDuration, fmtSampleRate } from './util'
import { errText, shortPath } from './staged'
import { KIND_LABEL } from './columns'
import { trackQuality, qualityTitle } from './quality'

const fmtSize = (b: number | null) => b ? `${(b / 1048576).toFixed(1)} MB` : ''
const evidenceText = (e: Record<string, number>) => 'Evidence: ' + (Object.entries(e).map(([k, v]) => `${KIND_LABEL[k] ?? k} ${v}%`).join(', ') || 'none')
const libName = (p: string | null) => p ? p.split('/').filter(Boolean).pop() ?? p : '—'
const STRONG = ['musicbrainz', 'sound']

type Col = { key: string; label: string; w: number; title?: string; cell: (t: DuplicateTrack, lib: (t: DuplicateTrack) => boolean) => string }
const COLS: Col[] = [
  { key: 'quality', label: '', w: 24, title: 'Tag quality (as in the track list): red no title/artist/album · yellow something else missing · green complete',
    cell: t => `<td class="dup-q" title="${esc(qualityTitle(t))}"><span class="quality-dot quality-dot-${trackQuality(t)}"></span></td>` },
  { key: 'title', label: 'Title', w: 200, cell: t => `<td title="${esc(t.title ?? '')}">${esc(t.title ?? '')}${t.read_only ? ' <span title="Read-only: never trashed">🔒</span>' : ''}</td>` },
  { key: 'artist', label: 'Artist', w: 140, cell: t => `<td title="${esc(t.artist ?? '')}">${esc(t.artist ?? '')}</td>` },
  { key: 'album', label: 'Album', w: 160, cell: t => `<td title="${esc(t.album ?? '')}">${esc(t.album ?? '')}</td>` },
  { key: 'library', label: 'Library', w: 110, cell: (t, kf) => `<td class="${kf(t) ? 'dup-keeplib' : ''}" title="${esc(t.library ?? 'Not under a library root')}${kf(t) ? ' (kept first)' : ''}">${esc(libName(t.library))}</td>` },
  { key: 'folder', label: 'Folder', w: 220, cell: t => `<td class="dup-path" title="${esc(t.path)}">${esc(shortPath(t.directory))}</td>` },
  { key: 'format', label: 'Format', w: 110, cell: t => `<td>${esc(t.format.toUpperCase())} ${fmtBitrate(t.bitrate)}${t.sample_rate ? ` <span class="ma-dim">${fmtSampleRate(t.sample_rate)}</span>` : ''}</td>` },
  { key: 'length', label: 'Length', w: 56, cell: t => `<td class="dup-num">${fmtDuration(t.duration)}</td>` },
  { key: 'size', label: 'Size', w: 64, cell: t => `<td class="dup-num">${fmtSize(t.size)}</td>` },
  { key: 'likely', label: 'Likely', w: 52, title: "How likely it's the same recording as its closest copy",
    cell: t => `<td class="dup-num dup-pct" title="${esc(evidenceText(t.evidence))}">${t.likelihood != null ? `${t.likelihood}%` : ''}</td>` },
]
const FIXED = { group: 40, keep: 40 }
const LAYOUT_KEY = 'tggr.dupColumns'

function loadLayout(): { order: string[]; widths: Record<string, number> } {
  let saved: { order?: string[]; widths?: Record<string, number> } = {}
  try { saved = JSON.parse(localStorage.getItem(LAYOUT_KEY) ?? '{}') } catch { /* defaults */ }
  const known = COLS.map(c => c.key)
  const order = [...(saved.order ?? []).filter(k => known.includes(k)), ...known.filter(k => !(saved.order ?? []).includes(k))]
  return { order, widths: saved.widths ?? {} }
}
function saveLayout(l: { order: string[]; widths: Record<string, number> }) {
  try { localStorage.setItem(LAYOUT_KEY, JSON.stringify(l)) } catch { /* not kept */ }
}

/**
 * focus: open on just the group holding this track (a list row's ⧉).
 * selected: the list's selected tracks: only their groups, them kept, ticked.
 */
export async function openDuplicates(onDone: () => Promise<void>, focus?: number, selected?: number[]) {
  let groups: DuplicateGroup[], total: number, minPct: number, keepLibs: string[]
  let fp: { tracks: number; fingerprinted: number; available: boolean }
  try {
    [{ groups, total, min_likelihood: minPct, keep_libraries: keepLibs }, fp] =
      await Promise.all([api.library.duplicates(), api.library.fingerprints()])
  } catch (e) { toast(`Failed: ${errText(e)}`, 'error'); return }
  const picked = new Set(selected ?? [])
  if (focus != null) groups = groups.filter(g => g.tracks.some(t => t.id === focus))
  else if (picked.size) groups = groups.filter(g => g.tracks.some(t => picked.has(t.id)))
  if (focus != null || picked.size) total = groups.length
  if (!groups.length) { toast(picked.size ? 'None of the selected tracks has a duplicate' : 'No duplicates found', 'info'); return }

  // Tracks come keeper-first (the usual ranking), so with several copies of
  // one recording selected, the best-ranked selected one is kept.
  const keep = groups.map(g => (g.tracks.find(t => picked.has(t.id)) ?? g.tracks.find(t => !t.read_only) ?? g.tracks[0]).id)
  // Ticked group indexes: a ⧉-opened group, or the selected tracks' groups.
  const on = new Set<number>(focus != null || picked.size ? groups.keys() : [])
  const keepFirst = new Set(keepLibs)
  const kf = (t: DuplicateTrack) => t.library != null && keepFirst.has(t.library)
  const layout = loadLayout()
  let summary = false

  const fpNote = !fp.available ? 'Sound matching needs fpcalc.'
    : fp.fingerprinted < fp.tracks ? `Sound matching: ${fp.fingerprinted.toLocaleString()} of ${fp.tracks.toLocaleString()} tracks fingerprinted.`
      : 'Sound matching: every track is fingerprinted.'
  const about = `Copies at least ${minPct}% likely to be the same recording (the view's ⚙). Kept: ${keepLibs.length ? `copies in ${keepLibs.map(libName).join(', ')} first, then` : ''} the copy in the fuller album, then lossless, bitrate, sample rate, size. The others' files go to the trash; undo from History. ${fpNote} Drag a header to move a column, its edge to resize it (double-click resets).`
  const overlay = document.createElement('div')
  overlay.className = 'fix-confirm-overlay'
  overlay.innerHTML = `
    <div class="fix-confirm-modal pr-modal dup-modal" role="dialog" aria-label="Duplicate tracks">
      <div class="fix-confirm-header dup-head">
        <span class="fix-confirm-title">Duplicates · ${total.toLocaleString()} group${total !== 1 ? 's' : ''}${picked.size ? ' (selected)' : ''}${groups.length < total ? ` (first ${groups.length})` : ''}</span>
        <span class="dup-about" title="${esc(about)}" tabindex="0" aria-label="About">ⓘ</span>
        <span class="dup-pick">
          <button type="button" class="btn btn-ghost btn-sm" id="dup-tick" title="Tick every group at least this likely, except ones that would leave a gap in an album or hold only read-only copies">Tick ≥</button>
          <input type="number" id="dup-tick-pct" min="1" max="99" value="${Math.max(95, minPct)}" />%
          <button type="button" class="tog" id="dup-strong" aria-pressed="false" title="Tick only groups matched by MusicBrainz recording or by sound, not by tags alone">Sound / MB only</button>
          <button type="button" class="btn btn-ghost btn-sm" id="dup-none">Untick all</button>
          ${fp.available && fp.fingerprinted < fp.tracks ? '<button type="button" class="btn btn-link btn-sm" id="dup-fp" title="Fingerprint the rest in the background; reopen this when it\'s done">Fingerprint</button>' : ''}
          <span class="ma-dim" id="dup-count"></span>
        </span>
        <button class="btn btn-ghost btn-icon fix-confirm-close" aria-label="Close">✕</button>
      </div>
      <div class="fix-confirm-body pr-body dup-body">
        <table class="dup-table"><colgroup id="dup-cols"></colgroup><thead><tr id="dup-headrow"></tr></thead><tbody id="dup-rows"></tbody></table>
      </div>
      <div class="fix-confirm-footer" id="dup-foot"></div>
    </div>`
  document.body.appendChild(overlay)
  const $ = <T extends HTMLElement>(sel: string) => overlay.querySelector<T>(sel)!
  const close = () => { overlay.remove(); document.removeEventListener('keydown', onKey) }
  const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
  document.addEventListener('keydown', onKey)
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })
  $('.fix-confirm-close').addEventListener('click', close)

  const cols = () => layout.order.map(k => COLS.find(c => c.key === k)!)
  const width = (c: Col) => layout.widths[c.key] ?? c.w
  const renderHead = () => {
    $('#dup-cols').innerHTML = `<col style="width:${FIXED.group}px"><col style="width:${FIXED.keep}px">` + cols().map(c => `<col style="width:${width(c)}px">`).join('')
    $('#dup-headrow').innerHTML = `<th title="Ticked: trash this group's other copies"></th><th title="The copy to keep">Keep</th>` +
      cols().map(c => `<th data-col="${c.key}" draggable="true" ${c.title ? `title="${esc(c.title)}"` : ''}>${esc(c.label)}<span class="col-resizer" title="Drag to resize · double-click to reset"></span></th>`).join('')
    const table = overlay.querySelector<HTMLTableElement>('.dup-table')!
    table.style.width = `${FIXED.group + FIXED.keep + cols().reduce((s, c) => s + width(c), 0)}px`
  }

  const keeperOf = (i: number) => groups[i].tracks.find(t => t.id === keep[i])!
  const losersOf = (i: number) => groups[i].tracks.filter(t => t.id !== keep[i] && !t.read_only)
  const losers = () => [...on].sort((a, b) => a - b).flatMap(losersOf)
  /** How many copies each album (album_key) loses when these groups are trashed. */
  const goingFrom = (set: Iterable<number>) => {
    const going = new Map<string, number>()
    for (const i of set) for (const t of losersOf(i)) {
      if (t.album_key) going.set(t.album_key, (going.get(t.album_key) ?? 0) + 1)
    }
    return going
  }
  /**
   * A group's copies whose trashing would leave the rest of their album
   * behind, given what's going from each album. A second copy in the
   * keeper's own album folder is no gap.
   */
  const gapsWith = (i: number, going: Map<string, number>): DuplicateTrack[] => {
    const kept = keeperOf(i).album_key
    return losersOf(i).filter(t => t.album_key && t.album_key !== kept && t.album_mates > (going.get(t.album_key) ?? 0))
  }
  // Rows: a ticked group's gaps with what's ticked; an unticked one's even
  // with every group ticked (a whole duplicated album trashed together
  // leaves no gap).
  let goingAll = new Map<string, number>()
  const strong = (g: DuplicateGroup) => g.tracks.some(t => STRONG.some(k => (t.evidence[k] ?? 0) > 0))

  const renderRows = () => {
    const goingOn = goingFrom(on)
    const shown = cols()
    $('#dup-rows').innerHTML = groups.map((g, i) => {
      const off = !on.has(i)
      const gap = gapsWith(i, off ? goingAll : goingOn)
      const gapNote = gap.length
        ? `<span class="dup-gap" title="Trashing ${gap.length === 1 ? 'a copy' : 'copies'} here leaves the rest of ${esc(gap[0].album ?? 'its album')} behind in ${esc(shortPath(gap[0].directory))}. Pick another keeper, or tick it by hand if that's fine.">⚠</span>`
        : ''
      return g.tracks.map((t, n) => {
        const kept = t.id === keep[i]
        const fate = off || kept || t.read_only ? '' : ' dup-loser'
        const lead = n === 0
          ? `<td class="dup-g" rowspan="${g.tracks.length}"><input type="checkbox" data-group="${i}" ${off ? '' : 'checked'} title="Tick to trash this group's other copies (${g.likelihood}% likely)" />${gapNote}</td>`
          : ''
        return `<tr class="dup-row${fate}${n === 0 ? ' dup-first' : ''}${i % 2 ? ' dup-alt' : ''}${off ? ' dup-off' : ''}">${lead}
          <td class="dup-k"><input type="radio" name="dup-${i}" data-keep="${i}:${t.id}" ${kept ? 'checked' : ''} title="Keep this copy" /></td>
          ${shown.map(c => c.cell(t, kf)).join('')}</tr>`
      }).join('')
    }).join('')
  }

  const renderFoot = () => {
    const ids = losers()
    $('#dup-count').textContent = `${on.size.toLocaleString()} of ${groups.length.toLocaleString()} ticked`
    const foot = $('#dup-foot')
    if (!summary || !ids.length) {
      summary = false
      foot.innerHTML = `<button class="btn btn-ghost btn-sm" id="dup-cancel">Cancel</button>
        <button class="btn btn-danger btn-sm" id="dup-go" ${ids.length ? '' : 'disabled'}>Review trashing ${ids.length.toLocaleString()} file${ids.length !== 1 ? 's' : ''}…</button>`
      return
    }
    const byLib = new Map<string, number>()
    for (const t of ids) byLib.set(libName(t.library), (byLib.get(libName(t.library)) ?? 0) + 1)
    const fromKept = ids.filter(kf).length
    const goingOn = goingFrom(on)
    const gapGroups = [...on].filter(i => gapsWith(i, goingOn).length).length
    const bytes = ids.reduce((s, t) => s + (t.size ?? 0), 0)
    const warn = (n: number, text: string) => `<span class="${n ? 'dup-gap' : 'ma-dim'}">${n ? '⚠ ' : ''}${text}</span>`
    foot.innerHTML = `<div class="dup-summary">
        <div><b>${ids.length.toLocaleString()} file${ids.length !== 1 ? 's' : ''}</b> (${fmtSize(bytes) || '0 MB'}) to the trash, from ${[...byLib].map(([l, n]) => `${esc(l)} ${n.toLocaleString()}`).join(', ')}.</div>
        <div>${warn(fromKept, `${fromKept.toLocaleString()} from a kept-first library`)} · ${warn(gapGroups, `${gapGroups.toLocaleString()} group${gapGroups !== 1 ? 's' : ''} leave a gap in an album`)} · <span class="ma-dim">one History entry: undo puts them back until the trash is emptied</span></div>
      </div>
      <button class="btn btn-ghost btn-sm" id="dup-back">Back</button>
      <button class="btn btn-danger btn-sm" id="dup-apply">Move ${ids.length.toLocaleString()} to trash</button>`
  }
  const render = () => { goingAll = goingFrom(groups.keys()); renderRows(); renderFoot() }

  // Columns: drag a header onto another to move it; drag its edge to resize.
  const headRow = $('#dup-headrow')
  let dragging: string | null = null
  headRow.addEventListener('dragstart', (e) => {
    const th = (e.target as HTMLElement).closest<HTMLElement>('th[data-col]')
    if (!th) return
    dragging = th.dataset.col!
    e.dataTransfer!.effectAllowed = 'move'
    e.dataTransfer!.setData('text/plain', dragging)
    th.classList.add('col-dragging')
  })
  headRow.addEventListener('dragover', (e) => {
    const th = (e.target as HTMLElement).closest<HTMLElement>('th[data-col]')
    if (!dragging || !th || th.dataset.col === dragging) return
    e.preventDefault()
    const r = th.getBoundingClientRect()
    headRow.querySelectorAll('.col-drop-before, .col-drop-after').forEach(x => x.classList.remove('col-drop-before', 'col-drop-after'))
    th.classList.add(e.clientX > r.left + r.width / 2 ? 'col-drop-after' : 'col-drop-before')
  })
  headRow.addEventListener('drop', (e) => {
    const th = (e.target as HTMLElement).closest<HTMLElement>('th[data-col]')
    if (!dragging || !th || th.dataset.col === dragging) return
    e.preventDefault()
    const keys = layout.order.filter(k => k !== dragging)
    keys.splice(keys.indexOf(th.dataset.col!) + (th.classList.contains('col-drop-after') ? 1 : 0), 0, dragging)
    layout.order = keys
    saveLayout(layout)
    renderHead(); renderRows()
  })
  headRow.addEventListener('dragend', () => {
    dragging = null
    headRow.querySelectorAll('.col-dragging, .col-drop-before, .col-drop-after').forEach(x => x.classList.remove('col-dragging', 'col-drop-before', 'col-drop-after'))
  })
  headRow.addEventListener('mousedown', (e) => {
    const grip = e.target as HTMLElement
    if (!grip.classList.contains('col-resizer')) return
    e.preventDefault(); e.stopPropagation()
    const c = COLS.find(x => x.key === grip.parentElement!.dataset.col)!
    const startX = e.clientX, startW = width(c)
    document.body.classList.add('col-resizing')
    const move = (ev: MouseEvent) => { layout.widths[c.key] = Math.max(24, Math.round(startW + ev.clientX - startX)); renderHead() }
    const up = () => {
      document.removeEventListener('mousemove', move); document.removeEventListener('mouseup', up)
      document.body.classList.remove('col-resizing')
      saveLayout(layout)
    }
    document.addEventListener('mousemove', move); document.addEventListener('mouseup', up)
  })
  headRow.addEventListener('dblclick', (e) => {
    if (!(e.target as HTMLElement).classList.contains('col-resizer')) return
    layout.widths = {}
    saveLayout(layout)
    renderHead()
  })

  $('#dup-rows').addEventListener('change', (e) => {
    const el = e.target as HTMLInputElement
    if (el.dataset.group !== undefined) {
      const i = Number(el.dataset.group)
      if (el.checked) on.add(i); else on.delete(i)
    } else if (el.dataset.keep) {
      const [i, id] = el.dataset.keep.split(':').map(Number)
      keep[i] = id
    }
    summary = false
    render()
  })
  $('#dup-strong').addEventListener('click', (e) => {
    const b = e.currentTarget as HTMLElement
    b.setAttribute('aria-pressed', String(b.getAttribute('aria-pressed') !== 'true'))
  })
  $('#dup-tick').addEventListener('click', () => {
    const pct = Number($<HTMLInputElement>('#dup-tick-pct').value) || 95
    const strongOnly = $('#dup-strong').getAttribute('aria-pressed') === 'true'
    // Candidates, then drop any that leave a gap with the rest ticked, until
    // none does (dropping one can open a gap for another of the same album).
    const cand = new Set([...groups.keys()].filter(i => !on.has(i) && groups[i].likelihood >= pct &&
      (!strongOnly || strong(groups[i])) && losersOf(i).length > 0))
    const all = cand.size
    for (let changed = true; changed;) {
      changed = false
      const going = goingFrom([...on, ...cand])
      for (const i of [...cand]) if (gapsWith(i, going).length) { cand.delete(i); changed = true }
    }
    const added = cand.size, gapped = all - cand.size
    for (const i of cand) on.add(i)
    toast(`Ticked ${added.toLocaleString()} more group${added !== 1 ? 's' : ''}${gapped ? `; left ${gapped.toLocaleString()} that would leave a gap in an album` : ''}`, 'info')
    summary = false
    render()
  })
  $('#dup-none').addEventListener('click', () => { on.clear(); summary = false; render() })
  $('#dup-foot').addEventListener('click', async (e) => {
    const id = (e.target as HTMLElement).closest('button')?.id
    if (id === 'dup-cancel') close()
    else if (id === 'dup-go') { summary = true; renderFoot() }
    else if (id === 'dup-back') { summary = false; renderFoot() }
    else if (id === 'dup-apply') {
      const ids = losers().map(t => t.id)
      $<HTMLButtonElement>('#dup-apply').disabled = true
      try {
        const r = await api.library.deleteFiles(ids)
        toast(`Moved ${r.deleted.toLocaleString()} duplicate files to trash — undo from History`, 'success')
        close()
        await onDone()
      } catch (err) { toast(`Failed: ${errText(err)}`, 'error'); summary = false; render() }
    }
  })
  overlay.querySelector('#dup-fp')?.addEventListener('click', async (e) => {
    const b = e.target as HTMLButtonElement
    b.disabled = true
    try {
      const r = await api.library.fingerprintAll()
      if (r.job_id) window.dispatchEvent(new Event('tggr:job'))
      toast(r.job_id ? `Fingerprinting ${r.tracks.toLocaleString()} tracks — progress under Settings → Background` : 'Nothing left to fingerprint', 'info')
    } catch (err) { toast(`Failed: ${errText(err)}`, 'error'); b.disabled = false }
  })
  renderHead()
  render()
}
