// Album-level MusicBrainz match: search releases for the selection, pick
// one, review the proposed track-by-track pairing (reassign any row), choose
// the fields, and stage it as one step. Backend: /api/lookup/album/*.
import { api, MbCandidate, MbMatch, MbReleaseTrack } from './api'
import { toast } from './toast'
import { esc, fmtDuration } from './util'
import { editToast, errText } from './staged'
import { caa, hasArt } from './covers'
import { state } from './state'
import { idChanges, releaseWarning, changesTip, dupChip } from './mbids'

const FIELDS: { key: string; label: string; on: boolean }[] = [
  { key: 'title', label: 'Title', on: true }, { key: 'artist', label: 'Artist', on: true },
  { key: 'album', label: 'Album', on: true }, { key: 'album_artist', label: 'Album artist', on: true },
  { key: 'year', label: 'Year', on: true }, { key: 'track_number', label: 'Track #', on: true },
  { key: 'disc_number', label: 'Disc #', on: true }, { key: 'genre', label: 'Genre', on: true },
  { key: 'composer', label: 'Composer', on: true }, { key: 'mb', label: 'MusicBrainz IDs', on: true },
]
// Genre and composer only fill empty tags unless asked: they're often set by hand.
export const KEEP = ['genre', 'composer']
const coverWhere = (r: { covers: number; folder_covers: number }) =>
  [r.folder_covers ? `cover.jpg in ${r.folder_covers} folder${r.folder_covers !== 1 ? 's' : ''}` : '',
   r.covers ? `art in ${r.covers} track${r.covers !== 1 ? 's' : ''}` : ''].filter(Boolean).map(x => ` (${x})`).join('')
const MB_IDS = ['mb_track_id', 'mb_artist_id', 'mb_album_id', 'mb_album_artist_id', 'mb_release_group_id', 'mb_release_track_id']

