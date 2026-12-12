// Layout help: the token chips under the default layout (hover, focus or
// press-and-hold says what each gives; a click inserts it into the layout you
// were last editing) and the ⓘ dialog with how a layout is chosen, every
// token, and examples rendered by the server.
import { api } from './api'
import { esc } from './util'

// [token, what it gives, e.g.]
export const TOKENS: [string, string, string][] = [
  ['{title}', 'The track title', 'Sally MacLennane'],
  ['{artist}', 'The track artist', 'The Pogues'],
  ['{album}', 'The album', 'Rum Sodomy & the Lash'],
  ['{album_artist}', 'The album artist; the track artist when it has none', 'The Pogues'],
  ['{year}', 'The year', '1985'],
  ['{genre}', 'The genre', 'Folk'],
  ['{track_number:02d}', 'The track number, two digits (:02d); {track_number} for no padding', '05'],
  ['{disc}', 'The disc number, when the track has one; otherwise nothing, and the separator after it goes too', '2'],
  ['{multi_disc}', 'The disc number only when the track’s folder holds more than one disc (a multi-CD set in one folder); otherwise nothing, and the separator after it goes too', '2, or nothing'],
  ['{artist_the}', 'The artist with a leading The/A/An moved to the end, as Lidarr names folders', 'Pogues, The'],
  ['{album_artist_the}', 'The album artist, “Name, The” form', 'Pogues, The'],
  ['{album_the}', 'The album, “Name, The” form', 'Rum Sodomy & the Lash'],
]

// [layout, when to use it, extra sample tags]
const EXAMPLES: [string, string, Record<string, string>?][] = [
  ['{album_artist_the}/{album_the}/{track_number:02d} {title}', 'Lidarr-style folders (the default)'],
  ['{album_artist}/{album} ({year})/{track_number:02d} {title}', 'Year after the album'],
  ['{album_artist_the}/{album_the}/{multi_disc}-{track_number:02d} {title}', 'A two-CD set in one folder', { folder_discs: '2' }],
  ['{album_artist_the}/{album_the}/{multi_disc}-{track_number:02d} {title}', 'The same layout on a single CD', { disc_number: '1', folder_discs: '1' }],
  ['{album_artist_the}/{album_the}/CD{disc}/{track_number:02d} {title}', 'A folder per disc'],
  ['{album}/{track_number:02d} {artist} - {title}', 'Soundtracks and compilations: the artist in each name'],
  ['{genre}/{album_artist}/{album}/{track_number:02d} {title}', 'Genre first'],
]

const SAMPLE: Record<string, string> = {
  title: 'Sally MacLennane', artist: 'The Pogues', album: 'Rum Sodomy & the Lash', album_artist: 'The Pogues',
  year: '1985', genre: 'Folk', track_number: '5', disc_number: '2',
}

const LAYOUT_INPUTS = '#setting-rename-template, [data-layout-input], [data-layout]'
let lastLayout: HTMLInputElement | null = null
document.addEventListener('focusin', e => {
  const t = e.target as HTMLElement
  if (t.matches?.(LAYOUT_INPUTS)) lastLayout = t as HTMLInputElement
})

// Any ⓘ marked data-layout-help opens the help (Settings, the group dialog).
document.addEventListener('click', e => {
  if ((e.target as HTMLElement).closest?.('[data-layout-help]')) openLayoutHelp()
})

/** Put a token at the caret of the layout last edited (the default one if none). */
function insert(tok: string) {
  const input = lastLayout?.isConnected ? lastLayout : document.querySelector<HTMLInputElement>('#setting-rename-template')
  if (!input) return
  const a = input.selectionStart ?? input.value.length, b = input.selectionEnd ?? a
  input.value = input.value.slice(0, a) + tok + input.value.slice(b)
  input.focus()
  input.setSelectionRange(a + tok.length, a + tok.length)
  input.dispatchEvent(new Event('input', { bubbles: true }))
}

/** The chip row and its description line. */
export function tokenChips(): string {
  return `<div class="tok-chips" role="group" aria-label="Layout tokens">${TOKENS.map(([t, what]) =>
    `<button type="button" class="tok-chip" data-tok="${esc(t)}" title="${esc(what)} — click to insert">${esc(t)}</button>`).join('')}
    <button type="button" class="tok-chip tok-help" data-layout-help title="Layout help: tokens and examples" aria-label="Layout help">ⓘ</button></div>
    <p class="settings-hint tok-desc" aria-live="polite">Point at a token to see what it gives; click to insert it into the layout you were editing.</p>`
}

