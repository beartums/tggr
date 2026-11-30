// Settings → Writing → Trash → Review by date: the trash grouped by the day
// things went into it, newest first, with each day's size and a running total
// of that day plus everything older (what a cutoff there frees). Click a day to
// discard it and everything before it; click it again to clear. Nothing is
// deleted until Discard. Backend: /api/library/trash/items, /trash/discard.
import { api, type TrashItem } from './api'
import { toast } from './toast'
import { esc, fmtBytes } from './util'
import { errText } from './staged'

type Day = { key: string; label: string; items: TrashItem[]; bytes: number; files: number; olderBytes: number }

const plural = (n: number, w: string) => `${n} ${w}${n !== 1 ? 's' : ''}`

function byDay(items: TrashItem[]): Day[] {
  const days: Day[] = []
  for (const it of items) {   // newest first from the API
    const d = new Date(it.trashed_at * 1000)
    const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
    let day = days[days.length - 1]
    if (!day || day.key !== key) {
      day = { key, label: d.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' }), items: [], bytes: 0, files: 0, olderBytes: 0 }
      days.push(day)
    }
    day.items.push(it); day.bytes += it.bytes; day.files += it.files
  }
  let run = 0
  for (let i = days.length - 1; i >= 0; i--) { run += days[i].bytes; days[i].olderBytes = run }
  return days
}

export async function openTrashReview(onDone: () => Promise<void>) {
  const overlay = document.createElement('div')
  overlay.className = 'fix-confirm-overlay'
  overlay.innerHTML = `
    <div class="fix-confirm-modal pr-modal" role="dialog" aria-label="Trash by date">
      <div class="fix-confirm-header">
        <span class="fix-confirm-title">Trash by date</span>
        <button class="btn btn-ghost btn-icon fix-confirm-close" aria-label="Close">✕</button>
      </div>
      <div class="pr-summary" id="tr-summary">Loading…</div>
      <div class="fix-confirm-body pr-body">
        <div class="tr-head"><span>Day</span><span>Items</span><span>Size</span><span title="This day plus every older day: what a cutoff here frees">Cumulative</span></div>
        <div id="tr-list" class="tr-list"></div>
      </div>
      <div class="fix-confirm-footer">
        <span class="ma-dim lm-note">Click a day to discard it and everything older. Discarded files can no longer be restored by Undo.</span>
        <button class="btn btn-ghost" id="tr-cancel">Close</button>
        <button class="btn btn-danger" id="tr-ok" disabled>Discard</button>
      </div>
    </div>`
  document.body.appendChild(overlay)
  const $ = <T extends HTMLElement>(sel: string) => overlay.querySelector<T>(sel)!
  const listEl = $('#tr-list'), sumEl = $('#tr-summary'), okBtn = $<HTMLButtonElement>('#tr-ok')
  const close = () => { overlay.remove(); document.removeEventListener('keydown', onKey) }
  const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
  document.addEventListener('keydown', onKey)
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })
  $('.fix-confirm-close').addEventListener('click', close)
  $('#tr-cancel').addEventListener('click', close)

  let days: Day[] = []
  let cut = -1   // index of the newest day being discarded; -1 = none

  const render = () => {
    const total = days.length ? days[0].olderBytes : 0
    const files = days.reduce((n, d) => n + d.files, 0)
    const go = cut >= 0 ? days.slice(cut) : []
    const goBytes = cut >= 0 ? days[cut].olderBytes : 0
    const goFiles = go.reduce((n, d) => n + d.files, 0)
    sumEl.innerHTML = days.length
      ? `<strong>${plural(files, 'file')}</strong> · ${fmtBytes(total)}` +
        (cut >= 0 ? ` · discarding <strong>${fmtBytes(goBytes)}</strong> (${plural(goFiles, 'file')}), keeping ${fmtBytes(total - goBytes)}` : '')
      : 'The trash is empty.'
    listEl.innerHTML = days.map((d, i) => {
      const off = cut >= 0 && i >= cut
      const names = d.items.slice(0, 20).map(it => `${it.label ?? it.name} (${fmtBytes(it.bytes)})`).join('\n') +
        (d.items.length > 20 ? `\n+${d.items.length - 20} more` : '')
      const tip = (off ? (i === cut ? 'Cutoff: this day and everything older are discarded. Click to clear.' : 'Discarded (older than the cutoff)')
                       : 'Kept. Click to discard this day and everything older.') + '\n\n' + names
      return `<button type="button" class="tr-row${off ? ' tr-off' : ''}${i === cut ? ' tr-cut' : ''}" data-i="${i}" title="${esc(tip)}">
        <span class="tr-day">${esc(d.label)}</span><span>${d.files}</span><span>${fmtBytes(d.bytes)}</span><span>${fmtBytes(d.olderBytes)}</span></button>`
    }).join('')
    okBtn.disabled = !go.length
    okBtn.textContent = go.length ? `Discard ${fmtBytes(goBytes)}` : 'Discard'
  }

  const load = async () => {
    try {
      days = byDay((await api.library.trashItems()).items)
      cut = -1
      render()
    } catch (e) { sumEl.innerHTML = `<span class="pr-bad">${esc(errText(e))}</span>` }
  }

  listEl.addEventListener('click', (e) => {
    const r = (e.target as HTMLElement).closest<HTMLElement>('.tr-row')
    if (!r) return
    const i = Number(r.dataset.i)
    cut = cut === i ? -1 : i
    render()
  })
  okBtn.addEventListener('click', async () => {
    if (cut < 0) return
    const d = days[cut]
    if (!confirm(`Permanently delete everything trashed on or before ${d.label} (${fmtBytes(d.olderBytes)})? Undo can no longer restore these files.`)) return
    okBtn.disabled = true
    try {
      const r = await api.library.discardTrash(days.slice(cut).flatMap(x => x.items.map(it => it.name)))
      toast(`Discarded ${plural(r.removed, 'file')} (${fmtBytes(r.bytes)})`, 'success')
      await onDone()
      await load()
    } catch (e) { toast(`Discard failed: ${errText(e)}`, 'error'); okBtn.disabled = false }
  })
  load()
}
