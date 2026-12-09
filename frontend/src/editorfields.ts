// The details panel, set up by the user: which fields it shows (⚙ in its
// header), and the long blocks (comment, lyrics, MusicBrainz IDs) folded to
// one line with a mark when they hold something. Kept per browser.
import type { Track } from './api'
import { esc } from './util'

const FIELDS: { key: string; label: string }[] = [
  { key: 'cover', label: 'Cover' }, { key: 'spectrogram', label: 'Spectrogram' },
  { key: 'title', label: 'Title' }, { key: 'artist', label: 'Artist' }, { key: 'album', label: 'Album' },
  { key: 'album_artist', label: 'Album artist' }, { key: 'year', label: 'Year' },
  { key: 'track_number', label: 'Track #' }, { key: 'disc_number', label: 'Disc #' }, { key: 'bpm', label: 'BPM' },
  { key: 'genre', label: 'Genre' }, { key: 'composer', label: 'Composer' }, { key: 'label', label: 'Label' },
  { key: 'compilation', label: 'Compilation' }, { key: 'comment', label: 'Comment' }, { key: 'lyrics', label: 'Lyrics' },
  { key: 'mb_ids', label: 'MusicBrainz IDs' },
]
const HIDDEN_KEY = 'tggr_editor_hidden', OPEN_KEY = 'tggr_editor_open'

const MB_ROWS: { key: keyof Track; label: string; path: string }[] = [
  { key: 'mb_release_group_id', label: 'Release group', path: 'release-group' },
  { key: 'mb_album_id', label: 'Release', path: 'release' },
  { key: 'mb_album_artist_id', label: 'Album artist', path: 'artist' },
  { key: 'mb_track_id', label: 'Recording', path: 'recording' },
  { key: 'mb_release_track_id', label: 'Release track', path: 'track' },
  { key: 'mb_artist_id', label: 'Artist', path: 'artist' },
]

function load(key: string): Set<string> {
  try { return new Set(JSON.parse(localStorage.getItem(key) ?? '[]') as string[]) } catch { return new Set() }
}
function save(key: string, v: Set<string>) {
  try { localStorage.setItem(key, JSON.stringify([...v])) } catch { /* private window: this visit only */ }
}

let form: HTMLFormElement
const hidden = load(HIDDEN_KEY)
const open = load(OPEN_KEY)          // folded unless opened: the blocks are long

function apply() {
  for (const el of form.querySelectorAll<HTMLElement>('[data-fld]')) el.classList.toggle('fld-off', hidden.has(el.dataset.fld!))
  for (const row of form.querySelectorAll<HTMLElement>('.fld-row'))
    row.classList.toggle('fld-off', [...row.querySelectorAll<HTMLElement>('[data-fld]')].every(f => hidden.has(f.dataset.fld!)))
  for (const el of form.querySelectorAll<HTMLElement>('[data-fold]')) {
    const isOpen = open.has(el.dataset.fold!)
    el.classList.toggle('fld-folded', !isOpen)
    el.querySelector('.fld-fold-btn')!.setAttribute('aria-expanded', String(isOpen))
  }
}

function renderPicker(pop: HTMLElement) {
  pop.innerHTML = `<div class="editor-fields-title">Show in this panel</div><div class="editor-fields-list">${FIELDS.map(f =>
    `<button type="button" class="tog" data-pick="${f.key}" aria-pressed="${!hidden.has(f.key)}" title="${hidden.has(f.key) ? 'Hidden: click to show' : 'Shown: click to hide'}">${esc(f.label)}</button>`).join('')}</div>
    <div class="editor-fields-foot"><button type="button" class="btn btn-link btn-sm" data-pick-all>Show all</button></div>`
}

export function initEditorFields(tagForm: HTMLFormElement) {
  form = tagForm
  apply()
  form.addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest<HTMLElement>('.fld-fold-btn')
    if (!b) return
    e.preventDefault()
    const k = b.closest<HTMLElement>('[data-fold]')!.dataset.fold!
    if (!open.delete(k)) open.add(k)
    save(OPEN_KEY, open); apply()
  })
  form.addEventListener('input', (e) => {
    const el = e.target as HTMLTextAreaElement
    if (el.name === 'comment' || el.name === 'lyrics') setMark(el.name, el.value ? [el.value] : [''])
  })
  const btn = document.getElementById('editor-fields-btn')!, pop = document.getElementById('editor-fields')!
  btn.addEventListener('click', (e) => {
    e.stopPropagation()
    if (pop.hidden) renderPicker(pop)
    pop.hidden = !pop.hidden
  })
  pop.addEventListener('click', (e) => {
    e.stopPropagation()
    const t = e.target as HTMLElement
    const pick = t.closest<HTMLElement>('[data-pick]')
    if (pick) { const k = pick.dataset.pick!; if (!hidden.delete(k)) hidden.add(k) }
    else if (t.closest('[data-pick-all]')) hidden.clear()
    else return
    save(HIDDEN_KEY, hidden); apply(); renderPicker(pop)
  })
  document.addEventListener('click', () => { pop.hidden = true })
}

/** The mark on a folded block: ● set, ◐ differs by track, nothing when empty everywhere. */
function setMark(fold: string, vals: string[], tip?: string) {
  const mark = form.querySelector<HTMLElement>(`[data-fold="${fold}"] .fld-set`)
  if (!mark) return
  const set = vals.filter(v => v)
  const mixed = new Set(vals).size > 1
  mark.hidden = !set.length
  mark.textContent = mixed ? '◐' : '●'
  mark.title = tip ?? (mixed ? `Set on ${set.length} of ${vals.length} tracks, not all the same` : set[0]?.slice(0, 200) ?? '')
}

/** After the form is filled: the marks, and the MusicBrainz IDs (read-only, linked). */
export function markEditorFields(tracks: Track[]) {
  if (!form) return
  for (const f of ['comment', 'lyrics'] as const) setMark(f, tracks.map(t => t[f] ?? ''))
  const dl = form.querySelector<HTMLElement>('#editor-mbids')!
  let n = 0
  dl.innerHTML = MB_ROWS.map(r => {
    const vals = [...new Set(tracks.map(t => (t[r.key] as string | null) ?? ''))]
    if (vals.some(Boolean)) n++
    const val = vals.length > 1
      ? '<span class="fix-empty">differs by track</span>'
      : vals[0]
        ? `<a href="https://musicbrainz.org/${r.path}/${encodeURIComponent(vals[0])}" target="_blank" rel="noopener" title="${esc(vals[0])}">${esc(vals[0].slice(0, 8))}… ↗</a>`
        : '<span class="fix-empty">none</span>'
    return `<dt>${esc(r.label)}</dt><dd>${val}</dd>`
  }).join('')
  setMark('mb_ids', n ? ['x'] : [''], n ? `${n} of ${MB_ROWS.length} MusicBrainz IDs set` : '')
}