/** Hover, focus or press-and-hold says what a chip gives; a click inserts it. */
export function wireTokenChips(root: HTMLElement) {
  const desc = root.querySelector<HTMLElement>('.tok-desc')!
  const idle = desc.textContent!
  const say = (el: HTMLElement | null) => {
    const row = el && TOKENS.find(([t]) => t === el.dataset.tok)
    desc.textContent = row ? `${row[0]}: ${row[1]}. e.g. ${row[2]}` : idle
  }
  let held = false, timer = 0
  root.addEventListener('pointerover', e => say((e.target as HTMLElement).closest<HTMLElement>('[data-tok]')))
  root.addEventListener('focusin', e => say((e.target as HTMLElement).closest<HTMLElement>('[data-tok]')))
  root.addEventListener('pointerdown', e => {
    const chip = (e.target as HTMLElement).closest<HTMLElement>('[data-tok]')
    held = false
    if (chip && e.pointerType !== 'mouse') timer = window.setTimeout(() => { held = true; say(chip) }, 450)
  })
  for (const ev of ['pointerup', 'pointercancel', 'pointerleave']) root.addEventListener(ev, () => clearTimeout(timer))
  // Keep the caret in the layout input: a chip mousedown would take focus.
  root.addEventListener('mousedown', e => { if ((e.target as HTMLElement).closest('[data-tok]')) e.preventDefault() })
  root.addEventListener('click', e => {
    const t = e.target as HTMLElement
    const chip = t.closest<HTMLElement>('[data-tok]')
    if (!chip) return
    if (held) { held = false; return }      // a press-and-hold only explains
    insert(chip.dataset.tok!)
  })
}

/** Drag a dialog by its title. */
function movable(card: HTMLElement, handle: HTMLElement) {
  handle.style.cursor = 'move'
  handle.addEventListener('pointerdown', e => {
    const r = card.getBoundingClientRect(), dx = e.clientX - r.left, dy = e.clientY - r.top
    card.style.position = 'fixed'; card.style.margin = '0'
    const move = (m: PointerEvent) => {
      card.style.left = `${Math.max(0, Math.min(innerWidth - 60, m.clientX - dx))}px`
      card.style.top = `${Math.max(0, Math.min(innerHeight - 40, m.clientY - dy))}px`
    }
    const up = () => { removeEventListener('pointermove', move); removeEventListener('pointerup', up) }
    addEventListener('pointermove', move); addEventListener('pointerup', up)
  })
}

export function openLayoutHelp() {
  document.querySelector('.layout-help-overlay')?.remove()
  const overlay = document.createElement('div')
  overlay.className = 'modal-overlay layout-help-overlay'
  overlay.innerHTML = `
    <div class="modal-card modal-layout-help" role="dialog" aria-label="Layout help">
      <div class="modal-title">Layouts</div>
      <p class="settings-hint">A layout is where a file belongs, relative to its library: each <code>/</code> makes a folder, and the
        file keeps its extension. A track uses its group’s layout, else its library’s, else the default one. Characters a
        name can’t hold are replaced per <em>Naming</em>, and a <code>/</code> inside a tag value never makes a folder.</p>
      <div class="cleanup-subtitle">Tokens</div>
      <table class="lh-table"><tbody>${TOKENS.map(([t, what, eg]) =>
        `<tr><td><button type="button" class="tok-chip" data-tok="${esc(t)}" title="Insert into the layout you were editing">${esc(t)}</button></td>
         <td>${esc(what)}</td><td class="lh-eg">${esc(eg)}</td></tr>`).join('')}</tbody></table>
      <div class="cleanup-subtitle">Examples</div>
      <p class="settings-hint">Rendered for a sample track: The Pogues, “Sally MacLennane”, track 5, disc 2. <em>Use</em> puts one in the layout you were editing.</p>
      <table class="lh-table lh-examples"><tbody>${EXAMPLES.map(([l, when], i) =>
        `<tr><td><code>${esc(l)}</code><div class="settings-hint">${esc(when)}</div>
           <div class="rename-preview" data-eg="${i}">…</div></td>
         <td><button type="button" class="btn btn-ghost btn-sm" data-use="${i}" title="Put this in the layout you were editing">Use</button></td></tr>`).join('')}</tbody></table>
      <div class="modal-actions"><button type="button" class="btn btn-primary" data-close>Close</button></div>
    </div>`
  document.body.appendChild(overlay)
  const card = overlay.querySelector<HTMLElement>('.modal-card')!
  movable(card, overlay.querySelector<HTMLElement>('.modal-title')!)
  const close = () => { overlay.remove(); removeEventListener('keydown', esc_) }
  const esc_ = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
  addEventListener('keydown', esc_)
  overlay.addEventListener('click', e => {
    const t = e.target as HTMLElement
    if (t === overlay || t.closest('[data-close]')) return close()
    const chip = t.closest<HTMLElement>('[data-tok]')
    if (chip) { insert(chip.dataset.tok!); return }
    const use = t.closest<HTMLElement>('[data-use]')
    if (use) {
      const input = lastLayout?.isConnected ? lastLayout : document.querySelector<HTMLInputElement>('#setting-rename-template')
      if (input) { input.value = EXAMPLES[+use.dataset.use!][0]; input.dispatchEvent(new Event('input', { bubbles: true })) }
      close()
    }
  })
  EXAMPLES.forEach(async ([l, , extra], i) => {
    const el = overlay.querySelector<HTMLElement>(`[data-eg="${i}"]`)!
    try {
      const r = await api.settings.renamePreview(l, { ...SAMPLE, ...extra })
      el.textContent = r.ok ? `→ ${r.preview}` : `⚠ ${r.error}`
    } catch { el.textContent = '' }
  })
}
