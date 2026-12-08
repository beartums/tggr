// Albums that share duplicate tracks, side by side: tracks present, how many
// have a copy in another album of the set, the MusicBrainz release's track
// count (looked up while the dialog is open, then cached), format, size and
// tag quality. One album per set is kept (suggested: a kept-first library,
// then complete, more tracks, lossless, bitrate). Review hands the kept
// albums' tracks to the duplicates dialog, which keeps those copies and
// trashes the rest after its own summary. Replace trashes the other albums'
// folders whole (tracks, covers, everything; one History entry), then can
// move the kept album into a replaced album's library. Keep both marks a
// set's folders as not duplicates (reset: the Duplicate tracks ⚙).
import { api, DuplicateAlbum, Track } from './api'
import { toast } from './toast'
import { esc, fmtBitrate } from './util'
import { errText, shortPath } from './staged'
import { albumQuality, qualityCounts } from './quality'
import { openDuplicates } from './duplicates'

const LOSSLESS = new Set(['flac', 'alac', 'wav', 'aiff', 'aif', 'ape', 'wv'])
const libName = (p: string | null) => p ? p.split('/').filter(Boolean).pop() ?? p : '—'
const fmtSize = (b: number) => b >= 1073741824 ? `${(b / 1073741824).toFixed(1)} GB` : `${Math.round(b / 1048576)} MB`

function formatOf(ts: Track[]): { text: string; title: string } {
  const by = new Map<string, Track[]>()
  for (const t of ts) { const f = t.format.toUpperCase(); by.set(f, [...(by.get(f) ?? []), t]) }
  const parts = [...by].sort((a, b) => b[1].length - a[1].length).map(([f, xs]) => {
    const rates = xs.map(t => t.bitrate ?? 0).filter(Boolean)
    const lo = Math.min(...rates), hi = Math.max(...rates)
    const rate = !rates.length || LOSSLESS.has(f.toLowerCase()) ? '' : lo === hi ? ` ${fmtBitrate(lo)}` : ` ${Math.round(lo / 1000)}–${fmtBitrate(hi)}`
    return { text: `${f}${rate}`, n: xs.length }
  })
  return { text: parts.map(p => p.text).join(' + '), title: parts.map(p => `${p.n} × ${p.text}`).join(', ') }
}

