// Duplicate tracks, reviewed: each group with its suggested keeper picked
// (core/duplicates.py: keep-first libraries, then the fuller album, then
// quality). Nothing starts ticked: tick groups by likelihood or evidence, or
// one by one; groups whose trashing would leave a gap in an album are never
// ticked in bulk. Apply shows a summary first, then moves the other copies'
// files to the trash, one History entry, undoable. Sound matching needs
// fingerprints, started from here.
import { api, DuplicateGroup, DuplicateTrack } from './api'
import { toast } from './toast'
import { esc, fmtBitrate, fmtDuration, fmtSampleRate } from './util'
import { errText, shortPath } from './staged'
import { KIND_LABEL } from './columns'

const fmtSize = (b: number | null) => b ? `${(b / 1048576).toFixed(1)} MB` : ''
const evidenceText = (e: Record<string, number>) => 'Evidence: ' + (Object.entries(e).map(([k, v]) => `${KIND_LABEL[k] ?? k} ${v}%`).join(', ') || 'none')
const libName = (p: string | null) => p ? p.split('/').filter(Boolean).pop() ?? p : '—'
const STRONG = ['musicbrainz', 'sound']

/** focus: open on just the group holding this track (a list row's ⧉). */
export async function openDuplicates(onDone: () => Promise<void>, focus?: number) {
  let groups: DuplicateGroup[], total: number, minPct: number, keepLibs: string[]
  let fp: { tracks: number; fingerprinted: number; available: boolean }
  try {
    [{ groups, total, min_likelihood: minPct, keep_libraries: keepLibs }, fp] =
      await Promise.all([api.library.duplicates(), api.library.fingerprints()])
  } catch (e) { toast(`Failed: ${errText(e)}`, 'error'); return }
  if (focus != null) {
    groups = groups.filter(g => g.tracks.some(t => t.id === focus))
    total = groups.length
  }
  if (!groups.length) { toast('No duplicates found', 'info'); return }

  const keep = groups.map(g => g.tracks.find(t => !t.read_only)?.id ?? g.tracks[0].id)
  // Ticked group indexes. Only a ⧉-opened single group starts ticked.
  const on = new Set<number>(focus != null ? [0] : [])
  const keepFirst = new Set(keepLibs)
  let summary = false
  const overlay = document.createElement('div')
  overlay.className = 'fix-confirm-overlay'
  const fpLine = !fp.available ? 'Sound matching needs fpcalc.'
    : fp.fingerprinted < fp.tracks
      ? `Sound matching: ${fp.fingerprinted.toLocaleString()} of ${fp.tracks.toLocaleString()} tracks fingerprinted. <button type="button" class="btn btn-link btn-sm" id="dup-fp">Fingerprint the rest</button> <span class="ma-dim">(background; reopen this when it's done)</span>`
      : 'Sound matching: every track is fingerprinted.'
  const keepLine = keepLibs.length
    ? `Copies in ${keepLibs.map(l => `<b>${esc(libName(l))}</b>`).join(', ')} are kept first (the view's ⚙)`
    : 'No library is kept first (set that in the view\'s ⚙)'
  overlay.innerHTML = `
    <div class="fix-confirm-modal pr-modal" role="dialog" aria-label="Duplicate tracks">
      <div class="fix-confirm-header">
        <span class="fix-confirm-title">Duplicate tracks · ${total.toLocaleString()} group${total !== 1 ? 's' : ''}${groups.length < total ? ` (first ${groups.length})` : ''}</span>
        <button class="btn btn-ghost btn-icon fix-confirm-close" aria-label="Close">✕</button>
      </div>
      <div class="pr-controls dup-controls">
        <div class="ma-dim">Copies at least ${minPct}% likely to be the same recording (the view's ⚙). ${keepLine}; then the copy in the fuller album, then lossless, bitrate, sample rate, size. The others' files go to the trash: undo from History.</div>
        <div class="ma-dim">${fpLine}</div>
        <div class="dup-pick">
          <button type="button" class="btn btn-ghost btn-sm" id="dup-tick" title="Tick every group at least this likely, except ones that would leave a gap in an album or hold only read-only copies">Tick groups ≥</button>
          <input type="number" id="dup-tick-pct" min="1" max="99" value="${Math.max(95, minPct)}" style="width:4em" /><span>%</span>
          <button type="button" class="tog" id="dup-strong" aria-pressed="false" title="Only groups matched by MusicBrainz recording or by sound, not by tags alone">Sound / MusicBrainz only</button>
          <button type="button" class="btn btn-ghost btn-sm" id="dup-none">Untick all</button>
          <span class="ma-dim" id="dup-count"></span>
        </div>
      </div>
      <div class="fix-confirm-body pr-body">
        <table class="pr-table dup-table"><thead><tr><th class="pr-check"></th><th>Keep</th><th>Track</th><th>Library</th><th>Folder</th><th>Format</th><th>Length</th><th>Size</th><th title="How likely it's the same recording as its closest copy">Likely</th></tr></thead>
          <tbody id="dup-rows"></tbody></table>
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
    $('#dup-rows').innerHTML = groups.map((g, i) => {
      const off = !on.has(i)
      const head = g.tracks[0]
      const gap = gapsWith(i, off ? goingAll : goingOn)
      const gapNote = gap.length
        ? ` · <span class="dup-gap" title="Trashing ${gap.length === 1 ? 'this copy' : 'these copies'} leaves the rest of ${esc(gap[0].album ?? 'its album')} behind in ${esc(shortPath(gap[0].directory))}. Pick another keeper, or tick it by hand if that's fine.">⚠ leaves a gap in ${esc(gap[0].album ?? 'an album')}</span>`
        : ''
      return `<tr class="pr-folder${off ? ' pr-excluded' : ''}"><td class="pr-check"><input type="checkbox" data-group="${i}" ${off ? '' : 'checked'} title="Tick to trash this group's other copies" /></td>
          <td colspan="8">${esc(head.title ?? '')} <span class="ma-dim">· ${esc(head.artist ?? '')} · ${g.tracks.length} copies · <span class="dup-pct" title="How likely its closest pair is the same recording">${g.likelihood}% likely</span></span>${gapNote}</td></tr>
        ${g.tracks.map(t => {
          const kept = t.id === keep[i]
          const fate = off || kept || t.read_only ? '' : ' dup-loser'
          const kf = t.library != null && keepFirst.has(t.library)
          return `<tr class="dup-row${fate}">
            <td></td>
            <td><input type="radio" name="dup-${i}" data-keep="${i}:${t.id}" ${kept ? 'checked' : ''} /></td>
            <td>${esc(t.title ?? '')} <span class="ma-dim">· ${esc(t.album ?? '')}</span>${t.read_only ? ' <span class="ma-dim">🔒 read-only</span>' : ''}</td>
            <td class="${kf ? 'dup-keeplib' : ''}" title="${esc(t.library ?? 'Not under a library root')}${kf ? ' (kept first)' : ''}">${esc(libName(t.library))}</td>
            <td class="dup-path" title="${esc(t.path)}">${esc(shortPath(t.directory))}</td>
            <td>${esc(t.format.toUpperCase())} ${fmtBitrate(t.bitrate)} ${t.sample_rate ? `<span class="ma-dim">${fmtSampleRate(t.sample_rate)}</span>` : ''}</td>
            <td>${fmtDuration(t.duration)}</td><td>${fmtSize(t.size)}</td>
            <td class="dup-pct" title="${esc(evidenceText(t.evidence))}">${t.likelihood ?? ''}${t.likelihood != null ? '%' : ''}</td></tr>`
        }).join('')}`
    }).join('')
  }

  const renderFoot = () => {
    const ids = losers()
    $('#dup-count').textContent = `${on.size.toLocaleString()} of ${groups.length.toLocaleString()} groups ticked`
    const foot = $('#dup-foot')
    if (!summary || !ids.length) {
      summary = false
      foot.innerHTML = `<button class="btn btn-ghost" id="dup-cancel">Cancel</button>
        <button class="btn btn-danger" id="dup-go" ${ids.length ? '' : 'disabled'}>Review trashing ${ids.length.toLocaleString()} file${ids.length !== 1 ? 's' : ''}…</button>`
      return
    }
    const byLib = new Map<string, number>()
    for (const t of ids) byLib.set(libName(t.library), (byLib.get(libName(t.library)) ?? 0) + 1)
    const fromKept = ids.filter(t => t.library != null && keepFirst.has(t.library)).length
    const goingOn = goingFrom(on)
    const gapGroups = [...on].filter(i => gapsWith(i, goingOn).length).length
    const bytes = ids.reduce((s, t) => s + (t.size ?? 0), 0)
    const warn = (n: number, text: string) => `<span class="${n ? 'dup-gap' : 'ma-dim'}">${n ? '⚠ ' : ''}${text}</span>`
    foot.innerHTML = `<div class="dup-summary">
        <div><b>${ids.length.toLocaleString()} file${ids.length !== 1 ? 's' : ''}</b> (${fmtSize(bytes) || '0 MB'}) to the trash, from ${[...byLib].map(([l, n]) => `${esc(l)} ${n.toLocaleString()}`).join(', ')}.</div>
        <div>${warn(fromKept, `${fromKept.toLocaleString()} from a kept-first library`)} · ${warn(gapGroups, `${gapGroups.toLocaleString()} group${gapGroups !== 1 ? 's' : ''} leave a gap in an album`)} · <span class="ma-dim">one History entry: undo puts them back until the trash is emptied</span></div>
      </div>
      <button class="btn btn-ghost" id="dup-back">Back</button>
      <button class="btn btn-danger" id="dup-apply">Move ${ids.length.toLocaleString()} to trash</button>`
  }
  const render = () => { goingAll = goingFrom(groups.keys()); renderRows(); renderFoot() }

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
  render()
}
