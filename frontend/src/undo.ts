// An undo, run in the background (POST …/undo?background=1) and watched until
// it finishes. Undoing a big move puts many files back over the share and can
// take minutes; meanwhile the page is held under an "Undoing…" cover and the
// server refuses every other change (backend main.py), so nothing can touch
// files or history mid-undo. A reload mid-undo finds it and waits again.
import { api } from './api'
import { esc } from './util'

type UndoResult = Awaited<ReturnType<typeof api.library.undo>>

let cover: HTMLElement | null = null

function showCover(label: string): (secs: number) => void {
  hideCover()
  cover = document.createElement('div')
  cover.className = 'undo-cover'
  cover.setAttribute('role', 'alertdialog')
  cover.setAttribute('aria-live', 'polite')
  cover.setAttribute('aria-label', 'Undoing')
  cover.tabIndex = -1
  cover.innerHTML = `<div class="undo-box">
      <span class="undo-spin" aria-hidden="true"></span>
      <div><strong>Undoing…</strong> <span class="undo-secs"></span>
        <div class="undo-what">${esc(label)}</div>
        <div class="undo-sub">Files are being put back. The page is paused until it’s done.</div></div>
    </div>`
  // Nothing behind it takes a key or a click.
  cover.addEventListener('keydown', e => { if (e.key !== 'Tab') e.preventDefault(); e.stopPropagation() }, true)
  document.body.appendChild(cover)
  cover.focus()
  const secs = cover.querySelector<HTMLElement>('.undo-secs')!
  return (s: number) => { secs.textContent = s >= 1 ? `${Math.round(s)} s` : '' }
}

function hideCover() { cover?.remove(); cover = null }

/** Wait for the undo running now; resolve with its result, reject with its error. */
async function watch(label: string): Promise<UndoResult> {
  const tick = showCover(label)
  try {
    for (;;) {
      const st = await api.library.undoStatus().catch(() => null)
      if (st && !st.running) {
        if (st.error) throw new Error(st.error)
        return st.result as UndoResult
      }
      if (st) tick(st.seconds ?? 0)
      await new Promise(r => setTimeout(r, 1000))
    }
  } finally {
    hideCover()
  }
}

/** Undo a written change in the background, holding the page until it's done. */
export async function undoChange(id: number, label: string): Promise<UndoResult> {
  await api.library.undoStart(id)
  return watch(label)
}

/** On load: an undo still running (started before a reload)? Wait it out. */
export async function waitForRunningUndo(): Promise<boolean> {
  const st = await api.library.undoStatus().catch(() => null)
  if (!st?.running) return false
  await watch(st.label || 'a change').catch(() => {})
  return true
}
