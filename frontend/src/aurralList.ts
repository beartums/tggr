// Settings → Integrations → Aurral → Unmonitored…: every Aurral track tggr's
// unmonitor passes handled, with what the file was then and where it is now.
// Backend: core/integrations.py aurral_unmonitored_list().
import { api, AurralUnmonitored } from './api'
import { esc } from './util'
import { shortPath } from './staged'

const STATUS: Record<string, [string, string]> = {
  unmonitored: ['✓', 'tggr unmonitored it in Aurral'],
  already:     ['○', 'Aurral was already not monitoring it'],
  done:        ['✓', 'Unmonitored (by tggr, or already was)'],
  missing:     ['⊘', "Not in Aurral's library: nothing to unmonitor"],
}

export async function openAurralUnmonitored() {
  const rows = await api.settings.aurralUnmonitored()
  const overlay = document.createElement('div')
  overlay.className = 'fix-confirm-overlay'
  overlay.innerHTML = `
    <div class="fix-confirm-modal pr-modal" role="dialog" aria-label="Unmonitored in Aurral">
      <div class="fix-confirm-header">
        <span class="fix-confirm-title">Unmonitored in Aurral</span>
        <button class="btn btn-ghost btn-icon fix-confirm-close" aria-label="Close">✕</button>
      </div>
      <div class="pr-summary"><span id="au-summary"></span>
        <input type="text" id="au-filter" placeholder="Filter…" style="margin-left:1em"></div>
      <div class="fix-confirm-body pr-body"><div id="au-list" class="ef-list"></div></div>
      <div class="fix-confirm-footer">
        <span class="ma-dim lm-note">To have Aurral fetch one again, monitor it in Aurral (its Aurral track id is in the hover).</span>
        <button class="btn btn-ghost" id="au-close">Close</button>
      </div>
    </div>`
  document.body.appendChild(overlay)
  const $ = <T extends HTMLElement>(sel: string) => overlay.querySelector<T>(sel)!
  const close = () => { overlay.remove(); document.removeEventListener('keydown', onKey) }
  const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
  document.addEventListener('keydown', onKey)
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })
  $('.fix-confirm-close').addEventListener('click', close)
  $('#au-close').addEventListener('click', close)

  const n = (s: string) => rows.filter(r => r.status === s).length
  const gone = rows.filter(r => !r.now_path).length
  $('#au-summary').innerHTML = rows.length
    ? [[n('unmonitored') + n('done'), 'unmonitored'], [n('already'), 'already'], [n('missing'), 'missing']]
        .filter(([c]) => c).map(([c, s]) => `<span title="${esc(STATUS[s as string][1])}">${STATUS[s as string][0]} ${c}</span>`).join(' · ')
      + (gone ? ` · <span class="status-warn" title="No longer in tggr's library (moved out, deleted, or its AURRAL_IDS tag removed)">${gone} gone</span>` : '')
    : 'Nothing unmonitored yet.'

  const render = (q: string) => {
    q = q.toLowerCase()
    $('#au-list').innerHTML = rows
      .filter(r => !q || [r.artist, r.album, r.title, r.path, r.now_path].some(v => v?.toLowerCase().includes(q)))
      .map(r => {
        const [icon, why] = STATUS[r.status] ?? ['?', r.status]
        const hover = [why, `on ${new Date(r.at * 1000).toLocaleString()}`, r.aurral_id ? `Aurral track ${r.aurral_id}` : '',
          `recording ${r.recording}`, r.path && r.path !== r.now_path ? `was ${r.path}` : ''].filter(Boolean).join('\n')
        const file = r.now_path ? esc(shortPath(r.now_path)) : `<s>${esc(shortPath(r.path ?? ''))}</s> <span class="status-warn">gone</span>`
        return `<div class="ef-row ef-has" title="${esc(hover)}">
          <div>${icon} ${esc(r.artist ?? '?')} — ${esc(r.album ?? '?')} — ${esc(r.title ?? r.recording)}</div>
          <div class="ma-dim">${file}</div></div>`
      }).join('')
  }
  const filter = $<HTMLInputElement>('#au-filter')
  filter.addEventListener('input', () => render(filter.value))
  render('')
}
