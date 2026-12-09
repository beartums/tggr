// Fill album tags: within each folder of the selection, copy album-level tags
// from the tracks that have them to the tracks where they are empty (never
// overwrites). A row per folder and tag: click the tag name to leave it out;
// when the tracks disagree, click the value to use. Cover art fills tracks
// with none. Stage = one step.
// Backend: /api/tags/fill-album.
import { api, FillRow } from './api'
import { esc } from './util'
import { state } from './state'
import { editToast, errText, shortPath } from './staged'

const coverUrl = (id: number) => `/api/covers/${id}${state.coverBust ? '?v=' + state.coverBust : ''}`

const LABEL: Record<string, string> = {
  album: 'Album', album_artist: 'Album artist', year: 'Year', genre: 'Genre', label: 'Label',
  compilation: 'Compilation', mb_album_id: 'MB album ID', mb_album_artist_id: 'MB album artist ID',
  mb_release_group_id: 'MB release group ID', cover: 'Cover',
}

export function openFillAlbum(ids: number[], onDone: () => Promise<void>) {
  const overlay = document.createElement('div')
  overlay.className = 'fix-confirm-overlay'
  overlay.innerHTML = `
    <div class="fix-confirm-modal pr-modal" role="dialog" aria-label="Fill album tags">
      <div class="fix-confirm-header">
        <span class="fix-confirm-title">Fill album tags · ${ids.length.toLocaleString()} tracks</span>
        <button class="btn btn-ghost btn-icon fix-confirm-close" aria-label="Close">✕</button>
      </div>
      <div class="pr-summary" id="fa-summary">Looking…</div>
      <div class="fix-confirm-body pr-body" id="fa-rows"></div>
      <div id="fa-error" class="review-error" hidden></div>
      <div class="fix-confirm-footer">
        <button class="btn btn-ghost" id="fa-cancel">Cancel</button>
        <button class="btn btn-primary" id="fa-apply" disabled>Stage</button>
      </div>
    </div>`
  document.body.appendChild(overlay)
  const $ = <T extends HTMLElement>(sel: string) => overlay.querySelector<T>(sel)!
  const rowsEl = $('#fa-rows'), sumEl = $('#fa-summary'), errEl = $('#fa-error'), goBtn = $<HTMLButtonElement>('#fa-apply')

  const choices: Record<string, string> = {}
  const skip = new Set<string>()
  let rows: FillRow[] = []

  const close = () => { overlay.remove(); document.removeEventListener('keydown', onKey) }
  const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
  document.addEventListener('keydown', onKey)
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })
  $('.fix-confirm-close').addEventListener('click', close)
  $('#fa-cancel').addEventListener('click', close)

  // Tracks that would change: a track counts once however many of its tags fill.
  const coverVal = (r: FillRow, v: FillRow['values'][number]) => {
    const pressed = v.value === r.value
    const where = v.value === 'folder' ? 'The folder\'s image' : `On ${v.count} of the ${r.of} selected tracks here`
    const tip = `${where} · ${v.label ?? ''}${r.values.length > 1 ? (pressed ? ' — will be used' : ' — click to use this one') : ''}`
    const img = `<img class="fa-thumb" src="${coverUrl(v.thumb ?? 0)}" alt="" />`
    return r.values.length === 1
      ? `<span class="fa-one" title="${esc(tip)}">${img}<span class="fa-cnt">${esc(v.label ?? '')}</span></span>`
      : `<button type="button" class="tog fa-cov" data-key="${esc(r.key)}" data-val="${esc(v.value)}" aria-pressed="${pressed}" title="${esc(tip)}">${img}<span class="fa-cnt">${v.count}</span></button>`
  }

  const render = (tracks: number) => {
    if (!rows.length) {
      sumEl.textContent = 'Nothing to fill: in each folder, every album tag is either on all the selected tracks or on none.'
      rowsEl.innerHTML = ''
      goBtn.disabled = true
      return
    }
    sumEl.textContent = `${tracks.toLocaleString()} track${tracks === 1 ? '' : 's'} get tags or cover art. Only empty tags and tracks without art are filled; nothing is overwritten.`
    let html = '', dir = ''
    for (const r of rows) {
      if (r.directory !== dir) { dir = r.directory; html += `<div class="fa-folder" title="${esc(dir)}">${esc(shortPath(dir))}</div>` }
      const vals = r.field === 'cover' ? r.values.map(v => coverVal(r, v)).join('')
        : r.values.length === 1
        ? `<span class="fa-one" title="${esc(r.value)}">${esc(r.value)}</span>`
        : r.values.map(v => `<button type="button" class="tog" data-key="${esc(r.key)}" data-val="${esc(v.value)}" aria-pressed="${v.value === r.value}"
            title="On ${v.count} of the ${r.of} selected tracks here${v.value === r.value ? ' — will be used' : ' — click to use this one'}">${esc(v.value)}<span class="fa-cnt">${v.count}</span></button>`).join('')
      html += `<div class="fa-row${r.on ? '' : ' fa-off'}">
        <button type="button" class="fa-field" data-skip="${esc(r.key)}" title="${r.on ? 'Click to leave this tag out' : 'Left out — click to fill it'}">${esc(LABEL[r.field] ?? r.field)}</button>
        <span class="fa-vals">${vals}</span>
        <span class="fa-n" title="${r.field === 'cover' ? 'Tracks here with no cover art' : 'Tracks here with this tag empty'}">→ ${r.fill} of ${r.of}</span></div>`
    }
    rowsEl.innerHTML = html
    goBtn.disabled = tracks === 0
    goBtn.textContent = `Stage (${tracks})`
  }

  let token = 0
  const load = async () => {
    const mine = ++token
    try {
      const res = await api.tags.fillAlbum({ track_ids: ids, choices, skip: [...skip], preview: true })
      if (mine !== token) return
      rows = res.rows
      errEl.hidden = true
      render(res.tracks)
    } catch (e) { errEl.hidden = false; errEl.textContent = errText(e) }
  }

  rowsEl.addEventListener('click', (e) => {
    const t = e.target as HTMLElement
    const sk = t.closest<HTMLElement>('[data-skip]')
    if (sk) { const k = sk.dataset.skip!; if (skip.has(k)) skip.delete(k); else skip.add(k); void load(); return }
    const v = t.closest<HTMLElement>('[data-val]')
    if (v) { choices[v.dataset.key!] = v.dataset.val!; void load() }
  })

  goBtn.addEventListener('click', async () => {
    goBtn.disabled = true
    try {
      const res = await api.tags.fillAlbum({ track_ids: ids, choices, skip: [...skip], preview: false })
      close()
      if (res.cover_tracks) state.coverBust++
      editToast(res, `album tags on ${res.tracks} tracks`)
      await onDone()
    } catch (e) { errEl.hidden = false; errEl.textContent = errText(e); goBtn.disabled = false }
  })

  void load()
}