/** opts.release: put this release first (one just added to MusicBrainz). */
export function openMbAlbum(ids: number[], onDone: () => Promise<void>, opts: { release?: string; hasCover?: boolean } = {}) {
  const overlay = document.createElement('div')
  overlay.className = 'fix-confirm-overlay'
  overlay.innerHTML = `
    <div class="fix-confirm-modal pr-modal mb-modal" role="dialog" aria-label="Match album on MusicBrainz">
      <div class="fix-confirm-header">
        <span class="fix-confirm-title">Match album on MusicBrainz · ${ids.length.toLocaleString()} tracks</span>
        <button class="btn btn-ghost btn-icon fix-confirm-close" aria-label="Close">✕</button>
      </div>
      <div class="pr-controls">
        <form class="mb-search" id="mb-search">
          <label class="field-label">From<select id="mb-source" title="Where the album, artist and track titles come from">
            <option value="auto" selected>Tags, else folder names</option><option value="names">Folder names</option><option value="tags">Tags only</option></select></label>
          <label class="field-label">Album<span class="mb-q-row"><input id="mb-album" type="text" autocomplete="off" />
            <button type="button" class="btn btn-ghost btn-sm mb-q" data-by="album" title="Releases with this album title (and artist)">🔍</button></span></label>
          <label class="field-label">Artist<span class="mb-q-row"><input id="mb-artist" type="text" autocomplete="off" />
            <button type="button" class="btn btn-ghost btn-sm mb-q" data-by="artist" title="Releases by this artist">🔍</button></span></label>
          <label class="field-label">Track<span class="mb-q-row"><input id="mb-track" type="text" autocomplete="off" list="mb-track-list" />
            <button type="button" class="btn btn-ghost btn-sm mb-q" data-by="track" title="Releases that contain this track (by this artist)">🔍</button></span>
            <datalist id="mb-track-list"></datalist></label>
          <label class="field-label mb-id-field">MusicBrainz ID<span class="mb-q-row"><input id="mb-id" type="text" autocomplete="off" placeholder="release or release group, ID or link" />
            <button type="button" class="btn btn-ghost btn-sm mb-q" data-by="album" title="That release first (and the other editions of its album), ahead of anything found by name">🔍</button></span></label>
          <button type="submit" hidden></button>
        </form>
        <div id="mb-context" class="ma-dim mb-context"></div>
        <div class="mb-candbar" id="mb-candbar" hidden>
          <span class="ma-dim" id="mb-candstat"></span>
          <button type="button" class="btn btn-ghost btn-sm" id="mb-match-more" title="Score the next releases in the list (about one a second)">Match more</button>
          <button type="button" class="btn btn-ghost btn-sm" id="mb-find-more" title="Fetch the next page of releases from MusicBrainz">Find more</button>
        </div>
        <div id="mb-error" class="review-error" hidden></div>
      </div>
      <div class="fix-confirm-body pr-body">
        <div id="mb-candidates" class="mb-candidates">Searching…</div>
        <div id="mb-match" hidden>
          <div class="mb-release" id="mb-release"></div>
          <div class="mb-covers" id="mb-covers"></div>
          <div class="pr-options mb-fields" id="mb-fields">
            ${FIELDS.map(f => `<label class="settings-toggle"><input type="checkbox" data-field="${f.key}" ${f.on ? 'checked' : ''} /><span>${f.label}</span></label>`).join('')}
            <label class="settings-toggle"><input type="checkbox" id="mb-orig" checked /><span>Original year</span></label>
            <label class="settings-toggle" title="Off: replace the genre and composer tracks already have"><input type="checkbox" id="mb-keep" checked /><span>Keep existing genre &amp; composer</span></label>
          </div>
          <table class="pr-table mb-table"><thead><tr><th class="pr-check"></th><th>Your track</th><th class="mb-link">Match</th><th>MusicBrainz track</th></tr></thead>
            <tbody id="mb-rows"></tbody></table>
          <div id="mb-unmatched" class="mb-unmatched"></div>
        </div>
      </div>
      <div class="fix-confirm-footer">
        <span class="pr-summary" id="mb-summary"></span>
        <button class="btn btn-ghost" id="mb-missing" title="None of these releases is this album: remember it as not on MusicBrainz (No MusicBrainz album's Not found)">Not on MusicBrainz</button>
        <button class="btn btn-ghost" id="mb-cancel">Cancel</button>
        <button class="btn btn-primary" id="mb-apply" disabled>Stage</button>
      </div>
    </div>`
  document.body.appendChild(overlay)

  const $ = <T extends HTMLElement>(sel: string) => overlay.querySelector<T>(sel)!
  const albumEl = $<HTMLInputElement>('#mb-album'), artistEl = $<HTMLInputElement>('#mb-artist')
  const trackEl = $<HTMLInputElement>('#mb-track'), contextEl = $('#mb-context'), idEl = $<HTMLInputElement>('#mb-id')
  const sourceEl = $<HTMLSelectElement>('#mb-source')
  const candEl = $('#mb-candidates'), matchEl = $('#mb-match'), rowsEl = $('#mb-rows')
  const errEl = $('#mb-error'), sumEl = $('#mb-summary'), goBtn = $<HTMLButtonElement>('#mb-apply')
  let localCount = ids.length, match: MbMatch | null = null
  // Cover art: the release's front from the Cover Art Archive, written now (not
  // staged). On by default only when the album has no cover yet; a click on it
  // turns it on or off, and that choice sticks across releases.
  let hasCover: boolean | null = opts.hasCover ?? null
  let art: 'checking' | 'yes' | 'no' = 'checking', coverPick: boolean | null = null
  if (hasCover === null) api.covers.plan(ids).then(p => { hasCover = p.albums.some(a => a.folder || a.embedded > 0); renderCovers() }).catch(() => { hasCover = true })
  const coverOn = () => art === 'yes' && (coverPick ?? hasCover === false)
  function renderCovers() {
    if (!match) return
    const id = match.release.mb_album_id
    const now = `<img class="mbb-cover mb-cover-now" src="/api/covers/${ids[0]}" alt="" title="Its cover now" onerror="this.outerHTML='<span class=&quot;mbb-cover mbb-cover-none&quot; title=&quot;No cover now&quot;>no art</span>'" />`
    const next = art === 'yes'
      ? `<button type="button" class="mbb-cover${coverOn() ? '' : ' mbb-cover-off'}" id="mb-cover-pick" title="The release's cover (Cover Art Archive), written now where Settings → Writing → Cover Art says${hasCover ? ' · this album already has a cover' : ''} — click to ${coverOn() ? 'leave it out' : 'write it'}"><img src="${esc(caa(id))}" alt="" /></button>`
      : `<span class="mbb-cover mbb-cover-none">${art === 'checking' ? '…' : 'no art'}</span>`
    const what = art === 'checking' ? 'Looking for its cover…'
      : art === 'no' ? 'No cover art for this release on MusicBrainz'
      : coverOn() ? 'New cover: written now' : hasCover ? 'Keeping the cover it has (click the new one to use it)' : 'New cover left out'
    $('#mb-covers').innerHTML = `${now}<span class="mb-cover-arrow">→</span>${next}<span class="ma-dim">${esc(what)}</span>`
  }
  function checkArt() {
    if (!match) return
    const id = match.release.mb_album_id
    art = 'checking'; renderCovers()
    hasArt(caa(id)).then(ok => { if (match?.release.mb_album_id !== id) return; art = ok ? 'yes' : 'no'; renderCovers(); renderMatch() })
  }
  let cands: MbCandidate[] = [], openId: string | null = null, searchToken = 0
  // Releases you turned off (⊘): not scored, struck, at the bottom. Scoring keeps
  // `budget` releases scored among the ones still on, so turning one off scores
  // the next; Match more raises the budget, Find more fetches the next page.
  const off = new Set<string>()
  let budget = 12, step = 12, fetchN = 0, offset = 0, more = false, scoring: string | null = null
  let lastBy: 'album' | 'artist' | 'track' = 'album'
  const candBar = $('#mb-candbar'), candStat = $('#mb-candstat')
  const matchMoreBtn = $<HTMLButtonElement>('#mb-match-more'), findMoreBtn = $<HTMLButtonElement>('#mb-find-more')
  const quality = new Map<string, { quality: number; matched: number; local: number }>()
  const chosen = new Map<number, string | null>()     // track id -> release track key
  const skip = new Set<number>()
  const offGenres = new Set<string>()          // single genres left out
  const genres = (g: string) => g.split(';').map(x => x.trim()).filter(Boolean)

  const close = () => { overlay.remove(); document.removeEventListener('keydown', onKey) }
  const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
  document.addEventListener('keydown', onKey)
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })
  $('.fix-confirm-close').addEventListener('click', close)
  $('#mb-cancel').addEventListener('click', close)
  $('#mb-missing').addEventListener('click', async () => {
    try { await api.lookup.mbMissing(ids) } catch (e) { toast(`Failed: ${errText(e)}`, 'error'); return }
    toast(`Marked ${ids.length} track${ids.length !== 1 ? 's' : ''} not on MusicBrainz`, 'info')
    close()
    await onDone()
  })
  const fail = (e: unknown) => { errEl.textContent = errText(e); errEl.hidden = false }

  async function search(first = false, by: 'album' | 'artist' | 'track' = 'album') {
    const t = ++searchToken
    errEl.hidden = true; parkMatch(); openId = null; quality.clear(); off.clear(); scoring = null; lastBy = by
    goBtn.disabled = true; sumEl.textContent = ''
    candEl.textContent = 'Searching MusicBrainz…'; contextEl.textContent = ''
    try {
      const r = await api.lookup.albumSearch(ids, first ? undefined : albumEl.value, first ? undefined : artistEl.value,
                                              by, by === 'track' ? trackEl.value : undefined,
                                              sourceEl.value as 'auto' | 'names' | 'tags', opts.release, 0,
                                              by === 'album' ? idEl.value.trim() || undefined : undefined)
      if (t !== searchToken) return
      albumEl.value = r.album ?? ''; artistEl.value = r.artist ?? ''; localCount = r.local_tracks
      contextEl.textContent = r.by === 'artist' ? `Releases by ${r.artist} — ranked by how well they fit your ${localCount} tracks`
        : r.by === 'track' ? `Releases containing “${r.track}”${r.artist ? ` by ${r.artist}` : ''} — ranked by fit`
        : (by === 'album' && idEl.value.trim() ? 'The MusicBrainz ID first, then ' : '')
          + (r.album ? `${by === 'album' && idEl.value.trim() ? 'releases' : 'Releases'} named “${r.album}”${r.artist ? ` by ${r.artist}` : ''} — ranked by fit` : 'its editions')
      cands = r.candidates
      step = budget = r.score_first ?? 12
      fetchN = r.fetch ?? 0; offset = r.offset ?? 0; more = !!r.more
      renderCandidates()
      pump(t)
    } catch (e) { candEl.textContent = ''; fail(e) }
  }

  /** Score releases one at a time (MusicBrainz allows ~1 request/s), in list order
   *  (likely ones first, core/albummatch.py prefer_close), skipping the ones turned
   *  off, until `budget` of the ones still on are scored. Re-sorts as each lands. */
  let pumping = false
  async function pump(t: number) {
    if (pumping) return
    pumping = true
    try {
      while (t === searchToken) {
        const on = cands.filter(c => !off.has(c.mb_album_id))
        if (on.filter(c => quality.has(c.mb_album_id)).length >= budget) break
        const next = on.find(c => !quality.has(c.mb_album_id))
        if (!next) break
        scoring = next.mb_album_id; renderCandidates()
        try {
          const q = await api.lookup.albumScore(ids, next.mb_album_id)
          if (t !== searchToken) return
          quality.set(next.mb_album_id, q)
        } catch { quality.set(next.mb_album_id, { quality: -1, matched: 0, local: localCount }) }
        scoring = null
      }
    } finally {
      pumping = false
      if (t === searchToken) { scoring = null; renderCandidates() }
    }
  }

  function renderBar() {
    candBar.hidden = !cands.length
    const scored = cands.filter(c => quality.has(c.mb_album_id) && !off.has(c.mb_album_id)).length
    const left = cands.filter(c => !off.has(c.mb_album_id) && !quality.has(c.mb_album_id)).length
    candStat.textContent = `${cands.length} release${cands.length !== 1 ? 's' : ''} · ${scored} scored` +
      (off.size ? ` · ${off.size} left out` : '') + (scoring ? ' · scoring…' : '')
    matchMoreBtn.textContent = `Match ${Math.min(step, left) || step} more`
    matchMoreBtn.disabled = !left
    findMoreBtn.hidden = lastBy !== 'album' || !fetchN
    findMoreBtn.textContent = `Find ${fetchN} more`
    findMoreBtn.disabled = !more
    findMoreBtn.title = more ? 'Fetch the next page of releases from MusicBrainz' : 'MusicBrainz has no more releases for this search'
  }

  matchMoreBtn.addEventListener('click', () => {
    budget = cands.filter(c => quality.has(c.mb_album_id) && !off.has(c.mb_album_id)).length + step
    pump(searchToken)
  })
  findMoreBtn.addEventListener('click', async () => {
    const t = searchToken
    findMoreBtn.disabled = true; findMoreBtn.textContent = 'Finding…'
    try {
      const r = await api.lookup.albumSearch(ids, albumEl.value, artistEl.value, 'album', undefined,
                                              sourceEl.value as 'auto' | 'names' | 'tags', undefined, offset + fetchN)
      if (t !== searchToken) return
      const have = new Set(cands.map(c => c.mb_album_id))
      const fresh = r.candidates.filter(c => !have.has(c.mb_album_id))
      cands = [...cands, ...fresh]
      offset = r.offset ?? offset + fetchN; more = !!r.more
      toast(fresh.length ? `Found ${fresh.length} more release${fresh.length !== 1 ? 's' : ''}` : 'No new releases on that page', 'info')
      renderCandidates()
      pump(t)
    } catch (e) { fail(e); renderBar() }
  })

  const rank = (c: MbCandidate) => quality.get(c.mb_album_id)?.quality ?? -2

  function badge(c: MbCandidate): string {
    if (off.has(c.mb_album_id)) return '<span class="mb-score mb-none">left out</span>'
    const q = quality.get(c.mb_album_id)
    if (!q) return scoring === c.mb_album_id ? '<span class="mb-score mb-none">scoring…</span>' : ''
    if (q.quality < 0) return '<span class="mb-score mb-bad">failed</span>'
    const cls = q.quality >= 0.75 ? 'mb-good' : q.quality >= 0.5 ? 'mb-ok' : 'mb-bad'
    return `<span class="mb-score ${cls}" title="Average match over your ${q.local} tracks">${Math.round(q.quality * 100)}% · ${q.matched}/${q.local} matched</span>`
  }

  function renderCandidates() {
    if (!cands.length) { candEl.innerHTML = '<div class="cleanup-none">No releases found — adjust the album or artist and search again.</div>'; return }
    parkMatch()
    // Best first; unscored keep MusicBrainz's order after the scored ones.
    // Ties (common: every edition fits a few tracks equally): the edition whose
    // track count is closest to yours, then MusicBrainz's order.
    const gap = (c: MbCandidate) => Math.abs((c.tracks ?? 999) - localCount)
    const isOff = (c: MbCandidate) => off.has(c.mb_album_id) ? 1 : 0
    const sorted = [...cands].sort((a, b) => isOff(a) - isOff(b) || rank(b) - rank(a) || gap(a) - gap(b) || cands.indexOf(a) - cands.indexOf(b))
    renderBar()
    candEl.innerHTML = sorted.map(c => `
      <div class="mb-cand-wrap${c.mb_album_id === openId ? ' mb-open' : ''}${off.has(c.mb_album_id) ? ' mb-cand-off' : ''}" data-id="${esc(c.mb_album_id)}">
        <button type="button" class="mb-off-tog" data-off="${esc(c.mb_album_id)}" aria-pressed="${off.has(c.mb_album_id)}"
          title="${off.has(c.mb_album_id) ? 'Left out: not scored. Click to bring it back.' : 'Not this one: leave it out (not scored; the next release is scored instead)'}">⊘</button>
        <button type="button" class="mb-cand${c.mb_album_id === openId ? ' mb-picked' : ''}" data-id="${esc(c.mb_album_id)}">
          <span class="mb-cand-title">${c.mb_album_id === openId ? '▾' : '▸'} ${esc(c.album)} <span class="ma-dim">· ${esc(c.artist ?? '')}</span>
            ${c.by_mbid ? '<span class="mb-badge" title="The MusicBrainz ID you entered">by ID</span>' : ''}${c.tagged ? '<span class="mb-badge">tagged</span>' : ''}${c.added ? '<span class="mb-badge">just added</span>' : ''}${c.by_disc_id ? '<span class="mb-badge" title="MusicBrainz has this disc ID on the release: an exact match">disc ID</span>' : ''}${c.same_group && !c.tagged && !c.by_mbid ? '<span class="mb-badge" title="Another edition of the same album (MusicBrainz release group)">same album</span>' : ''}</span>
          <span class="ma-dim">${[c.date, c.country, (c.formats ?? []).join(', '), c.type, c.discs && c.discs > 1 ? `${c.discs} discs` : '']
            .filter(Boolean).map(x => esc(String(x))).join(' · ')}</span>
          <span class="mb-cand-tracks">${badge(c)}<span class="${c.tracks === localCount ? 'mb-fit' : ''}">${c.tracks ?? '?'} tracks</span></span>
        </button>
        <div class="mb-cand-detail"></div>
      </div>`).join('')
    if (openId) candEl.querySelector(`.mb-cand-wrap[data-id="${CSS.escape(openId)}"] .mb-cand-detail`)?.appendChild(matchEl)
    matchEl.hidden = !openId || !match
  }

  /** Keep the match panel alive across list re-renders (it holds the field ticks). */
  function parkMatch() { if (matchEl.parentElement !== overlay.querySelector('.pr-body')) overlay.querySelector('.pr-body')!.appendChild(matchEl); matchEl.hidden = true }

  candEl.addEventListener('click', async (e) => {
    const tog = (e.target as HTMLElement).closest<HTMLElement>('.mb-off-tog')
    if (tog) {
      const id = tog.dataset.off!
      if (!off.delete(id)) {
        off.add(id)
        if (openId === id) { openId = null; match = null; goBtn.disabled = true; sumEl.textContent = '' }
      }
      renderCandidates()
      pump(searchToken)
      return
    }
    const b = (e.target as HTMLElement).closest<HTMLElement>('.mb-cand')
    if (!b) return
    const id = b.dataset.id!
    errEl.hidden = true
    if (openId === id) { openId = null; match = null; goBtn.disabled = true; sumEl.textContent = ''; renderCandidates(); return }
    openId = id; match = null; renderCandidates()
    const detail = candEl.querySelector(`.mb-cand-wrap[data-id="${CSS.escape(id)}"] .mb-cand-detail`)
    if (detail) detail.innerHTML = '<div class="cleanup-none">Matching track by track…</div>'
    try {
      const m = await api.lookup.albumMatch(ids, id)
      if (openId !== id) return
      match = m
      chosen.clear(); skip.clear(); offGenres.clear()
      for (const it of m.items) chosen.set(it.id, it.key)
      renderCandidates()
      renderMatch()
      checkArt()
    } catch (err) { fail(err); openId = null; renderCandidates() }
  })

  function renderMatch() {
    if (!match) return
    const m = match, rel = m.release
    $('#mb-release').innerHTML = `<strong>${esc(rel.album)}</strong> · ${esc(rel.album_artist ?? '')} ·
      ${esc(rel.date ?? '')}${rel.original_year && rel.original_year !== rel.year ? ` (original ${esc(rel.original_year)})` : ''} · ${m.release_tracks.length} tracks
      · ${rel.genre ? genres(rel.genre).map(g => `<button type="button" class="mbb-chip ${offGenres.has(g) ? 'mbb-off' : 'mbb-new'}" data-genre="${esc(g)}" title="Click to ${offGenres.has(g) ? 'include' : 'leave out'} this genre">${esc(g)}</button>`).join(' ')
                    : '<span class="ma-dim">no genre on MusicBrainz</span>'}${releaseWarning(m)}`
    const byKey = new Map(m.release_tracks.map(t => [t.key, t]))
    const counts = new Map<string, number>()
    for (const [id, k] of chosen) if (k && !skip.has(id)) counts.set(k, (counts.get(k) ?? 0) + 1)
    const opts = (sel: string | null) => `<option value="">— no match —</option>` + m.release_tracks.map(t =>
      `<option value="${esc(t.key)}" ${t.key === sel ? 'selected' : ''}>${m.release_tracks.some(x => x.disc > 1) ? `${t.disc}-` : ''}${t.position}. ${esc(t.title)} (${fmtDuration(t.duration ?? 0)})</option>`).join('')
    // Two sides, in the release's order: every release track gets a row (with
    // whichever of your tracks is paired to it, or none), then your tracks that
    // aren't paired to anything. Nothing on either side is ever hidden.
    const num = (t: MbReleaseTrack) => `${m.release_tracks.some(x => x.disc > 1) ? `${t.disc}-` : ''}${t.position}`
    const yours = (it: MbMatch['items'][number]) => `
      <div class="mb-side-title">${esc([it.disc_number && it.disc_number !== '1' ? it.disc_number + '-' : '', it.track_number ?? ''].join(''))} ${esc(it.title || '(no title)')}
        ${it.title ? `<button type="button" class="mb-q-inline" data-find-track="${esc(it.title)}" title="Find releases containing this track">🔍</button>` : ''}</div>
      <div class="ma-dim">${esc(it.artist ?? '')}${it.artist ? ' · ' : ''}${fmtDuration(it.duration ?? 0)} · ${esc(it.filename)}</div>`
    const theirs = (t: MbReleaseTrack) => `
      <div class="mb-side-title">${num(t)}. ${esc(t.title)}</div>
      <div class="ma-dim">${esc(t.artist ?? '')} · ${fmtDuration(t.duration ?? 0)}${t.composer ? ` · ✎ ${esc(t.composer)}` : ''}</div>`
    const badgeFor = (it: MbMatch['items'][number], k: string, dup: boolean) => {
      if (dup) return '<span class="mb-score mb-bad">used twice</span>'
      if (k !== it.key) return '<span class="mb-score">manual</span>'
      if (it.by_id) return `<span class="mb-score mb-good mb-byid" title="Paired by the MusicBrainz ${it.by_id === 'mb_release_track_id' ? 'release-track' : 'recording'} ID the track already has">ID</span>`
      const sc = it.score
      const title = it.title_similarity != null ? ` title ${Math.round(it.title_similarity * 100)}%` : ''
      return `<span class="mb-score ${sc >= 0.75 ? 'mb-good' : sc >= 0.5 ? 'mb-ok' : 'mb-bad'}" title="Overall ${Math.round(sc * 100)}% —${title}">${Math.round(sc * 100)}%</span>`
    }
    const pickRelease = (it: MbMatch['items'][number], k: string | null) =>
      `<select data-id="${it.id}" class="mb-pick"><option value="">— no match —</option>${m.release_tracks.map(t =>
        `<option value="${esc(t.key)}" ${t.key === k ? 'selected' : ''}>${num(t)}. ${esc(t.title)} (${fmtDuration(t.duration ?? 0)})</option>`).join('')}</select>`
    const free = m.items.filter(it => !chosen.get(it.id))
    const pickYours = (t: MbReleaseTrack) => free.length
      ? `<select data-key="${esc(t.key)}" class="mb-pick"><option value="">— assign one of your tracks —</option>${free.map(it =>
          `<option value="${it.id}">${esc(it.track_number ?? '')} ${esc(it.title || it.filename)}</option>`).join('')}</select>` : ''
    const mbOn = overlay.querySelector<HTMLInputElement>('#mb-fields input[data-field="mb"]')?.checked ?? false
    const idWarn = (it: MbMatch['items'][number], t: MbReleaseTrack) => {
      const cs = mbOn && !skip.has(it.id) ? idChanges(m, it, t) : []
      return cs.length ? `<span class="mbid-chip" title="${esc('Replaces MusicBrainz IDs it already has:\n' + changesTip(cs))}">⚠ IDs</span>` : ''
    }
    const row = (it: MbMatch['items'][number] | null, t: MbReleaseTrack | null) => {
      const k = it ? chosen.get(it.id) ?? null : null
      const dup = !!(it && k && (counts.get(k) ?? 0) > 1 && !skip.has(it.id))
      const dur = it?.duration && t?.duration ? Math.abs(it.duration - t.duration) : null
      return `<tr class="pr-row${it && skip.has(it.id) ? ' pr-excluded' : ''}${dup ? ' mb-dup' : ''}${!it || !t ? ' mb-half' : ''}">
        <td class="pr-check">${it && t ? `<input type="checkbox" data-id="${it.id}" ${skip.has(it.id) ? '' : 'checked'} />` : ''}</td>
        <td class="mb-side">${it ? yours(it) : '<span class="mb-none-side">none of your tracks</span>'}</td>
        <td class="mb-link">${it && t ? badgeFor(it, t.key, dup) + idWarn(it, t) + (t.key === it.key && !skip.has(it.id) ? dupChip(it.dup) : '') : '<span class="mb-score mb-none">—</span>'}</td>
        <td class="mb-side">${t ? theirs(t) : '<span class="mb-none-side">no match on this release</span>'}
          ${t && dur !== null && dur > 10 ? `<div class="pr-msg">length differs by ${Math.round(dur)}s</div>` : ''}
          <div class="mb-pick-row">${it ? pickRelease(it, k) : t ? pickYours(t) : ''}</div></td></tr>`
    }
    const rows: string[] = []
    for (const t of m.release_tracks) {
      const paired = m.items.filter(it => chosen.get(it.id) === t.key)
      if (paired.length) for (const it of paired) rows.push(row(it, t))
      else rows.push(row(null, t))
    }
    for (const it of free) rows.push(row(it, null))
    rowsEl.innerHTML = rows.join('')
    const used = new Set([...chosen.values()].filter(Boolean))
    const left = m.release_tracks.filter(t => !used.has(t.key))
    $('#mb-unmatched').innerHTML = left.length ? `<span class="ma-dim">${left.length} release track${left.length !== 1 ? 's' : ''} without one of yours · ${free.length} of yours without a match</span>` : ''
    const n = m.items.filter(it => chosen.get(it.id) && !skip.has(it.id)).length
    const dups = [...counts.values()].some(c => c > 1)
    const replacing = mbOn ? m.items.filter(it => {
      const k = chosen.get(it.id)
      return k && !skip.has(it.id) && idChanges(m, it, byKey.get(k)).length
    }).length : 0
    const dupN = m.items.filter(it => it.dup?.new && chosen.get(it.id) === it.key && !skip.has(it.id)).length
    sumEl.innerHTML = dups ? '<span class="pr-bad">Two tracks point at the same release track</span>'
      : `${n} of ${m.items.length} tracks${replacing ? ` · <span class="mbid-sum" title="Their MusicBrainz IDs change: hover ⚠ IDs on a row for which">⚠ ${replacing} replace MusicBrainz IDs</span>` : ''}`
        + (dupN ? ` · <span class="dupl-sum" title="Once matched, these have a copy elsewhere: hover ⧉ on a row for where">⧉ ${dupN} become duplicates</span>` : '')
    const anyField = [...overlay.querySelectorAll<HTMLInputElement>('#mb-fields input[data-field]')].some(cb => cb.checked)
    const cover = coverOn()
    goBtn.disabled = !n || dups || (!anyField && !cover)
    goBtn.textContent = anyField ? `Stage ${n} track${n !== 1 ? 's' : ''}` : `Write cover art`
  }
  $('#mb-fields').addEventListener('change', () => { if (match) renderMatch() })
  $('#mb-covers').addEventListener('click', (e) => {
    if (!(e.target as HTMLElement).closest('#mb-cover-pick')) return
    coverPick = !coverOn(); renderCovers(); renderMatch()
  })
  $('#mb-release').addEventListener('click', (e) => {
    const c = (e.target as HTMLElement).closest<HTMLElement>('[data-genre]')
    if (!c) return
    if (!offGenres.delete(c.dataset.genre!)) offGenres.add(c.dataset.genre!)
    renderMatch()
  })

  rowsEl.addEventListener('change', (e) => {
    const el = e.target as HTMLInputElement | HTMLSelectElement
    const id = Number(el.dataset.id)
    if (el instanceof HTMLSelectElement && el.dataset.key) { if (el.value) chosen.set(Number(el.value), el.dataset.key) }
    else if (el instanceof HTMLSelectElement) chosen.set(id, el.value || null)
    else if (el.checked) skip.delete(id); else skip.add(id)
    renderMatch()
  })

  goBtn.addEventListener('click', async () => {
    if (!match) return
    const fields: string[] = []
    overlay.querySelectorAll<HTMLInputElement>('#mb-fields input[data-field]').forEach(cb => {
      if (!cb.checked) return
      if (cb.dataset.field === 'mb') fields.push(...MB_IDS); else fields.push(cb.dataset.field!)
    })
    const pairs: Record<number, string> = {}
    for (const [id, k] of chosen) if (k && !skip.has(id)) pairs[id] = k
    goBtn.disabled = true
    try {
      const r = await api.lookup.albumApply({
        mb_album_id: match.release.mb_album_id, pairs, fields,
        original_year: $<HTMLInputElement>('#mb-orig').checked, cover: coverOn(),
        keep: $<HTMLInputElement>('#mb-keep').checked ? KEEP : [],
        genre: offGenres.size ? genres(match.release.genre ?? '').filter(g => !offGenres.has(g)).join('; ') : undefined,
      })
      if (!fields.length) {
        const bad = r.errors?.find(e => e.id === null)
        if (bad || !(r.covers || r.folder_covers)) { toast(`Cover art: ${bad?.error ?? 'nothing to do'}`, 'error'); goBtn.disabled = false; return }
        editToast(r, `cover art${coverWhere(r)}`)
      } else editToast(r, `MusicBrainz tags on ${r.changed} track${r.changed !== 1 ? 's' : ''}${coverWhere(r)}`)
      close()
      await onDone()
    } catch (e) { toast(`Failed: ${errText(e)}`, 'error'); goBtn.disabled = false }
  })

  $<HTMLFormElement>('#mb-search').addEventListener('submit', (e) => {
    e.preventDefault()
    search(false, document.activeElement === trackEl ? 'track' : document.activeElement === artistEl && !albumEl.value ? 'artist' : 'album')
  })
  sourceEl.addEventListener('change', () => { fillTitles(); search(true) })
  overlay.querySelectorAll<HTMLButtonElement>('.mb-q').forEach(b =>
    b.addEventListener('click', () => search(false, b.dataset.by as 'album' | 'artist' | 'track')))
  overlay.addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest<HTMLElement>('[data-find-track]')
    if (!b) return
    e.stopPropagation()
    trackEl.value = b.dataset.findTrack!
    search(false, 'track')
  })
  // Track field: your selection's titles (or file names) to pick from.
  function fillTitles() {
    const sel = state.tracks.filter(t => ids.includes(t.id))
    const fromName = (t: { filename: string }) => t.filename.replace(/\.[^.]+$/, '').replace(/^\s*(\d+[\s.\-_]*)+/, '').replace(/[\s_]+/g, ' ').trim()
    const placeholder = (s?: string | null) => !s || /^(unknown( (artist|album|title|track))?|untitled|(audio ?)?track ?\d+)$/i.test(s.replace(/[\s_]+/g, ' ').trim())
    const titles = [...new Set(sel.map(t => sourceEl.value === 'names' || (sourceEl.value === 'auto' && placeholder(t.title))
      ? fromName(t) : t.title).filter(t => !placeholder(t)) as string[])]
    $('#mb-track-list').innerHTML = titles.map(t => `<option value="${esc(t)}"></option>`).join('')
    trackEl.value = titles[0] ?? ''
  }
  fillTitles()
  search(true)
}
