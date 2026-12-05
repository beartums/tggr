// Hover text on touch: press and hold anything with a title to read it. The
// tap that ends the hold doesn't also click.
let bubble: HTMLElement | null = null
let timer: ReturnType<typeof setTimeout> | null = null
let swallow = false

function hide() { bubble?.remove(); bubble = null }

function show(el: HTMLElement, text: string) {
  hide()
  bubble = document.createElement('div')
  bubble.className = 'hold-tip'
  bubble.textContent = text
  document.body.appendChild(bubble)
  const r = el.getBoundingClientRect(), b = bubble.getBoundingClientRect()
  const left = Math.max(8, Math.min(window.innerWidth - b.width - 8, r.left + r.width / 2 - b.width / 2))
  const top = r.top - b.height - 8 >= 8 ? r.top - b.height - 8 : r.bottom + 8
  bubble.style.left = `${left}px`
  bubble.style.top = `${top}px`
  setTimeout(hide, 4000)
}

export function initHoldTips() {
  document.addEventListener('touchstart', (e) => {
    hide()
    swallow = false
    const el = (e.target as HTMLElement).closest<HTMLElement>('[title]')
    if (!el || !el.title) return
    timer = setTimeout(() => { timer = null; swallow = true; show(el, el.title) }, 500)
  }, { passive: true })
  const cancel = () => { if (timer) { clearTimeout(timer); timer = null } }
  document.addEventListener('touchmove', cancel, { passive: true })
  document.addEventListener('touchend', cancel, { passive: true })
  document.addEventListener('contextmenu', (e) => { if (swallow) e.preventDefault() })
  document.addEventListener('click', (e) => {
    if (swallow) { swallow = false; e.preventDefault(); e.stopPropagation() }
  }, true)
}
