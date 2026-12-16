// Clean up → Box set numbers: albums numbered straight through their
// release's discs (disc 2 starting at track 27) get each track's disc and
// number as MusicBrainz has them ("2/5", "1/23"), from the kept release --
// no lookups. Each album is on; click one to leave it out. Stages one step.
// Backend: /api/tags/box-numbers (core/mbreleases.straight_through).
import { api, type BoxAlbum } from './api'
import { editToast, errText, shortPath } from './staged'
import { toast } from './toast'
import { esc } from './util'

const key = (a: BoxAlbum) => `${a.directory}\u0000${a.album}`

export async function openBoxNumbers(selected: number[], onDone: (staged: boolean) => Promise<void>) {
  const overlay = document.createElement('div')
  overlay.className = 'fix-confirm-overlay'
  overlay.innerHTML = `
    <div class="fix-confirm-modal pr-modal" role="dialog" aria-label="Box set track numbers">
      <div class="fix-confirm-header">
        <span class="fix-confirm-title">Box set track numbers</span>
        <button class="btn btn-ghost btn-icon fix-confirm-close" aria-label="Close">✕</button>
      </div>
      <div class="pr-controls ef-libs">
        <span class="ma-dim">Look in</span>
        <button type="button" class="tog" data-scope="all" aria-pressed="${selected.length ? 'false' : 'true'}">Whole library</button>
        ${selected.length ? `<button type="button" class="tog" data-scope="sel" aria-pressed="true">Selected tracks (${selected.length.toLocaleString()})</button>` : ''}
      </div>
      <div class="pr-summary" id="bn-summary">Looking…</div>
      <div class="fix-confirm-body pr-body"><div id="bn-list" class="ef-list"></div></div>
      <div class="fix-confirm-footer">
        <span class="ma-dim lm-note">Numbered straight through the discs: renumbered per disc from their MusicBrainz release. Click one to leave it.</span>
        <button class="btn btn-ghost" id="bn-cancel">Close</button>
        <button class="btn btn-primary" id="bn-ok" disabled>Stage</button>
      </div>
    </div>`
  document.body.appendChild(overlay)
  const $ = <T extends HTMLElement>(sel: string) => overlay.querySelector<T>(sel)!
  const listEl = $('#bn-list'), sumEl = $('#bn-summary'), okBtn = $<HTMLButtonElement>('#bn-ok')
  const close = () => { overlay.remove(); document.removeEventListener('keydown', onKey) }
  const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
  document.addEventListener('keydown', onKey)
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })
  $('.fix-confirm-close').addEventListener('click', close)
  $('#bn-cancel').addEventListener('click', close)

  let found: BoxAlbum[] = [], token = 0
  const skip = new Set<string>()
  const ids = () => overlay.querySelector('[data-scope="sel"][aria-pressed="true"]') ? selected : null

  const sample = (a: BoxAlbum) => a.tracks.slice(0, 12).map(t =>
    `${t.filename}: ${t.disc_number || '–'} · ${t.track_number || '–'} → ${t.new_disc} · ${t.new_track}`).join('\n')
    + (a.tracks.length > 12 ? `\n…and ${a.tracks.length - 12} more` : '')

  const render = () => {
    const go = found.filter(a => !skip.has(key(a)))
    const n = go.reduce((s, a) => s + a.tracks.length, 0)
    sumEl.innerHTML = found.length
      ? `<strong>${found.length}</strong> album${found.length !== 1 ? 's' : ''} numbered straight through${skip.size ? ` · leaving ${skip.size}` : ''}`
      : 'Nothing numbered straight through here.'
    listEl.innerHTML = found.map(a => {
      const off = skip.has(key(a))
      const first = a.tracks.find(t => t.new_disc.split('/')[0] !== '1') ?? a.tracks[0]
      return `<button type="button" class="ef-row${off ? ' ef-keep' : ''}" data-key="${esc(key(a))}"
        title="${esc((off ? 'Left as is — click to renumber it' : 'Will be renumbered — click to leave it') + '\n\n' + sample(a))}">
        <span class="ef-mark bn-mark">${off ? 'leave' : 'renumber'}</span>
        <span class="ef-body"><span class="ef-path">${esc(a.album || '(no album)')}</span>
          <div class="ef-files">${esc(shortPath(a.directory))}/ · ${a.tracks.length} track${a.tracks.length !== 1 ? 's' : ''} ·
            e.g. ${esc(first.track_number || '–')} → disc ${esc(first.new_disc)}, track ${esc(first.new_track)}</div></span></button>`
    }).join('')
    okBtn.disabled = !n
    okBtn.textContent = n ? `Stage ${n.toLocaleString()} track${n !== 1 ? 's' : ''}` : 'Stage'
  }

  const load = async () => {
    const t = ++token
    sumEl.textContent = 'Looking…'; listEl.innerHTML = ''; okBtn.disabled = true
    try {
      const r = await api.tags.boxNumbers({ track_ids: ids(), skip: [], preview: true })
      if (t !== token) return
      found = r.albums; skip.clear(); render()
    } catch (e) { if (t === token) sumEl.innerHTML = `<span class="pr-bad">${esc(errText(e))}</span>` }
  }

  overlay.querySelector('.ef-libs')!.addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest<HTMLElement>('[data-scope]')
    if (!b || b.getAttribute('aria-pressed') === 'true') return
    overlay.querySelectorAll('[data-scope]').forEach(x => x.setAttribute('aria-pressed', String(x === b)))
    load()
  })
  listEl.addEventListener('click', (e) => {
    const r = (e.target as HTMLElement).closest<HTMLElement>('.ef-row')
    if (!r) return
    const k = r.dataset.key!
    if (!skip.delete(k)) skip.add(k)
    render()
  })
  okBtn.addEventListener('click', async () => {
    okBtn.disabled = true
    try {
      const r = await api.tags.boxNumbers({
        track_ids: ids(), preview: false,
        skip: found.filter(a => skip.has(key(a))).map(a => [a.directory, a.album]),
      })
      editToast(r, `disc and track numbers on ${r.tracks.toLocaleString()} track${r.tracks !== 1 ? 's' : ''}`)
      close()
      await onDone(!!r.staged)
    } catch (e) { toast(`Box set numbers failed: ${errText(e)}`, 'error'); okBtn.disabled = false }
  })
  load()
}