export async function openAlbumCompare(onDone: () => Promise<void>) {
  let sets: { albums: DuplicateAlbum[] }[], keepLibs: string[]
  try { ({ sets, keep_libraries: keepLibs } = await api.library.duplicateAlbums()) }
  catch (e) { toast(`Failed: ${errText(e)}`, 'error'); return }
  if (!sets.length) { toast('No albums share duplicate tracks', 'info'); return }

  const keepFirst = new Set(keepLibs)
  const complete = (a: DuplicateAlbum) => a.release_tracks != null && a.tracks.length >= a.release_tracks
  const rank = (a: DuplicateAlbum) => {
    const pos = keepLibs.indexOf(a.library ?? '')
    const lossless = a.tracks.filter(t => LOSSLESS.has(t.format.toLowerCase())).length / a.tracks.length
    const rate = a.tracks.reduce((s, t) => s + (t.bitrate ?? 0), 0) / a.tracks.length
    return [pos < 0 ? -keepLibs.length : -pos, complete(a) ? 1 : 0, a.tracks.length, lossless, rate]
  }
  const better = (a: DuplicateAlbum, b: DuplicateAlbum) => {
    const x = rank(a), y = rank(b)
    for (let i = 0; i < x.length; i++) if (x[i] !== y[i]) return y[i] - x[i]
    return 0
  }
  const suggest = (i: number) => [...sets[i].albums].sort(better)[0].key
  const keep = sets.map((_, i) => suggest(i))
  const touched = new Set<number>()           // keeper picked by hand: lookups don't move it
  const on = new Set<number>()
  let fullOnly = false
  const moveTo: (string | null)[] = sets.map(() => null)   // per set: library to move the kept album into
  let arrange: 'keep' | 'layout' = 'keep'
  let mode: 'list' | 'replace' = 'list'
  let preview: { tracks: number; other: number; bytes: number } | null = null
  const keptOf = (i: number) => sets[i].albums.find(a => a.key === keep[i])!
  const othersOf = (i: number) => sets[i].albums.filter(a => a.key !== keep[i])
  /** Libraries the kept album could move into: the replaced albums', not its own. */
  const targets = (i: number) => [...new Set(othersOf(i).map(a => a.library).filter((l): l is string => !!l && l !== keptOf(i).library))]
  const under = (d: string, root: string) => d === root || d.startsWith(root + '/')
  /** Why a set can't be replaced: trashing a folder would take the kept album, or a read-only copy. */
  const blocked = (i: number): string | null => {
    const k = keptOf(i).directory
    if (othersOf(i).some(a => under(k, a.directory))) return 'The kept album is in (or under) a folder Replace would trash'
    if (othersOf(i).some(a => a.tracks.some(t => t.read_only))) return 'A replaced album is read-only'
    return null
  }
  // A set where every album but the kept one is wholly shared: trashing
  // leaves nothing of those albums behind.
  const whole = (i: number) => sets[i].albums.every(a => a.key === keep[i] || a.shared.length === a.tracks.length)

  const overlay = document.createElement('div')
  overlay.className = 'fix-confirm-overlay'
  overlay.innerHTML = `
    <div class="fix-confirm-modal pr-modal dup-modal" role="dialog" aria-label="Compare duplicate albums">
      <div class="fix-confirm-header dup-head">
        <span class="fix-confirm-title">Albums sharing duplicates · ${sets.length.toLocaleString()} set${sets.length !== 1 ? 's' : ''}</span>
        <span class="dup-about" tabindex="0" aria-label="About" title="Each set is albums (a folder + album name) sharing duplicate tracks. Shared: its tracks with a copy in another album of the set. Of: the MusicBrainz release's track count (looked up while this is open), else the highest track #. Kept: ${keepLibs.length ? `a kept-first library (${esc(keepLibs.map(libName).join(', '))}), then ` : ''}the complete album, more tracks, lossless, bitrate. Review opens the duplicates dialog on the kept albums' tracks: those copies are kept and the other albums' copies trashed after a summary. Tracks only one album has stay.">ⓘ</span>
        <span class="dup-pick">
          <button type="button" class="btn btn-ghost btn-sm" id="ac-whole" title="Tick every set where the other albums are wholly duplicates of the kept one: nothing of them is left behind">Tick whole duplicates</button>
          <button type="button" class="tog" id="ac-full" aria-pressed="false" title="Show only sets where the other albums are wholly duplicates of the kept one">Whole only</button>
          <button type="button" class="btn btn-ghost btn-sm" id="ac-none">Untick all</button>
          <button type="button" class="btn btn-ghost btn-sm" id="ac-moveall" title="Replace: move every ticked set's kept album into the replaced album's library (press a set's → to change it)">Move ticked → replaced library</button>
          <span class="ma-dim" id="ac-count"></span>
          <span class="ma-dim" id="ac-lookup"></span>
        </span>
        <button class="btn btn-ghost btn-icon fix-confirm-close" aria-label="Close">✕</button>
      </div>
      <div class="fix-confirm-body pr-body dup-body">
        <table class="dup-table ac-table" style="width:1376px">
          <colgroup><col style="width:40px"><col style="width:40px"><col style="width:24px"><col style="width:220px"><col style="width:150px"><col style="width:110px"><col style="width:260px"><col style="width:56px"><col style="width:60px"><col style="width:76px"><col style="width:150px"><col style="width:70px"><col style="width:120px"></colgroup>
          <thead><tr><th title="Ticked: review trashing the other albums' copies"></th><th title="The album to keep">Keep</th><th></th><th>Album</th><th>Album artist</th><th>Library</th><th>Folder</th>
            <th class="dup-num" title="Tracks in this folder's album">Tracks</th>
            <th class="dup-num" title="Its tracks with a copy in another album of the set">Shared</th>
            <th class="dup-num" title="The MusicBrainz release's track count (✓ all there); dim: the highest track #, no release">Of</th>
            <th>Format</th><th class="dup-num">Size</th><th title="Replace: then move the kept album into this library (press to choose)">Move to</th></tr></thead>
          <tbody id="ac-rows"></tbody>
        </table>
      </div>
      <div class="fix-confirm-footer" id="ac-foot"></div>
    </div>`
  document.body.appendChild(overlay)
  const $ = <T extends HTMLElement>(sel: string) => overlay.querySelector<T>(sel)!
  let closed = false
  const close = () => { closed = true; overlay.remove(); document.removeEventListener('keydown', onKey) }
  const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
  document.addEventListener('keydown', onKey)
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })
  $('.fix-confirm-close').addEventListener('click', close)

  const ofCell = (a: DuplicateAlbum) => {
    const discs = a.discs > 1 ? ` · ${a.discs} discs` : ''
    if (a.release_tracks != null) {
      const ok = a.tracks.length >= a.release_tracks
      return `<td class="dup-num" title="MusicBrainz release: ${a.release_tracks} tracks${discs}${ok ? ' — all here' : ` — ${a.release_tracks - a.tracks.length} missing`}">${a.release_tracks}${ok ? ' <span class="ac-ok">✓</span>' : ''}</td>`
    }
    const why = a.mb_album_id ? 'MusicBrainz release not looked up yet' : 'No MusicBrainz release'
    return `<td class="dup-num ma-dim" title="${why}; highest track # ${a.highest_track ?? 'unknown'}${discs}">${a.highest_track ? `#${a.highest_track}` : ''}</td>`
  }

  const renderRows = () => {
    const shown = [...sets.keys()].filter(i => !fullOnly || whole(i))
    $('#ac-rows').innerHTML = shown.map((i, band) => {
      const s = sets[i]
      const albums = [...s.albums].sort((a, b) => a.key === keep[i] ? -1 : b.key === keep[i] ? 1 : better(a, b))
      return albums.map((a, n) => {
        const kept = a.key === keep[i]
        const q = albumQuality(qualityCounts(a.tracks), a.tracks.length)
        const f = formatOf(a.tracks)
        const bytes = a.tracks.reduce((x, t) => x + (t.size ?? 0), 0)
        const lead = n === 0
          ? `<td class="dup-g" rowspan="${albums.length}"><input type="checkbox" data-set="${i}" ${on.has(i) ? 'checked' : ''} title="Tick to review trashing the other albums' copies" />${whole(i) ? '<span class="ac-ok" title="The other albums are wholly duplicates of the kept one">●</span>' : ''}${blocked(i) ? `<span class="dup-gap" title="${esc(blocked(i)!)}: Replace skips this set">⚠</span>` : ''}</td>`
          : ''
        const lib = libName(a.library)
        return `<tr class="dup-row${kept ? '' : ' ac-other'}${n === 0 ? ' dup-first' : ''}${band % 2 ? ' dup-alt' : ''}${on.has(i) ? '' : ' dup-off'}">${lead}
          <td class="dup-k"><input type="radio" name="ac-${i}" data-keep="${i}" value="${esc(a.key)}" ${kept ? 'checked' : ''} title="Keep this album" /></td>
          <td class="dup-q" title="${esc(q.title)}"><span class="quality-dot quality-dot-${q.rating}"></span></td>
          <td title="${esc(a.album ?? '')}">${esc(a.album ?? '')}</td>
          <td title="${esc(a.album_artist ?? '')}">${esc(a.album_artist ?? '')}</td>
          <td class="${a.library && keepFirst.has(a.library) ? 'dup-keeplib' : ''}" title="${esc(a.library ?? 'Not under a library root')}">${esc(lib)}</td>
          <td class="dup-path" title="${esc(a.directory)}">${esc(shortPath(a.directory))}</td>
          <td class="dup-num">${a.tracks.length}</td>
          <td class="dup-num" title="${a.shared.length === a.tracks.length ? 'Every track has a copy in another album here' : `${a.tracks.length - a.shared.length} only in this album`}">${a.shared.length === a.tracks.length ? '<b>all</b>' : a.shared.length}</td>
          ${ofCell(a)}
          <td title="${esc(f.title)}">${esc(f.text)}</td>
          <td class="dup-num">${fmtSize(bytes)}</td>
          <td>${kept ? targets(i).map(l => `<button type="button" class="tog ac-move" data-move="${i}" data-lib="${esc(l)}" aria-pressed="${moveTo[i] === l}" title="Replace: then move this album into ${esc(l)}">→ ${esc(libName(l))}</button>`).join(' ') : ''}</td></tr>`
      }).join('')
    }).join('')
    $('#ac-count').textContent = `${on.size.toLocaleString()} ticked`
    renderFoot()
  }
  const replaceable = () => [...on].filter(i => !blocked(i))
  const trashIds = (sel: number[]) => [...new Set(sel.flatMap(i => othersOf(i).flatMap(a => a.folder_tracks)))]
  const renderFoot = () => {
    const n = on.size, ss = n !== 1 ? 's' : ''
    if (mode === 'list' || !n) {
      mode = 'list'
      const bad = [...on].filter(i => blocked(i)).length
      $('#ac-foot').innerHTML = `<button class="btn btn-ghost btn-sm" id="ac-cancel">Cancel</button>
        <button class="btn btn-ghost btn-sm" id="ac-both" ${n ? '' : 'disabled'} title="Keep every album in these sets: they stop counting as duplicates (undo: the Duplicate tracks ⚙ → Kept as both)">Keep both · ${n}</button>
        <button class="btn btn-ghost btn-sm" id="ac-go" ${n ? '' : 'disabled'} title="Opens the duplicates dialog on these sets: the kept albums' copies kept, the others' shown for trashing track by track">Review tracks · ${n}…</button>
        <button class="btn btn-danger btn-sm" id="ac-replace" ${n - bad ? '' : 'disabled'} title="Trash the other albums' folders whole (tracks, covers, everything), then move kept albums where chosen. Shows a summary first${bad ? `; ${bad} ticked set${bad !== 1 ? 's' : ''} can't be (hover their ⚠)` : ''}">Replace · ${n - bad}…</button>`
      return
    }
    const sel = replaceable()
    const folders = new Set(sel.flatMap(i => othersOf(i).map(a => a.directory)))
    const ids = trashIds(sel)
    const unique = sel.reduce((x, i) => x + othersOf(i).reduce((y, a) => y + a.tracks.length - a.shared.length, 0), 0)
    const foreign = sel.reduce((x, i) => x + othersOf(i).reduce((y, a) => y + a.folder_tracks.length - a.tracks.length, 0), 0)
    const kf = sel.filter(i => othersOf(i).some(a => a.library && keepFirst.has(a.library))).length
    const moves = new Map<string, number>()
    for (const i of sel) if (moveTo[i]) moves.set(moveTo[i]!, (moves.get(moveTo[i]!) ?? 0) + 1)
    const warn = (c: number, text: string) => `<span class="${c ? 'dup-gap' : 'ma-dim'}">${c ? '⚠ ' : ''}${text}</span>`
    $('#ac-foot').innerHTML = `<div class="dup-summary">
        <div><b>${folders.size.toLocaleString()} folder${folders.size !== 1 ? 's' : ''}</b> to the trash whole: ${ids.length.toLocaleString()} tracks${preview ? `, ${preview.other.toLocaleString()} other files` : ', other files: counting…'} (${sel.length} set${sel.length !== 1 ? 's' : ''}).
          ${moves.size ? `Then move kept albums: ${[...moves].map(([l, c]) => `${c} → ${esc(libName(l))}`).join(', ')}, arranged
          <button type="button" class="tog" data-arrange="keep" aria-pressed="${arrange === 'keep'}" title="Same folders under the new library">as now</button>
          <button type="button" class="tog" data-arrange="layout" aria-pressed="${arrange === 'layout'}" title="Where the new library's layout puts them">by its layout</button>.` : '<span class="ma-dim">Kept albums stay where they are.</span>'}</div>
        <div>${warn(unique, `${unique.toLocaleString()} track${unique !== 1 ? 's' : ''} only in the replaced albums`)} · ${warn(foreign, `${foreign.toLocaleString()} track${foreign !== 1 ? 's' : ''} of other albums in those folders`)} · ${warn(kf, `${kf} from a kept-first library`)} · <span class="ma-dim">one History entry: undo puts them back until the trash is emptied</span></div>
      </div>
      <button class="btn btn-ghost btn-sm" id="ac-back">Back</button>
      <button class="btn btn-danger btn-sm" id="ac-apply">Replace ${sel.length} album${sel.length !== 1 ? 's' : ''}</button>`
  }
  const keptTracks = () => [...on].flatMap(i => keptOf(i).tracks.map(t => t.id))

  $('#ac-rows').addEventListener('change', (e) => {
    const el = e.target as HTMLInputElement
    if (el.dataset.set !== undefined) {
      const i = Number(el.dataset.set)
      if (el.checked) on.add(i); else on.delete(i)
    } else if (el.dataset.keep !== undefined) {
      const i = Number(el.dataset.keep)
      keep[i] = el.value; touched.add(i)
      if (moveTo[i] && !targets(i).includes(moveTo[i]!)) moveTo[i] = null
    }
    mode = 'list'
    renderRows()
  })
  $('#ac-whole').addEventListener('click', () => {
    const before = on.size
    sets.forEach((_, i) => { if (whole(i)) on.add(i) })
    toast(`Ticked ${(on.size - before).toLocaleString()} more set${on.size - before !== 1 ? 's' : ''}`, 'info')
    renderRows()
  })
  $('#ac-full').addEventListener('click', (e) => {
    fullOnly = !fullOnly
    ;(e.currentTarget as HTMLElement).setAttribute('aria-pressed', String(fullOnly))
    renderRows()
  })
  $('#ac-none').addEventListener('click', () => { on.clear(); renderRows() })
  $('#ac-rows').addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest<HTMLElement>('[data-move]')
    if (!b) return
    const i = Number(b.dataset.move)
    moveTo[i] = moveTo[i] === b.dataset.lib ? null : b.dataset.lib!
    renderRows()
  })
  $('#ac-moveall').addEventListener('click', () => {
    let c = 0
    for (const i of on) { const t = targets(i); if (t.length && !moveTo[i]) { moveTo[i] = t[0]; c++ } }
    toast(c ? `${c} kept album${c !== 1 ? 's' : ''} set to move into the replaced album's library` : 'No ticked set has another library to move into', 'info')
    renderRows()
  })
  $('#ac-foot').addEventListener('click', (e) => {
    const id = (e.target as HTMLElement).closest('button')?.id
    const arr = (e.target as HTMLElement).closest<HTMLElement>('[data-arrange]')
    if (arr) { arrange = arr.dataset.arrange as 'keep' | 'layout'; renderFoot(); return }
    if (id === 'ac-cancel') close()
    else if (id === 'ac-back') { mode = 'list'; renderFoot() }
    else if (id === 'ac-replace') {
      mode = 'replace'; preview = null; renderFoot()
      const ids = trashIds(replaceable())
      api.library.deletePreview(ids).then(r => {
        if (mode !== 'replace') return
        preview = { tracks: r.tracks, other: r.folders.reduce((x, f) => x + f.files, 0), bytes: 0 }
        renderFoot()
      }).catch(err => toast(`Failed: ${errText(err)}`, 'error'))
    } else if (id === 'ac-apply') void replace()
    else if (id === 'ac-both') void keepBoth()
    else if (id === 'ac-go') {
      const ids = keptTracks()
      close()
      void openDuplicates(onDone, undefined, ids)
    }
  })
  const replace = async () => {
    const sel = replaceable()
    const ids = trashIds(sel)
    const folders: Record<string, { files: boolean; folder: boolean }> = {}
    for (const i of sel) for (const a of othersOf(i)) folders[a.directory] = { files: true, folder: true }
    $<HTMLButtonElement>('#ac-apply').disabled = true
    let r: { deleted: number; other_files: number; folders_removed: number }
    try { r = await api.library.deleteWith(ids, folders) }
    catch (err) { toast(`Failed: ${errText(err)}`, 'error'); mode = 'list'; renderFoot(); return }
    toast(`Replaced ${sel.length} album${sel.length !== 1 ? 's' : ''}: ${r.deleted.toLocaleString()} tracks and ${r.other_files.toLocaleString()} other files to the trash, ${r.folders_removed} folders removed — undo from History`, 'success')
    // Then the moves, one call per library.
    const byLib = new Map<string, number[]>()
    for (const i of sel) if (moveTo[i]) byLib.set(moveTo[i]!, [...(byLib.get(moveTo[i]!) ?? []), i])
    for (const [lib, is] of byLib) {
      const tids = is.flatMap(i => keptOf(i).tracks.map(t => t.id))
      const bring = Object.fromEntries(is.map(i => [keptOf(i).directory, true]))
      try {
        const m = await api.tags.refile(tids, bring, { library: lib, arrange })
        toast(m.staged ? `Move of ${is.length} album${is.length !== 1 ? 's' : ''} into ${libName(lib)} staged — review it under Staged`
          : `Moved ${m.moved.toLocaleString()} tracks into ${libName(lib)}${m.errors.length ? ` (${m.errors.length} errors)` : ''}`, m.errors.length ? 'error' : 'success')
      } catch (err) { toast(`Moving into ${libName(lib)} failed: ${errText(err)}`, 'error') }
    }
    close()
    await onDone()
  }
  const keepBoth = async () => {
    const sel = [...on]
    let done = 0
    for (const i of sel) {
      const dirs = [...new Set(sets[i].albums.map(a => a.directory))]
      if (dirs.length < 2) continue
      try { await api.library.keepBoth(dirs); done++ } catch (err) { toast(`Failed: ${errText(err)}`, 'error'); break }
    }
    toast(`Kept ${done} set${done !== 1 ? 's' : ''} as both — they won't show as duplicates (reset: Duplicate tracks ⚙)`, 'success')
    const gone = new Set(sel)
    const keepIdx = [...sets.keys()].filter(i => !gone.has(i))
    sets = keepIdx.map(i => sets[i]); const k2 = keepIdx.map(i => keep[i]), m2 = keepIdx.map(i => moveTo[i])
    keep.splice(0, keep.length, ...k2); moveTo.splice(0, moveTo.length, ...m2)
    touched.clear(); on.clear(); mode = 'list'
    renderRows()
    await onDone()
  }
  renderRows()

  // Release track counts not cached yet, ten a call (MusicBrainz allows ~1 a second).
  const todo = [...new Set(sets.flatMap(s => s.albums).filter(a => a.mb_album_id && a.release_tracks == null).map(a => a.mb_album_id!))]
  const note = $('#ac-lookup')
  for (let n = 0; n < todo.length && !closed; n += 10) {
    note.textContent = `Looking up release track counts: ${n} of ${todo.length}…`
    note.title = 'From MusicBrainz, once per release, then cached'
    let got: Record<string, number | null>
    try { got = await api.library.releaseSizes(todo.slice(n, n + 10)) }
    catch (e) { note.textContent = `Release lookup failed: ${errText(e)}`; break }
    if (closed) return
    for (const s of sets) for (const a of s.albums) if (a.mb_album_id && a.mb_album_id in got) a.release_tracks = got[a.mb_album_id]
    sets.forEach((_, i) => { if (!touched.has(i)) keep[i] = suggest(i) })
    renderRows()
  }
  if (!closed && todo.length && note.textContent?.startsWith('Looking')) note.textContent = ''
}
