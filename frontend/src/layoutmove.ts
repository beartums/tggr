// Move to layout: the selected files as their layout would file them -- the
// final folders and names, each moved file showing where it comes from on
// hover -- then OK stages exactly that (backend: /api/tags/reorganize).
// Move to library is the same dialog with a target library picked first: the
// files keep their folders under it, or take its layout.
import { api } from './api'
import { toast } from './toast'
import { esc } from './util'
import { errText, missingText, shortPath } from './staged'

const dirOf = (p: string) => p.slice(0, p.lastIndexOf('/'))
const nameOf = (p: string) => p.slice(p.lastIndexOf('/') + 1)

type Library = { name: string; path: string }

export function openLayoutMove(ids: number[], stageChanges: boolean, onDone: (staged: boolean) => Promise<void>,
                               libraries?: Library[]) {
  const toLib = !!libraries
  const what = toLib ? 'Move to library' : 'Move to layout'
  const overlay = document.createElement('div')
  overlay.className = 'fix-confirm-overlay'
  overlay.innerHTML = `
    <div class="fix-confirm-modal pr-modal" role="dialog" aria-label="${what}">
      <div class="fix-confirm-header">
        <span class="fix-confirm-title">${what} · ${ids.length.toLocaleString()} track${ids.length !== 1 ? 's' : ''}</span>
        <button class="btn btn-ghost btn-icon fix-confirm-close" aria-label="Close">✕</button>
      </div>
      ${toLib ? `<div class="pr-controls lm-libs">
        <span class="ma-dim">To</span>
        ${libraries!.map(l => `<button type="button" class="tog" data-lib="${esc(l.path)}" aria-pressed="false" title="${esc(l.path)}">${esc(l.name)}</button>`).join('')}
      </div>
      <div class="pr-controls lm-arrange">
        <span class="ma-dim">Arrange</span>
        <button type="button" class="tog" data-arrange="keep" aria-pressed="true" title="Same folders and file names as now, under the new library">Keep folders</button>
        <button type="button" class="tog" data-arrange="layout" aria-pressed="false" title="Where the new library’s layout puts each file (a group’s layout still wins)">Use its layout</button>
      </div>` : ''}
      <div class="pr-summary" id="lm-summary">${toLib ? 'Pick the library to move them to.' : 'Working out where each file goes…'}</div>
      <div class="fix-confirm-body pr-body"><div id="lm-tree" class="lm-tree"></div>
        <div id="lm-extras" class="lm-extras"></div>
        <div id="lm-clash" class="lm-clash"></div>
        <div id="lm-errors" class="ma-clashes"></div></div>
      <div class="fix-confirm-footer">
        <span class="ma-dim lm-note">${stageChanges ? 'Staged: nothing moves until you write it from Review.' : 'Files move now; undo is in History.'}</span>
        <button class="btn btn-ghost" id="lm-cancel">Cancel</button>
        <button class="btn btn-primary" id="lm-ok" disabled>OK</button>
      </div>
    </div>`
  document.body.appendChild(overlay)

  const $ = <T extends HTMLElement>(sel: string) => overlay.querySelector<T>(sel)!
  const okBtn = $<HTMLButtonElement>('#lm-ok')
  const close = () => { overlay.remove(); document.removeEventListener('keydown', onKey) }
  const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
  document.addEventListener('keydown', onKey)
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })
  $('.fix-confirm-close').addEventListener('click', close)
  $('#lm-cancel').addEventListener('click', close)

  const bring: Record<string, boolean> = {}
  const extrasEl = $('#lm-extras')
  extrasEl.addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest<HTMLButtonElement>('[data-extras]')
    if (!b) return
    const on = b.getAttribute('aria-pressed') !== 'true'
    bring[b.dataset.extras!] = on
    b.setAttribute('aria-pressed', String(on))
    b.closest('.lm-xf')!.classList.toggle('lm-xf-off', !on)
  })

  // A file already at the destination: leave both, replace it, or remove ours.
  type OnClash = 'leave' | 'replace' | 'remove'
  let onClash: OnClash = 'leave', moveCount = 0, clashCount = 0
  const clashEl = $('#lm-clash')
  const CLASH: [OnClash, string, string][] = [
    ['leave', 'Leave all', 'Both stay where they are; these files don’t move'],
    ['replace', 'Replace all', 'What’s there now goes to the trash when you press OK (undo in History), and these move in'],
    ['remove', 'Remove left-overs', 'What’s there stays; these copies go to the trash when you press OK, and a folder left with no tracks goes with its other files (undo in History)'],
  ]
  const okState = () => { okBtn.disabled = moveCount === 0 && !(clashCount && onClash !== 'leave') }
  clashEl.addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest<HTMLElement>('[data-clash]')
    if (!b) return
    onClash = b.dataset.clash as OnClash
    clashEl.querySelectorAll('[data-clash]').forEach(x => x.setAttribute('aria-pressed', String(x === b)))
    clashEl.querySelector('.lm-clash-say')!.textContent = CLASH.find(c => c[0] === onClash)![2]
    okState()
  })

  let library: string | undefined, arrange: 'keep' | 'layout' = 'keep', token = 0
  const target = () => toLib ? { library, arrange } : undefined
  if (toLib) {
    overlay.querySelector('.lm-libs')!.addEventListener('click', (e) => {
      const b = (e.target as HTMLElement).closest<HTMLElement>('[data-lib]')
      if (!b) return
      library = b.dataset.lib!
      overlay.querySelectorAll('[data-lib]').forEach(x => x.setAttribute('aria-pressed', String(x === b)))
      load()
    })
    overlay.querySelector('.lm-arrange')!.addEventListener('click', (e) => {
      const b = (e.target as HTMLElement).closest<HTMLElement>('[data-arrange]')
      if (!b) return
      arrange = b.dataset.arrange as 'keep' | 'layout'
      overlay.querySelectorAll('[data-arrange]').forEach(x => x.setAttribute('aria-pressed', String(x === b)))
      if (library) load()
    })
  }

  const load = () => {
  const t = ++token
  okBtn.disabled = true
  $('#lm-summary').textContent = 'Working out where each file goes…'
  $('#lm-tree').innerHTML = ''; extrasEl.innerHTML = ''; $('#lm-errors').innerHTML = ''; clashEl.innerHTML = ''
  api.tags.refilePreview(ids, target()).then(r => {
    if (t !== token) return
    // Final state: one block per destination folder, its files as they'll be named.
    const byDir = new Map<string, { from: string; to: string }[]>()
    for (const m of r.moves) {
      const d = dirOf(m.to)
      byDir.set(d, [...(byDir.get(d) ?? []), m])
    }
    const dirs = [...byDir.keys()].sort((a, b) => a.localeCompare(b))
    $('#lm-tree').innerHTML = dirs.map(d => {
      const files = byDir.get(d)!.sort((a, b) => a.to.localeCompare(b.to))
      const froms = [...new Set(files.map(f => shortPath(dirOf(f.from))))]
      const fromNote = froms.length === 1 ? `from ${froms[0]}` : `from ${froms.length} folders`
      return `<div class="lm-dir">
        <div class="lm-dir-h"><span class="lm-dir-name">${esc(shortPath(d))}/</span><span class="ma-dim">${esc(fromNote)}</span></div>
        ${files.map(f => `<div class="lm-file" data-diff-from="${esc(shortPath(f.from))}" data-diff-to="${esc(shortPath(f.to))}">${esc(nameOf(f.to))}</div>`).join('')}
      </div>`
    }).join('') || '<div class="pr-summary">Nothing to move.</div>'
    // Each source folder's other files: on when the whole album moves.
    // Only a folder you toggle is sent; the rest is decided when the moves are written
    // (whole album then = its files follow), so a batch staged in parts still brings them.
    const listed = (f: typeof r.folders[number]) => f.items.slice(0, 8).map(i =>
      `<span class="lm-xi${i.trash ? ' lm-xi-trash' : ''}" title="${esc(i.trash ? 'Goes to the trash: the destination is another album’s folder' : i.to ? 'To ' + shortPath(i.to) : '')}">${esc(i.name)}${i.dir ? `/ (${i.files})` : ''}</span>`).join(', ')
      + (f.items.length > 8 ? `, +${f.items.length - 8} more` : '')
    extrasEl.innerHTML = r.folders.length ? `<div class="lm-xh">The albums’ other files</div>` + r.folders.map(f => `
      <div class="lm-xf${f.bring ? '' : ' lm-xf-off'}">
        <button type="button" class="tog lm-xtog" data-extras="${esc(f.dir)}" aria-pressed="${f.bring}"
          title="${esc(f.whole ? 'Every track in this folder moves: its other files follow and the old folder goes. Click to leave them where they are.' : 'Some tracks stay in this folder, so its files stay too unless you turn this on. The folder stays.')}">
          ${f.whole ? 'Bring along and remove the old folder' : 'Bring along'}</button>
        <div class="lm-xbody"><div class="ma-dim">${esc(shortPath(f.dir))}/${f.discs ? ' (disc folders’ parent)' : ''}${f.whole ? '' : ' · some tracks stay'} → ${esc(f.dest ? shortPath(f.dest) + '/' : 'each track’s folder')}</div>
          <div class="lm-xlist">${f.files} file${f.files !== 1 ? 's' : ''}: ${listed(f)}</div>
          ${f.refs ? `<div class="ma-dim lm-xwarn">A .cue or playlist here names tracks by file name; those names will be out of date.</div>` : ''}</div>
      </div>`).join('') : ''
    const clashes = r.clashes ?? []
    clashEl.innerHTML = clashes.length ? `
      <div class="lm-xh">Already there (${clashes.length}): a file of the same name is where these would go</div>
      <div class="pr-controls">${CLASH.map(([k, label, say]) =>
        `<button type="button" class="tog" data-clash="${k}" aria-pressed="${k === onClash}" title="${esc(say)}">${label}</button>`).join('')}
        <span class="ma-dim lm-clash-say">${esc(CLASH.find(c => c[0] === onClash)![2])}</span></div>
      ${clashes.slice(0, 50).map(c => `<div class="pr-msg" title="${esc(shortPath(c.from))} → ${esc(shortPath(c.to))}">${esc(c.name)} → ${esc(shortPath(c.to))}</div>`).join('')}
      ${clashes.length > 50 ? `<div class="ma-dim">+${clashes.length - 50} more</div>` : ''}` : ''
    $('#lm-errors').innerHTML = r.errors.length
      ? `<div class="pr-bad">Left where they are (${r.errors.length}):</div>` +
        r.errors.slice(0, 50).map(e => `<div class="pr-msg">${esc(e.name ?? String(e.id))}: ${esc(e.error)}</div>`).join('')
      : ''
    const n = r.moves.length
    $('#lm-summary').innerHTML = [
      `<strong>${n.toLocaleString()}</strong> file${n !== 1 ? 's' : ''} move into ${dirs.length.toLocaleString()} folder${dirs.length !== 1 ? 's' : ''}`,
      r.in_place ? `${r.in_place.toLocaleString()} already in place` : '',
      clashes.length ? `<span class="pr-warn">${clashes.length} already there</span>` : '',
      r.errors.length ? `<span class="pr-bad">${r.errors.length} can't move</span>` : '',
    ].filter(Boolean).join(' · ') + (n ? ' — hover a file to see where it is now' : '')
    moveCount = n; clashCount = clashes.length
    okState()
  }).catch(e => {
    if (t === token) $('#lm-summary').innerHTML = `<span class="pr-bad">${esc(errText(e))}</span>`
  })
  }
  if (!toLib) load()

  okBtn.addEventListener('click', async () => {
    okBtn.disabled = true
    try {
      const res = await api.tags.refile(ids, bring, target(), clashCount ? onClash : 'leave')
      const errNote = (res.errors.length ? ` — ${res.errors.length} left where they are` : '') +
        (res.trashed ? ` — ${res.trashed} file${res.trashed !== 1 ? 's' : ''} to the trash (undo in History)` : '')
      const where = toLib ? `to ${libraries!.find(l => l.path === library)?.name ?? 'the library'}` : 'to the layout'
      if (res.missing) toast(`Nothing written: ${missingText(res.errors)}`, 'error')
      else if (res.staged) toast(`Staged moving ${res.planned} file${res.planned !== 1 ? 's' : ''} ${where} — Review to write${errNote}`, 'info')
      else toast(`Moved ${res.moved} file${res.moved !== 1 ? 's' : ''} ${where}${errNote}`, res.moved ? 'success' : 'error')
      close()
      await onDone(res.staged)
    } catch (e) {
      toast(`${what} failed: ${errText(e)}`, 'error'); okBtn.disabled = false
    }
  })
}
