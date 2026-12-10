// Clean up → MP3 recording IDs: MP3s whose TXXX "MusicBrainz Track Id" and
// UFID frame disagree (players and Aurral read the UFID). Check reads every
// MP3 in the background; Fix makes both frames match and saves what it
// replaced to a log in tggr's config folder. Backend: core/mp3ids.py.
import { api, Mp3Ids } from './api'
import { toast } from './toast'
import { esc } from './util'
import { shortPath } from './staged'

const WHAT: Record<Mp3Ids['found'][number]['action'], [string, string]> = {
  add_ufid:     ['UFID added', 'Has the TXXX ID only: players and Aurral see no recording. The UFID gets it'],
  replace_ufid: ['UFID replaced', "The UFID names another recording than the TXXX ID tggr wrote. The UFID gets tggr's: players and Aurral then see this track as that recording"],
  add_txxx:     ['TXXX added', 'Has the UFID only. The TXXX frame gets the same ID (tggr reads either)'],
}

export async function openMp3Ids() {
  const overlay = document.createElement('div')
  overlay.className = 'fix-confirm-overlay'
  overlay.innerHTML = `
    <div class="fix-confirm-modal pr-modal" role="dialog" aria-label="MP3 recording IDs">
      <div class="fix-confirm-header">
        <span class="fix-confirm-title">MP3 recording IDs</span>
        <button class="btn btn-ghost btn-icon fix-confirm-close" aria-label="Close">✕</button>
      </div>
      <div class="pr-summary" id="mi-summary"></div>
      <div class="fix-confirm-body pr-body"><div id="mi-list" class="ef-list"></div></div>
      <div class="fix-confirm-footer">
        <span class="ma-dim lm-note">Players and Aurral read an MP3's recording ID from its UFID frame; tggr used to write only the TXXX one. A fix saves every ID it replaces to a log.</span>
        <button class="btn btn-ghost" id="mi-close">Close</button>
        <button class="btn btn-ghost" id="mi-check">Check</button>
        <button class="btn btn-danger" id="mi-fix" disabled>Fix</button>
      </div>
    </div>`
  document.body.appendChild(overlay)
  const $ = <T extends HTMLElement>(sel: string) => overlay.querySelector<T>(sel)!
  const sumEl = $('#mi-summary'), listEl = $('#mi-list')
  const checkBtn = $<HTMLButtonElement>('#mi-check'), fixBtn = $<HTMLButtonElement>('#mi-fix')
  let timer = 0
  const close = () => { clearTimeout(timer); overlay.remove(); document.removeEventListener('keydown', onKey) }
  const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
  document.addEventListener('keydown', onKey)
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })
  $('.fix-confirm-close').addEventListener('click', close)
  $('#mi-close').addEventListener('click', close)

  const render = (s: Mp3Ids) => {
    const running = s.status === 'running'
    checkBtn.disabled = running
    fixBtn.disabled = running || !s.found_total
    fixBtn.textContent = s.found_total ? `Fix ${s.found_total} file${s.found_total !== 1 ? 's' : ''}` : 'Fix'
    if (running) {
      sumEl.textContent = `${s.action === 'fix' ? 'Fixing' : 'Checking'}… ${s.done} of ${s.total} MP3s`
    } else if (s.status === 'error') {
      sumEl.innerHTML = `<span class="status-warn">⚠ ${esc(s.error ?? 'failed')}</span>`
    } else if (s.fixed) {
      const f = s.fixed
      sumEl.innerHTML = `Fixed <strong>${f.files}</strong> file${f.files !== 1 ? 's' : ''}${f.failed.length ? ` · <span class="status-warn">${f.failed.length} failed</span>` : ''}`
        + (s.log ? ` · log: <code>${esc(s.log)}</code>` : '')
    } else if (s.action === 'check' && s.status === 'done') {
      const c = s.counts
      sumEl.innerHTML = s.found_total
        ? `Checked ${s.total} MP3s: <strong>${s.found_total}</strong> to fix · ${[
            [c.add_ufid, 'add_ufid'], [c.replace_ufid, 'replace_ufid'], [c.add_txxx, 'add_txxx']]
            .filter(([n]) => n).map(([n, a]) => `<span title="${esc(WHAT[a as keyof typeof WHAT][1])}">${n} ${WHAT[a as keyof typeof WHAT][0]}</span>`).join(' · ')}`
        : `Checked ${s.total} MP3s: every one's recording IDs agree.`
    } else {
      sumEl.textContent = 'Check reads every MP3 in the library (a few minutes on a network share). Nothing changes until you click Fix.'
    }
    const failed = s.fixed?.failed ?? []
    listEl.innerHTML = (running ? '' : s.found.map(f => `
      <div class="ef-row ef-has" title="${esc(WHAT[f.action][1])}">
        <div>${esc(shortPath(f.path))}</div>
        <div class="ma-dim">${esc(WHAT[f.action][0])}${f.action === 'replace_ufid' ? `: ${esc(f.ufid ?? '')} → ${esc(f.to)}` : `: ${esc(f.to)}`}</div>
      </div>`).join('')
      + (s.found_total > s.found.length ? `<div class="ma-dim">…and ${s.found_total - s.found.length} more</div>` : ''))
      + failed.map(f => `<div class="ef-row status-warn">${esc(shortPath(f.path))}: ${esc(f.error)}</div>`).join('')
    if (running) timer = window.setTimeout(poll, 1000)
  }
  const poll = async () => {
    try { render(await api.library.mp3Ids()) }
    catch (e) { sumEl.textContent = `⚠ ${e instanceof Error ? e.message : String(e)}` }
  }
  const start = async (action: 'check' | 'fix') => {
    clearTimeout(timer)
    try { render(await api.library.mp3IdsStart(action)) }
    catch (e) { toast(`MP3 recording IDs: ${e instanceof Error ? e.message : String(e)}`, 'error') }
  }
  checkBtn.addEventListener('click', () => start('check'))
  fixBtn.addEventListener('click', () => start('fix'))
  await poll()
}
