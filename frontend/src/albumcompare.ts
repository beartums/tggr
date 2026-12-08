// Albums that share duplicate tracks, side by side: tracks present, how many
// have a copy in another album of the set, the MusicBrainz release's track
// count (looked up while the dialog is open, then cached), format, size and
// tag quality. One album per set is kept (suggested: a kept-first library,
// then complete, more tracks, lossless, bitrate). Review hands the kept
// albums' tracks to the duplicates dialog, which keeps those copies and
// trashes the rest after its own summary.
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
          <span class="ma-dim" id="ac-count"></span>
          <span class="ma-dim" id="ac-lookup"></span>
        </span>
        <button class="btn btn-ghost btn-icon fix-confirm-close" aria-label="Close">✕</button>
      </div>
      <div class="fix-confirm-body pr-body dup-body">
        <table class="dup-table ac-table" style="width:1256px">
          <colgroup><col style="width:40px"><col style="width:40px"><col style="width:24px"><col style="width:220px"><col style="width:150px"><col style="width:110px"><col style="width:260px"><col style="width:56px"><col style="width:60px"><col style="width:76px"><col style="width:150px"><col style="width:70px"></colgroup>
          <thead><tr><th title="Ticked: review trashing the other albums' copies"></th><th title="The album to keep">Keep</th><th></th><th>Album</th><th>Album artist</th><th>Library</th><th>Folder</th>
            <th class="dup-num" title="Tracks in this folder's album">Tracks</th>
            <th class="dup-num" title="Its tracks with a copy in another album of the set">Shared</th>
            <th class="dup-num" title="The MusicBrainz release's track count (✓ all there); dim: the highest track #, no release">Of</th>
            <th>Format</th><th class="dup-num">Size</th></tr></thead>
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
          ? `<td class="dup-g" rowspan="${albums.length}"><input type="checkbox" data-set="${i}" ${on.has(i) ? 'checked' : ''} title="Tick to review trashing the other albums' copies" />${whole(i) ? '<span class="ac-ok" title="The other albums are wholly duplicates of the kept one">●</span>' : ''}</td>`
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
          <td class="dup-num">${fmtSize(bytes)}</td></tr>`
      }).join('')
    }).join('')
    $('#ac-count').textContent = `${on.size.toLocaleString()} ticked`
    const keptIds = keptTracks()
    $('#ac-foot').innerHTML = `<button class="btn btn-ghost btn-sm" id="ac-cancel">Cancel</button>
      <button class="btn btn-danger btn-sm" id="ac-go" ${on.size ? '' : 'disabled'} title="Opens the duplicates dialog on these sets: the kept albums' copies kept, the others' shown for trashing">Review ${on.size.toLocaleString()} set${on.size !== 1 ? 's' : ''} (${keptIds.length.toLocaleString()} kept tracks)…</button>`
  }
  const keptTracks = () => [...on].flatMap(i => sets[i].albums.find(a => a.key === keep[i])!.tracks.map(t => t.id))

  $('#ac-rows').addEventListener('change', (e) => {
    const el = e.target as HTMLInputElement
    if (el.dataset.set !== undefined) {
      const i = Number(el.dataset.set)
      if (el.checked) on.add(i); else on.delete(i)
    } else if (el.dataset.keep !== undefined) {
      const i = Number(el.dataset.keep)
      keep[i] = el.value; touched.add(i)
    }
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
  $('#ac-foot').addEventListener('click', (e) => {
    const id = (e.target as HTMLElement).closest('button')?.id
    if (id === 'ac-cancel') close()
    else if (id === 'ac-go') {
      const ids = keptTracks()
      close()
      void openDuplicates(onDone, undefined, ids)
    }
  })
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
