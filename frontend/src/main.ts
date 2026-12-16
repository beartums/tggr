import { exportPrefs, importPrefs } from './prefs'
import { tokenChips, wireTokenChips } from './layouthelp'
import './style.css'
import { api, DiscIdResult, DiscInfo, Track, Artist, Album, AlbumRow, LookupResult, AppSettings, Naming, RescanResult, TagValue, IssueCount, IssueEntry, IssueKey, MissingTrack, setUnauthorizedHandler, onSessionExpired } from './api'
import { toast } from './toast'
import { esc, fmtDuration, debounce, fmtBytes } from './util'
import { state, PAGE_SIZES, savePageSize, TAG_FIELDS, DirNode, State, saveColPrefs, BROWSE_TAGS, loadColWidths, saveColWidths, saveColOrder, TagStep, pathKey, ALBUM_COLS, loadAlbumCols, saveAlbumCols, loadAlbumColWidths, saveAlbumColWidths } from './state'
import { COL_DEFS, orderedCols, viewCols, sourcePath } from './columns'
import {
  trackQuality, qualityTitle, QUALITY_ISSUES, setQualityOff, albumQuality,
  toTitleCase, needsNormalization, NORMALIZE_FIELDS,
} from './quality'
import { APP_HTML } from './template'
import { ValueChips } from './chips'
import { muteErrorToasts, wireMessageLog, setLinkHandler } from './toast'
import { initHoldTips } from './holdtip'
import { openCleanup } from './cleanup'
import { openBoxNumbers } from './boxnumbers'
import { overlayStaged, editToast, undoToast, missingText, openReview, openHistory, shortPath, errText } from './staged'
import { undoChange, waitForRunningUndo } from './undo'
import { openBulkRename } from './bulkrename'
import { openParseNames } from './parsenames'
import { openLayoutMove } from './layoutmove'
import { openDeleteFiles } from './deletefiles'
import { openEmptyFolders } from './emptyfolders'
import { openMp3Ids } from './mp3ids'
import { openAurralUnmonitored } from './aurralList'
import { openTrashReview } from './trashreview'
import { openConvertAudio } from './convertaudio'
import { openMergeAlbums } from './mergealbums'
import { openFillAlbum } from './fillalbum'
import { openCovers, openChangeCover, openBulkCovers } from './covers'
import { openMbAlbum } from './mbalbum'
import { openMbAlbums } from './mbbulk'
import { openLyrics } from './lyricsdialog'
import { openDuplicates } from './duplicates'
import { openAlbumCompare } from './albumcompare'
import { openLyricsSearch } from './lyricssearch'
import { openFindReplace } from './findreplace'
import { shapeSettings, setPill, snapshotSettings, changedSections, sectionName } from './settingslayout'
import { collectSourceSettings, loadSourceSettings, renderSourceChips, wireSourceSettings } from './sources'
import { renderHome, HomeActions } from './home'
import { openGroupMembership, renderGroups, wireGroups, readGroups } from './groups'
import { renderBackground, renderAbout, wireBackground } from './background'
import { renderWorkflows, stopWorkflows, wireWorkflows, openRunReport, refreshRunReport, refreshWorkflowsPane, runSummary, setWorkflowHooks } from './workflows'
import { renderLogs, stopLogs, wireLogs } from './logs'
import { wirePathDiff } from './pathdiff'
import { initFilterBar, filterParams, filtersActive, refreshFormats, refreshGroups, filtersKey, setFiltersFromKey, setRetryDays } from './filterbar'
import { ICON } from './icons'
import { initEditorFields, markEditorFields } from './editorfields'
import { initGridEdit, gridView, gridCell, gridBeforeRender, gridAfterRender, gridActive, gridCommit, gridConfirmLeave } from './gridedit'

// ─── Layout ───────────────────────────────────────────────────────────────────

document.querySelector<HTMLDivElement>('#app')!.innerHTML = APP_HTML

// ─── Element refs ─────────────────────────────────────────────────────────────

const appEl          = document.querySelector<HTMLDivElement>('#app')!
const artistListEl   = document.getElementById('artist-list')!
const dirTreeEl      = document.getElementById('dir-tree')!
const trackTheadRow  = document.getElementById('track-thead-row')!
const trackTbody     = document.getElementById('track-tbody')!
const trackEmpty     = document.getElementById('track-empty')!
const trackLoading   = document.getElementById('track-loading')!
const trackCount     = document.getElementById('track-count')!
const tagEditor      = document.getElementById('tag-editor')!
const tagForm        = document.getElementById('tag-form') as HTMLFormElement
initEditorFields(tagForm)

// Session expired (auth proxy redirecting to sign-in): stop the pollers'
// error spam and offer one way out.
onSessionExpired(() => {
  muteErrorToasts()
  if (state.scanPollTimer) { clearInterval(state.scanPollTimer); state.scanPollTimer = null }
  const bar = document.createElement('div')
  bar.className = 'session-expired'
  bar.innerHTML = '<span>Your sign-in has expired — unsaved edits in open dialogs are lost on reload; staged changes are kept.</span>'
    + '<button class="btn btn-primary btn-sm" type="button">Reload to sign in</button>'
  bar.querySelector('button')!.addEventListener('click', () => location.reload())
  document.body.appendChild(bar)
})
// Genre, artist and composer on a multi-track selection: chips (add/remove
// values per track) instead of one string that would overwrite every track's.
// Read-only tracks (e.g. a reference mount): say so, and don't offer Save.
const readOnlyNote = document.createElement('div')
readOnlyNote.className = 'readonly-note'
readOnlyNote.hidden = true
tagForm.prepend(readOnlyNote)
const saveBtn = tagForm.querySelector<HTMLButtonElement>('button[type=submit]')!
function setReadOnly(n: number, of: number) {
  readOnlyNote.hidden = n === 0
  tagForm.classList.toggle('form-readonly', n > 0)
  for (const el of tagForm.querySelectorAll<HTMLInputElement | HTMLTextAreaElement | HTMLButtonElement | HTMLSelectElement>(
    'input, textarea, select, button')) {
    if (el.closest('.spectro-section') || el.id === 'spectro-btn') continue   // viewing aids stay usable
    el.disabled = n > 0
  }
  readOnlyNote.textContent = n === of
    ? `🔒 Read-only — ${of === 1 ? 'this file is' : `these ${of.toLocaleString()} files are`} on a read-only folder and can't be changed.`
    : `🔒 ${n.toLocaleString()} of ${of.toLocaleString()} selected tracks are read-only and can't be changed. Deselect them to save.`
  saveBtn.hidden = n > 0
}

// Album artist stays one string: players group albums by it.
const CHIP_FIELDS = { artist: 'artists', genre: 'genres', composer: 'composers' } as const
type ChipField = keyof typeof CHIP_FIELDS
const valueChips = new Map<ChipField, ValueChips>()
for (const [field, noun] of Object.entries(CHIP_FIELDS) as [ChipField, string][]) {
  const chips = new ValueChips(noun)
  valueChips.set(field, chips)
  ;(tagForm.elements.namedItem(field) as HTMLInputElement).closest('.field-label')!.after(chips.el)
}
const editorTitle    = document.getElementById('editor-title')!
const bulkActions    = document.getElementById('bulk-actions')!
const lyricsLookupBtn = document.getElementById('lyrics-lookup-btn') as HTMLButtonElement
const lyricsSearchBtn = document.getElementById('lyrics-search-btn') as HTMLButtonElement
const selectionCount = document.getElementById('selection-count')!
const searchEl       = document.getElementById('search') as HTMLInputElement
const searchModeBtns = [...document.querySelectorAll<HTMLButtonElement>('[data-qmode]')]
const searchRootBtn = document.getElementById('search-root') as HTMLButtonElement
const scanBtn        = document.getElementById('scan-btn') as HTMLButtonElement
const scanStatusEl   = document.getElementById('scan-status')!
const colPickerBtn   = document.getElementById('col-picker-btn')!
const colPickerEl    = document.getElementById('col-picker')!
const albumGridEl    = document.getElementById('album-grid')!
const tableWrapEl    = document.querySelector<HTMLElement>('.table-wrap')!
const viewListBtn    = document.getElementById('view-list-btn')!
const viewAlbumsBtn  = document.getElementById('view-albums-btn')!
const coverImg         = document.getElementById('cover-img') as HTMLImageElement
const coverPlaceholder = document.getElementById('cover-placeholder')!
const playerEl         = document.getElementById('player') as HTMLAudioElement
const editorRenamePreviewEl = document.getElementById('editor-rename-preview')!
const spectroSection   = document.getElementById('spectro-section')!
const spectroBtn       = document.getElementById('spectro-btn') as HTMLButtonElement
const spectroWrap      = document.getElementById('spectro-wrap')!
const spectroImg       = document.getElementById('spectro-img') as HTMLImageElement
const spectroStatus    = document.getElementById('spectro-status')!
const spectroPopout    = document.getElementById('spectro-popout') as HTMLButtonElement
const sidebarEl        = document.querySelector<HTMLElement>('.sidebar')!
const editorResizer    = document.getElementById('editor-resizer')!
let spectrogramAvailable = false

// Rename settings mirrored client-side for the editor's live save-path preview.
let renameOnSave = false
let renameTemplate = ''
let stageChanges = true
let lyricsRetryDays = 30          // Settings → LRCLIB: not-found lookups are due again after this
const lookupBtn        = document.getElementById('lookup-btn') as HTMLButtonElement
const lookupPanel      = document.getElementById('lookup-panel')!
const lookupResults    = document.getElementById('lookup-results')!
const qualityListEl    = document.getElementById('quality-list')!
const normalizeCaseBtn  = document.getElementById('normalize-case-btn') as HTMLButtonElement
const autonumberBtn     = document.getElementById('autonumber-btn') as HTMLButtonElement
const findReplaceBtn    = document.getElementById('find-replace-btn') as HTMLButtonElement
const removeTracksBtn   = document.getElementById('remove-tracks-btn') as HTMLButtonElement
const deleteFilesBtn    = document.getElementById('delete-files-btn') as HTMLButtonElement
const replaygainBtn     = document.getElementById('replaygain-btn') as HTMLButtonElement
const selectionBar     = document.getElementById('selection-bar')!
const mbAlbumBtn       = document.getElementById('mb-album-btn')!
const inferBtn         = document.getElementById('infer-btn') as HTMLButtonElement
const exportM3uBtn     = document.getElementById('export-m3u-btn') as HTMLButtonElement
const undoBtn          = document.getElementById('undo-btn') as HTMLButtonElement
const reviewBtn        = document.getElementById('review-btn') as HTMLButtonElement
const selectViewBtn    = document.getElementById('select-view-btn') as HTMLButtonElement
const moveFolderBtn    = document.getElementById('move-folder-btn') as HTMLButtonElement
const renameFolderBtn  = document.getElementById('rename-folder-btn') as HTMLButtonElement

// Whether the server has a ReplayGain tool available (set at init)
let replaygainAvailable = false

// ─── Helpers ──────────────────────────────────────────────────────────────────

function coverUrl(trackId: number): string {
  return `/api/covers/${trackId}${state.coverBust ? '?v=' + state.coverBust : ''}`
}

function selectAll(): HTMLInputElement | null {
  return document.getElementById('select-all') as HTMLInputElement | null
}

// ─── Sidebar tabs ─────────────────────────────────────────────────────────────

function renderSidebarTabs() {
  document.querySelectorAll<HTMLButtonElement>('.stab').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.mode === state.sidebarMode)
  })
  document.getElementById('panel-tags')!.hidden    = state.sidebarMode !== 'tags'
  document.getElementById('panel-files')!.hidden   = state.sidebarMode !== 'files'
  document.getElementById('panel-quality')!.hidden = state.sidebarMode !== 'quality'
  document.getElementById('panel-groups')!.hidden  = state.sidebarMode !== 'groups'
}

// ─── Groups panel ─────────────────────────────────────────────────────────────
// Your groups (core/groups.py): tracks in any of them, each one, and those in none.
const groupListEl = document.getElementById('group-list')!

async function renderGroupsPanel() {
  let groups, sum
  try { [groups, sum] = await Promise.all([api.groups.list(), api.groups.summary()]) } catch (e) {
    groupListEl.innerHTML = `<li class="nav-item">${esc(String(e))}</li>`; return
  }
  const row = (id: string, label: string, n: number, cls = '') =>
    `<li class="nav-item group-item${cls}${(state.selectedGroup ?? '*') === id ? ' active' : ''}" data-group="${esc(id)}">
       <span class="nav-label">${label}</span><span class="nav-count">${n.toLocaleString()}</span></li>`
  groupListEl.innerHTML = groups.length
    ? row('*', 'In any group', sum.any, ' group-all') + groups.map(g => row(g.id, esc(g.name), g.tracks)).join('') + row('-', '<span class="ma-dim">In no group</span>', sum.none, ' group-none-row')
    : '<li class="nav-item ma-dim group-empty">No groups yet. Make one in Settings → Groups, then put tracks in with Files ▾ → Groups….</li>'
}

groupListEl.addEventListener('click', async (e) => {
  const li = (e.target as HTMLElement).closest<HTMLElement>('[data-group]')
  if (!li) return
  state.selectedGroup = li.dataset.group === '*' ? null : li.dataset.group!
  state.selectedIds.clear(); state.offset = 0
  await renderGroupsPanel()
  await loadTracks()
  renderEditor()
})

// ─── Tags panel ───────────────────────────────────────────────────────────────

function navRow(cls: string, arrow: 'open' | 'closed' | 'none', label: string, count?: number | string, sub?: string): HTMLLIElement {
  const li = document.createElement('li')
  li.className = 'nav-item ' + cls
  const a = arrow === 'none' ? '' : (arrow === 'open' ? '▾' : '▸')
  li.innerHTML = `
    <span class="nav-arrow${arrow === 'none' ? ' nav-arrow-empty' : ''}" data-toggle="1">${a}</span>
    <span class="nav-label">${label}</span>
    ${count !== undefined ? `<span class="nav-count">${sub ? `<span class="nav-sub">${sub} · </span>` : ''}${count.toLocaleString()}</span>` : ''}`
  return li
}

const fieldLabel = (f: string) => BROWSE_TAGS.find(t => t.field === f)?.label ?? f
/** "3 albums", "1 album artist". */
const countOf = (n: number, f: string) => `${n.toLocaleString()} ${fieldLabel(f).toLowerCase()}${n === 1 ? '' : 's'}`
const parsePath = (key: string): TagStep[] => (JSON.parse(key) as string[][]).map(([field, value]) => ({ field, value }))
let editingPath: string | null = null   // the top tag whose browse path is open for editing

function renderTagsPanel() {
  artistListEl.innerHTML = ''
  const selected = pathKey(state.tagPath)

  // All tracks
  const allLi = document.createElement('li')
  allLi.className = 'nav-item nav-all' + (state.tagPath.length ? '' : ' active')
  allLi.dataset.all = '1'
  allLi.innerHTML = `<span class="nav-icon">♪</span><span class="nav-label">All tracks</span>`
  artistListEl.appendChild(allLi)

  for (const { field, label } of BROWSE_TAGS) {
    const open = state.expandedTags.has(field)
    const values = state.tagValues.get(field)
    const chain = state.browsePaths[field] ?? []
    const header = navRow('nav-tag', values && !values.length ? 'none' : (open ? 'open' : 'closed'),
                          esc(label), values ? countOf(values.length, field) : undefined)
    header.dataset.tag = field
    header.querySelector('.nav-label')!.insertAdjacentHTML('beforeend',
      chain.map(f => `<span class="nav-chain"> › ${esc(fieldLabel(f))}</span>`).join(''))
    header.querySelector('.nav-label')!.insertAdjacentHTML('afterend',
      `<button type="button" class="nav-path-btn" data-edit-path="1" aria-pressed="${editingPath === field}"
        title="Choose the tags to browse down through under ${esc(label)}">✎</button>`)
    artistListEl.appendChild(header)
    if (editingPath === field) artistListEl.appendChild(pathEditor(field))
    if (open && values) renderLevel(field, [], values, selected)
  }
}

/** One level of a tag's tree: `values` of the tag at this depth, under `parent`. */
function renderLevel(top: string, parent: TagStep[], values: TagValue[], selected: string) {
  const chain = state.browsePaths[top] ?? []
  const field = parent.length ? chain[parent.length - 1] : top
  const childField = chain[parent.length]
  for (const v of values) {
    const path = [...parent, { field, value: v.value }]
    const key = pathKey(path)
    const expanded = !!childField && state.expandedNodes.has(key)
    const sub = childField && v.child_count !== undefined ? countOf(v.child_count, childField) : undefined
    // The album view counts albums; the track view, tracks.
    const albums = state.viewMode === 'albums' && v.album_count !== undefined
    const li = navRow('nav-value' + (key === selected ? ' active' : ''),
                      childField ? (expanded ? 'open' : 'closed') : 'none',
                      v.value ? esc(v.value) : '<span class="nav-none">(none)</span>', albums ? v.album_count : v.track_count, sub)
    li.title = `${sub ? sub + ', ' : ''}${v.album_count !== undefined ? plural(v.album_count, 'album') + ', ' : ''}${plural(v.track_count, 'track')}`
    li.style.paddingLeft = `${26 + 16 * parent.length}px`
    li.dataset.path = key
    artistListEl.appendChild(li)
    const kids = state.nodeValues.get(key)
    if (expanded && kids) renderLevel(top, path, kids, selected)
  }
}

/** Under a tag: the tags its values open to, in order. Drag to add or reorder, × to remove. */
function pathEditor(top: string): HTMLLIElement {
  const chain = state.browsePaths[top] ?? []
  const free = BROWSE_TAGS.filter(t => t.field !== top && !chain.includes(t.field))
  const li = document.createElement('li')
  li.className = 'path-editor'
  li.dataset.top = top
  li.innerHTML = `
    <div class="path-chain" data-zone="chain" title="Drop a tag here; drag to reorder">
      <span class="path-root">${esc(fieldLabel(top))}</span>
      ${chain.map(f => `<span class="path-sep">›</span><span class="path-chip" draggable="true" data-field="${f}">${esc(fieldLabel(f))}<button
        type="button" class="path-x" data-remove="${f}" title="Stop browsing by ${esc(fieldLabel(f))}">×</button></span>`).join('')}
      ${chain.length ? '' : '<span class="path-hint">drag a tag here</span>'}
    </div>
    <div class="path-free" data-zone="free">${free.length
      ? free.map(t => `<span class="path-chip path-chip-free" draggable="true" data-field="${t.field}"
          title="Drag into the path above (or click to add it at the end)">${esc(t.label)}</span>`).join('')
      : '<span class="path-hint">every tag is in the path</span>'}</div>`
  return li
}

/** Children of an open node, fetched once (forgotten by loadLibrary after a write). */
async function loadNodeValues(path: TagStep[]) {
  const key = pathKey(path)
  const field = (state.browsePaths[path[0].field] ?? [])[path.length - 1]
  if (!field || state.nodeValues.has(key)) return
  try {
    state.nodeValues.set(key, await api.library.tagValues(field, key, (state.browsePaths[path[0].field] ?? [])[path.length]))
  } catch (e) {
    toast(`Failed to load ${fieldLabel(field)} values: ${e}`, 'error')
  }
}

/** Open the tree down to `path` (its tag, then each node above it) and load what that shows. */
async function openPath(path: TagStep[]) {
  if (!path.length) return
  const top = path[0].field
  state.expandedTags.add(top)
  if (!state.tagValues.has(top)) await loadTagValues(top)
  const chain = state.browsePaths[top] ?? []
  for (let i = 1; i < path.length && chain[i - 1] === path[i].field; i++) {
    state.expandedNodes.add(pathKey(path.slice(0, i)))
    await loadNodeValues(path.slice(0, i))
  }
}

async function saveBrowsePath(top: string, chain: string[]) {
  const before = state.browsePaths
  state.browsePaths = { ...before, [top]: chain }
  // Nodes under this tag now open to other tags.
  for (const k of [...state.expandedNodes]) if (parsePath(k)[0].field === top) state.expandedNodes.delete(k)
  for (const k of [...state.nodeValues.keys()]) if (parsePath(k)[0].field === top) state.nodeValues.delete(k)
  state.tagValues.delete(top)   // its counts are of the old next tag
  if (state.expandedTags.has(top)) await loadTagValues(top)
  renderTagsPanel()
  try {
    state.browsePaths = (await api.settings.update({ browse_paths: state.browsePaths })).browse_paths
  } catch (e) {
    state.browsePaths = before
    renderTagsPanel()
    toast(`Couldn't save the browse path: ${e}`, 'error')
  }
}

async function loadTagValues(field: string) {
  try {
    state.tagValues.set(field, await api.library.tagValues(field, undefined, state.browsePaths[field]?.[0]))
  } catch (e) {
    toast(`Failed to load ${field} values: ${e}`, 'error')
  }
}

// ─── Files panel ─────────────────────────────────────────────────────────────

function renderFilesPanel() {
  const ul = document.createElement('ul')
  ul.className = 'tree-list'

  const allLi = document.createElement('li')
  const allRow = document.createElement('div')
  allRow.className = 'tree-row tree-all' + (!state.selectedDirectory ? ' active' : '')
  allRow.dataset.path = ''
  allRow.innerHTML = `<span class="tree-icon">♪</span><span class="tree-label">All tracks</span>`
  allLi.appendChild(allRow)
  ul.appendChild(allLi)

  if (state.rootNode) ul.appendChild(renderDirNode(state.rootNode, 0))

  dirTreeEl.innerHTML = ''
  dirTreeEl.appendChild(ul)
  updateScanBtns()
}

function renderDirNode(node: DirNode, depth: number): HTMLElement {
  const li = document.createElement('li')
  const row = document.createElement('div')
  row.className = 'tree-row' + (state.selectedDirectory === node.path ? ' active' : '')
  row.dataset.path = node.path
  row.draggable = isMovableFolder(node.path)
  row.style.paddingLeft = `${12 + depth * 14}px`

  const arrow = document.createElement('span')
  arrow.className = 'tree-arrow'
  if (node.loading) {
    arrow.textContent = '…'
    arrow.className += ' tree-arrow-loading'
  } else if (node.children === null ? node.hasDirs !== false : node.children.length > 0) {
    arrow.textContent = node.expanded ? '▾' : '▸'
    arrow.dataset.toggle = '1'
  } else {
    arrow.className += ' tree-arrow-empty'
  }

  const icon  = document.createElement('span')
  icon.className = 'tree-icon'
  icon.textContent = node.expanded ? '📂' : '📁'

  const label = document.createElement('span')
  label.className = 'tree-label'
  label.textContent = node.name

  // Audio tggr can't read: a folder with only that looks empty and can't be cleaned up -- say why.
  if (node.unreadable) {
    const n = node.unreadable, files = `${n} audio file${n !== 1 ? 's' : ''} tggr can't read (WAV, WMA, iTunes DRM…)`
    if (!node.tracks) {
      row.classList.add('tree-unreadable')
      row.title = `${node.name}: only ${files}, so it shows no tracks, and Clean up won't remove it.\n` +
        `Click it to see each file and what to do (WAV and WMA: Clean up → Convert audio).`
    } else {
      row.title = `${node.name}: also ${files}. Click it to see them, greyed, after the tracks.`
    }
  }

  row.append(arrow, icon, label)
  li.appendChild(row)

  if (node.expanded && node.children?.length) {
    const childUl = document.createElement('ul')
    childUl.className = 'tree-list'
    for (const child of node.children) childUl.appendChild(renderDirNode(child, depth + 1))
    li.appendChild(childUl)
  }

  return li
}

// ─── Quality panel ────────────────────────────────────────────────────────────

async function renderQualityPanel() {
  if (!state.qualityIssues) {
    qualityListEl.innerHTML = '<li class="nav-item" style="color:var(--text-muted);font-size:12px;padding:10px 12px">Loading…</li>'
    try {
      state.qualityIssues = await api.library.issues()
    } catch (e) {
      toast(`Failed to load quality report: ${e}`, 'error')
      return
    }
  }

  qualityListEl.innerHTML = ''
  let group: string | undefined
  const issues = state.qualityIssues
  for (const issue of QUALITY_ISSUES) {
    // Every check is listed, with its switch. One that's off isn't run with the
    // panel: its last count shows dimmed, and ↻ runs it now.
    const e = issues[issue.key]
    const off = !!e?.off
    const count = state.viewMode === 'albums' ? e?.albums : e?.tracks   // the album view counts albums
    if (issue.group && issue.group !== group) {
      const h = document.createElement('li')
      h.className = 'quality-group'
      h.textContent = issue.group
      qualityListEl.appendChild(h)
    }
    group = issue.group
    const li = document.createElement('li')
    li.className = 'nav-item quality-issue-item' + (state.selectedIssue === issue.key ? ' active' : '')
      + (off ? ' quality-off' : '') + (!count ? ' quality-zero' : '')
    li.dataset.issue = issue.key
    li.title = count == null ? 'Not checked yet — ↻ checks it now'
      : `${plural(e.tracks ?? 0, 'track')} in ${plural(e.albums ?? 0, 'album')}` + (off ? ` · last checked ${checkedAt(e.at)}` : '')
    li.innerHTML = `
      <button type="button" class="q-switch" data-q-switch aria-pressed="${!off}" title="${off ? 'Off: not run with the panel (it\'s slow on a big library). Click to turn it on' : 'On: run each time the panel opens or the library changes. Click to turn it off'}" aria-label="${esc(issue.label)} on"></button>
      <span class="quality-issue-dot${issue.warn ? ' quality-issue-dot-warn' : ''}"></span>
      <span class="nav-label">${issue.label}</span>
      ${VIEW_SETTINGS.has(issue.key) ? `<button type="button" class="q-gear" data-q-gear title="What this view counts" aria-label="${esc(issue.label)} settings">${ICON.gear}</button>` : ''}
      ${off ? '<button type="button" class="q-run" data-q-run title="Check it now and keep the count">↻</button>' : ''}
      <span class="nav-count">${count == null ? '–' : count}</span>
    `
    qualityListEl.appendChild(li)
  }
}

/** What a Quality view counts: tracks looked up with nothing found (all, or tried before a day), and for lyrics instrumental ones. */
interface ViewSpec {
  issue: IssueKey; title: string; nf: string; nfKey: 'lyrics_view_not_found' | 'mb_view_not_found' | 'sources_view_not_found'
  beforeKey: 'lyrics_view_not_found_before' | 'mb_view_not_found_before' | 'sources_view_not_found_before'; instr?: boolean
}
const VIEW_SPECS: ViewSpec[] = [
  { issue: 'missing_lyrics', title: 'Missing lyrics', nf: 'looked up, LRCLIB had nothing', instr: true,
    nfKey: 'lyrics_view_not_found', beforeKey: 'lyrics_view_not_found_before' },
  { issue: 'mb_no_album', title: 'MusicBrainz: No album ID', nf: 'no release found, or marked not on MusicBrainz',
    nfKey: 'mb_view_not_found', beforeKey: 'mb_view_not_found_before' },
  { issue: 'covers_no_source', title: 'Cover art: No cover source', nf: 'looked up on Deezer / iTunes, nothing right found',
    nfKey: 'sources_view_not_found', beforeKey: 'sources_view_not_found_before' },
]
/** Quality views with their own settings (the ⚙ after the name). */
const VIEW_SETTINGS = new Map<string, () => void>(VIEW_SPECS.map(v => [v.issue, () => void openViewSettings(v)]))
VIEW_SETTINGS.set('duplicate_tracks', () => void openDuplicateSettings())

/**
 * Duplicate tracks ⚙: how likely (%) two copies must be the same recording to
 * count, and which libraries' copies are kept first (pressed = kept first, in
 * the order shown; ↑ moves one up). Staged until Save.
 */
async function openDuplicateSettings() {
  let s: AppSettings, libs: { path: string; name: string }[]
  try { [s, libs] = await Promise.all([api.settings.get(), api.settings.libraries()]) } catch (e) { toast(`Failed: ${errText(e)}`, 'error'); return }
  const keep = (s.duplicate_keep_libraries ?? []).filter(p => libs.some(l => l.path === p))
  const both = s.duplicate_keep_both ?? []
  const dropBoth = new Set<number>()            // staged: forgotten on Save
  const overlay = document.createElement('div')
  overlay.className = 'modal-overlay'
  overlay.innerHTML = `
    <div class="modal-card view-settings">
      <div class="modal-title">Duplicate tracks: what it counts</div>
      <div class="vs-row"><span>Copies at least</span>
        <input type="number" id="vs-dup-min" min="1" max="99" step="1" value="${s.duplicate_min_likelihood ?? 60}" style="width:4.5em" />
        <span>% likely to be the same recording</span></div>
      <div class="al-dim vs-help">Same title, artist and length: 70–80% (+10 on the same album; 25% when their MusicBrainz recordings differ).
        Same MusicBrainz recording: 97%. Same sound (fingerprints): 70–99%. Kinds that agree add up.</div>
      <div class="vs-row"><span>Keep copies in these libraries first</span></div>
      <div class="vs-libs" id="vs-libs"></div>
      <div class="al-dim vs-help">Press a library to keep its copies over the others' (a Lidarr root belongs first: Lidarr re-fetches what goes missing there). Then the copy in the fuller album, then quality.</div>
      <div class="vs-row"><span>Albums kept as both</span>
        <button type="button" class="btn btn-link btn-sm" id="vs-both-all" ${both.length ? '' : 'disabled'} title="Forget them all (on Save): they count as duplicates again">reset all</button></div>
      <div class="vs-both" id="vs-both"></div>
      <div class="modal-actions">
        <button type="button" class="btn btn-ghost" id="vs-cancel">Cancel</button>
        <button type="button" class="btn btn-primary" id="vs-save">Save</button>
      </div>
    </div>`
  document.body.appendChild(overlay)
  const q = <T extends HTMLElement>(sel: string) => overlay.querySelector<T>(sel)!
  const renderLibs = () => {
    const ordered = [...keep.map(p => libs.find(l => l.path === p)!), ...libs.filter(l => !keep.includes(l.path))]
    q('#vs-libs').innerHTML = ordered.map(l => {
      const at = keep.indexOf(l.path)
      return `<div class="vs-lib"><button type="button" class="tog" data-keep-lib="${esc(l.path)}" aria-pressed="${at >= 0}" title="${esc(l.path)}">${at >= 0 ? `${at + 1}. ` : ''}${esc(l.name)}</button>
        <button type="button" class="btn btn-ghost btn-icon btn-sm" data-up-lib="${esc(l.path)}" title="Keep before the one above" ${at > 0 ? '' : 'disabled'}>↑</button></div>`
    }).join('')
  }
  q('#vs-libs').addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest<HTMLElement>('button')
    if (!b) return
    const p = b.dataset.keepLib ?? b.dataset.upLib!
    const at = keep.indexOf(p)
    if (b.dataset.keepLib) { if (at >= 0) keep.splice(at, 1); else keep.push(p) }
    else if (at > 0) { keep.splice(at, 1); keep.splice(at - 1, 0, p) }
    renderLibs()
  })
  renderLibs()
  const renderBoth = () => {
    q('#vs-both').innerHTML = both.length ? both.map((ds, i) => {
      const off = dropBoth.has(i)
      return `<div class="vs-both-row${off ? ' vs-both-off' : ''}" title="${esc(ds.join('\n'))}">
        <span>${ds.map(d => esc(d.split('/').filter(Boolean).slice(-2).join('/'))).join(' <span class="al-dim">↔</span> ')}</span>
        <button type="button" class="btn btn-ghost btn-icon btn-sm" data-both="${i}" aria-pressed="${off}" title="${off ? 'Keep it as both' : 'Forget (on Save): they count as duplicates again'}">${off ? '↺' : '✕'}</button></div>`
    }).join('') : '<div class="al-dim vs-help">None: Compare albums → Keep both adds them.</div>'
  }
  q('#vs-both').addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest<HTMLElement>('[data-both]')
    if (!b) return
    const i = Number(b.dataset.both)
    if (dropBoth.has(i)) dropBoth.delete(i); else dropBoth.add(i)
    renderBoth()
  })
  q('#vs-both-all').addEventListener('click', () => { both.forEach((_, i) => dropBoth.add(i)); renderBoth() })
  renderBoth()
  const close = () => overlay.remove()
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })
  q('#vs-cancel').addEventListener('click', close)
  q('#vs-save').addEventListener('click', async () => {
    const n = Math.round(Number(q<HTMLInputElement>('#vs-dup-min').value))
    if (!(n >= 1 && n <= 99)) { toast('Pick 1–99%', 'error'); return }
    try { await api.settings.update({ duplicate_min_likelihood: n, duplicate_keep_libraries: keep,
      ...(dropBoth.size ? { duplicate_keep_both: both.filter((_, i) => !dropBoth.has(i)) } : {}) }) } catch (e) { toast(`Failed: ${errText(e)}`, 'error'); return }
    close()
    state.qualityIssues = null
    state.offset = 0
    await renderQualityPanel()
    await loadTracks()
  })
}

async function openViewSettings(v: ViewSpec) {
  let s: AppSettings
  try { s = await api.settings.get() } catch (e) { toast(`Failed: ${errText(e)}`, 'error'); return }
  let instr = s.lyrics_view_instrumental, nf = s[v.nfKey]
  const overlay = document.createElement('div')
  overlay.className = 'modal-overlay'
  overlay.innerHTML = `
    <div class="modal-card view-settings">
      <div class="modal-title">${esc(v.title)}: what it counts</div>
      ${v.instr ? `<div class="vs-row"><button type="button" class="q-switch" id="vs-instr"></button>
        <span>Instrumental tracks <span class="al-dim">(LRCLIB said instrumental)</span></span></div>` : ''}
      <div class="vs-row"><button type="button" class="q-switch" id="vs-nf"></button>
        <span>Not found <span class="al-dim">(${esc(v.nf)})</span></span></div>
      <div class="vs-row vs-sub" id="vs-before-row"><span>only if last tried before</span>
        <input type="date" id="vs-before" value="${esc(s[v.beforeKey])}" />
        <button type="button" class="btn btn-link btn-sm" id="vs-before-clear" title="Count every not-found track">any time</button></div>
      <div class="modal-actions">
        <button type="button" class="btn btn-ghost" id="vs-cancel">Cancel</button>
        <button type="button" class="btn btn-primary" id="vs-save">Save</button>
      </div>
    </div>`
  document.body.appendChild(overlay)
  const q = <T extends HTMLElement>(sel: string) => overlay.querySelector<T>(sel)
  const before = q<HTMLInputElement>('#vs-before')!
  const paint = () => {
    const i = q('#vs-instr')
    if (i) {
      i.setAttribute('aria-pressed', String(instr))
      i.title = instr ? 'Counted: click to leave instrumental tracks out' : 'Left out: click to count instrumental tracks'
    }
    q('#vs-nf')!.setAttribute('aria-pressed', String(nf))
    q('#vs-nf')!.title = nf ? 'Counted: click to leave not-found tracks out' : 'Left out: click to count not-found tracks'
    q('#vs-before-row')!.classList.toggle('vs-disabled', !nf)
    before.disabled = !nf
  }
  paint()
  q('#vs-instr')?.addEventListener('click', () => { instr = !instr; paint() })
  q('#vs-nf')!.addEventListener('click', () => { nf = !nf; paint() })
  q('#vs-before-clear')!.addEventListener('click', () => { before.value = '' })
  const close = () => overlay.remove()
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })
  q('#vs-cancel')!.addEventListener('click', close)
  q('#vs-save')!.addEventListener('click', async () => {
    const update: Partial<AppSettings> = { [v.nfKey]: nf, [v.beforeKey]: before.value }
    if (v.instr) update.lyrics_view_instrumental = instr
    try { await api.settings.update(update) } catch (e) { toast(`Failed: ${errText(e)}`, 'error'); return }
    close()
    state.qualityIssues = null
    state.offset = 0
    await renderQualityPanel()
    if (state.selectedIssue === v.issue) await loadTracks()
  })
}

/** Turn a check on or off for the panel (and the list's quality dots); saved at once. */
async function setQualityCheck(key: IssueKey, on: boolean) {
  const issues = state.qualityIssues
  if (!issues) return
  const off = QUALITY_ISSUES.filter(q => q.key === key ? !on : issues[q.key]?.off).map(q => q.key)
  try {
    const saved = await api.settings.update({ quality_off: off })
    setQualityOff(saved.quality_off)
    renderTracks()
    if (on) state.qualityIssues = null   // count it now
    else if (issues[key]) issues[key].off = true
    else issues[key] = { tracks: null, albums: null, at: null, off: true }
    await renderQualityPanel()
  } catch (err) { toast(`Failed: ${errText(err)}`, 'error') }
}

function checkedAt(at: number | null): string {
  return at ? new Date(at * 1000).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : 'never'
}

// ─── Album grid ───────────────────────────────────────────────────────────────

function getVisibleAlbums(): Album[] {
  const artist = state.tagPath[0]?.field === 'artist' ? state.tagPath[0].value : ''
  if (state.sidebarMode === 'tags' && artist) return state.albumsByArtist.get(artist) ?? []
  // Across artists, an album with an album artist is one tile, not one per track artist (compilations).
  const all: Album[] = []
  const byAlbumArtist = new Map<string, Album>()
  for (const albs of state.albumsByArtist.values()) for (const a of albs) {
    const key = JSON.stringify([a.album_artist, a.album])
    const m = a.album_artist ? byAlbumArtist.get(key) : undefined
    if (!m) {
      const copy = { ...a }
      if (a.album_artist) byAlbumArtist.set(key, copy)
      all.push(copy)
      continue
    }
    m.artist = null   // several track artists: the tile is the album artist's
    m.track_count += a.track_count
    m.staged += a.staged
    m.quality = { ...m.quality }
    for (const [k, n] of Object.entries(a.quality ?? {})) m.quality[k] = (m.quality[k] ?? 0) + n
    m.cover_track_id = Math.min(m.cover_track_id, a.cover_track_id)
  }
  const name = (a: Album) => (a.album_artist || a.artist || '').toLowerCase()
  return all.sort((a, b) => name(a).localeCompare(name(b)) || a.album.toLowerCase().localeCompare(b.album.toLowerCase()))
}

/** The track filter for a tile: its artist's tracks, or the album artist's for a merged one. */
function albumParams(a: Album): Record<string, string> {
  return a.artist === null
    ? { tag: 'album_artist', value: a.album_artist ?? '', album: a.album }
    : { artist: a.artist, album: a.album }
}

// Album views multi-select: Ctrl/⌘-click picks an album, Shift-click a range;
// their tracks become the selection (toolbar, editor). A plain click opens one.
const albumPicks = new Map<string, number[]>()   // album key -> its track ids
let albumAnchor: number | null = null

async function pickAlbum(e: MouseEvent, i: number, key: (j: number) => string, ids: (j: number) => Promise<number[]>) {
  const [lo, hi] = e.shiftKey && albumAnchor !== null ? [Math.min(albumAnchor, i), Math.max(albumAnchor, i)] : [i, i]
  const on = e.shiftKey || !albumPicks.has(key(i))
  const span = Array.from({ length: hi - lo + 1 }, (_, k) => lo + k)
  try {
    const got = on ? await Promise.all(span.map(ids)) : []
    span.forEach((j, k) => on ? albumPicks.set(key(j), got[k]) : albumPicks.delete(key(j)))
  } catch (err) { toast(`Select failed: ${errText(err)}`, 'error'); return }
  albumAnchor = i
  state.selectedIds = new Set([...albumPicks.values()].flat())
  if (on && span.some(j => !albumPicks.get(key(j))?.length)) toast('Read-only albums (and ones with no album name, in tiles) can\'t be selected', 'info')
  updateBulkBar()
  renderEditor()
}

function markAlbumPicks() {
  if (!state.selectedIds.size) { albumPicks.clear(); albumAnchor = null }
  document.querySelectorAll<HTMLElement>('[data-album-key]').forEach(el => {
    const on = albumPicks.has(el.dataset.albumKey!)
    el.classList.toggle('album-picked', on)
    const cb = el.querySelector<HTMLInputElement>('.album-check')
    if (cb) cb.checked = on
  })
  const all = albumListEl.querySelector<HTMLInputElement>('#album-select-all')
  if (all) {
    const keys = [...albumListEl.querySelectorAll<HTMLElement>('tr[data-album-key]')].map(r => r.dataset.albumKey!)
    const n = keys.filter(k => albumPicks.has(k)).length
    all.checked = n > 0 && n === keys.length
    all.indeterminate = n > 0 && n < keys.length
  }
}

const tileKey = (a: Album) => JSON.stringify(a.artist === null ? ['aa', a.album_artist, a.album] : [a.artist, a.album])

function makeAlbumCard(alb: Album, i: number, albums: Album[]): HTMLElement {
  const card = document.createElement('div')
  card.className = 'album-card'
  card.dataset.albumKey = tileKey(alb)
  card.classList.toggle('album-picked', albumPicks.has(tileKey(alb)))
  card.classList.toggle('album-staged', alb.staged > 0)
  card.title = 'Click to open · the box (or Ctrl/⌘-click) selects, Shift-click a range'
  const artistDisplay = esc(alb.album_artist || alb.artist || '(Unknown Artist)')
  card.innerHTML = `
    <div class="album-cover-wrap">
      <input type="checkbox" class="album-check" ${albumPicks.has(tileKey(alb)) ? 'checked' : ''} aria-label="Select this album" />
      <img class="album-cover" loading="lazy" src="${coverUrl(alb.cover_track_id)}" alt="${esc(alb.album || '')}" />
      ${(() => { const q = albumQuality(alb.quality ?? {}, alb.track_count); return `<span class="quality-dot quality-dot-${q.rating} album-tile-dot" title="${esc(q.title)}"></span>` })()}
      <div class="album-cover-placeholder">♪</div>
      ${alb.staged ? `<span class="album-staged-badge" title="${plural(alb.staged, 'track')} staged to change or move — Review to write">✎ ${alb.staged}</span>` : ''}
    </div>
    <div class="album-info">
      <div class="album-title">${esc(alb.album || '(Unknown Album)')}</div>
      <div class="album-artist">${artistDisplay}</div>
      <div class="album-count">${alb.track_count} track${alb.track_count !== 1 ? 's' : ''}</div>
    </div>
  `
  const img = card.querySelector<HTMLImageElement>('.album-cover')!
  const placeholder = card.querySelector<HTMLElement>('.album-cover-placeholder')!
  img.addEventListener('error', () => { img.style.display = 'none'; placeholder.style.display = 'flex' })
  img.addEventListener('load',  () => { img.style.display = 'block'; placeholder.style.display = 'none' })
  card.addEventListener('click', (e) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || (e.target as HTMLElement).closest('.album-check')) {
      pickAlbum(e, i, j => tileKey(albums[j]), async j => albums[j].album
        ? (await api.library.trackIds(albumParams(albums[j]))).ids : [])
      return
    }
    albumPicks.clear()
    state.viewMode = 'list'
    renderViewMode()
    if (alb.artist === null) navigateToAlbumArtist(alb.album_artist ?? '', alb.album)
    else navigateTo(alb.artist, alb.album)
  })
  return card
}

// Render album cards in batches, appending more as the user scrolls, so a
// library with thousands of albums doesn't build every card up front.
const ALBUM_BATCH = 60
let albumObserver: IntersectionObserver | null = null

function renderAlbumGrid() {
  albumObserver?.disconnect()
  albumGridEl.innerHTML = ''
  const all = getVisibleAlbums()
  albumPageFor('tiles' + JSON.stringify([state.sidebarMode, state.tagPath, state.query, state.selectedDirectory, state.selectedIssue]), all.length)
  const first = albumPage.offset
  const albums = all.slice(first, first + state.pageSize)

  if (!albums.length) {
    albumGridEl.innerHTML = '<div class="album-empty">No albums found.</div>'
    return
  }

  const sentinel = document.createElement('div')
  sentinel.className = 'album-sentinel'
  albumGridEl.appendChild(sentinel)

  let rendered = 0
  const renderMore = () => {
    const next = albums.slice(rendered, rendered + ALBUM_BATCH)
    next.forEach((alb, k) => albumGridEl.insertBefore(makeAlbumCard(alb, first + rendered + k, all), sentinel))
    rendered += next.length
    if (rendered >= albums.length) { albumObserver?.disconnect(); sentinel.remove() }
  }
  renderMore()

  if (rendered < albums.length) {
    albumObserver = new IntersectionObserver(
      entries => { if (entries.some(e => e.isIntersecting)) renderMore() },
      { root: albumGridEl, rootMargin: '600px' },
    )
    albumObserver.observe(sentinel)
  }
}

// ─── Album list (default album view) ─────────────────────────────────────────
// One row per folder + album in the current view (same filters as the track
// list), with tracks present vs expected and every tag the tracks share.

const albumListEl = document.getElementById('album-list')!
const albumStyleEl = document.getElementById('album-style')!
let albumStyle: 'list' | 'tiles' = 'list'
try { if (localStorage.getItem('tggr.albumStyle') === 'tiles') albumStyle = 'tiles' } catch { /* storage blocked */ }

function renderAlbumView() { if (albumStyle === 'list') renderAlbumList(); else renderAlbumGrid() }

const listKey = (r: AlbumRow) => JSON.stringify([r.directory, r.album])

// Album list cover column: drag its edge to size the covers (rows follow). Remembered per browser.
const COVER_MIN = 28, COVER_MAX = 300
let albumCover = COVER_MIN
try { albumCover = Math.min(COVER_MAX, Math.max(COVER_MIN, Number(localStorage.getItem('tggr.albumCover')) || COVER_MIN)) } catch { /* storage blocked */ }
const setAlbumCover = (px: number) => {
  albumCover = Math.round(Math.min(COVER_MAX, Math.max(COVER_MIN, px)))
  albumListEl.style.setProperty('--al-cover', `${albumCover}px`)
}
setAlbumCover(albumCover)
albumListEl.addEventListener('mousedown', (e) => {
  if (!(e.target as HTMLElement).closest('[data-al-cover-resize]')) return
  e.preventDefault(); e.stopPropagation()
  const x0 = e.clientX, w0 = albumCover
  document.body.classList.add('col-resizing')
  const move = (ev: MouseEvent) => setAlbumCover(w0 + ev.clientX - x0)
  const up = () => {
    document.removeEventListener('mousemove', move); document.removeEventListener('mouseup', up)
    document.body.classList.remove('col-resizing')
    try { localStorage.setItem('tggr.albumCover', String(albumCover)) } catch { /* storage blocked */ }
  }
  document.addEventListener('mousemove', move); document.addEventListener('mouseup', up)
})
albumListEl.addEventListener('dblclick', (e) => {
  if (!(e.target as HTMLElement).closest('[data-al-cover-resize]')) return
  setAlbumCover(COVER_MIN)
  try { localStorage.removeItem('tggr.albumCover') } catch { /* storage blocked */ }
})

// Album list columns: which ones (Columns menu, album view) and their widths,
// both apart from the track view's. Same behaviour as the track table: the
// first drag freezes every column at its width, double-click resets.
let albumCols = loadAlbumCols()
let albumColWidths = loadAlbumColWidths()
const albumThs = () => [...albumListEl.querySelectorAll<HTMLTableCellElement>('thead th')]
function applyAlbumColWidths() {
  const table = albumListEl.querySelector<HTMLTableElement>('table.album-table')
  if (!table) return
  const ths = albumThs()
  if (!Object.keys(albumColWidths).length) {
    table.style.tableLayout = ''; table.style.width = ''; table.classList.remove('al-sized')
    ths.forEach(th => { th.style.width = '' })
    return
  }
  // Quality, check and cover keep their measured size (cover follows its own grip).
  const ws = ths.map(th => (th.dataset.alCol && albumColWidths[th.dataset.alCol]) || Math.round(th.getBoundingClientRect().width) || 80)
  ths.forEach((th, i) => { th.style.width = `${ws[i]}px` })
  table.classList.add('al-sized')
  table.style.tableLayout = 'fixed'
  table.style.width = `${ws.reduce((a, b) => a + b, 0)}px`
}
albumListEl.addEventListener('mousedown', (e) => {
  const grip = e.target as HTMLElement
  if (!grip.classList.contains('col-resizer') || grip.hasAttribute('data-al-cover-resize')) return
  e.preventDefault(); e.stopPropagation()
  const th = grip.parentElement as HTMLTableCellElement
  const key = th.dataset.alCol!
  if (!Object.keys(albumColWidths).length) {
    for (const h of albumThs()) if (h.dataset.alCol) albumColWidths[h.dataset.alCol] = Math.round(h.getBoundingClientRect().width)
    applyAlbumColWidths()
  }
  const x0 = e.clientX, w0 = th.getBoundingClientRect().width
  document.body.classList.add('col-resizing')
  const move = (ev: MouseEvent) => { albumColWidths[key] = Math.max(40, Math.round(w0 + ev.clientX - x0)); applyAlbumColWidths() }
  const up = () => {
    document.removeEventListener('mousemove', move); document.removeEventListener('mouseup', up)
    document.body.classList.remove('col-resizing')
    saveAlbumColWidths(albumColWidths)
  }
  document.addEventListener('mousemove', move); document.addEventListener('mouseup', up)
})
albumListEl.addEventListener('dblclick', (e) => {
  const grip = e.target as HTMLElement
  if (!grip.classList.contains('col-resizer') || grip.hasAttribute('data-al-cover-resize')) return
  albumColWidths = {}
  saveAlbumColWidths(albumColWidths)
  applyAlbumColWidths()
})

// Album paging (the pager under the list): a different set of albums starts at the first page.
const albumPage = { offset: 0, total: 0, sig: '' }
function albumPageFor(sig: string, total: number) {
  if (sig !== albumPage.sig) { albumPage.sig = sig; albumPage.offset = 0 }
  albumPage.total = total
  if (albumPage.offset >= total) albumPage.offset = Math.max(0, Math.floor((total - 1) / state.pageSize) * state.pageSize)
  renderPagination()
  setTopCount()          // the album count is known only now
}
let redrawAlbumList: (() => void) | null = null
/** Redraw the album view at the current page, without fetching again. */
function redrawAlbums() {
  if (albumStyle === 'list' && redrawAlbumList) redrawAlbumList()
  else if (albumStyle === 'tiles') renderAlbumGrid()
  albumListEl.scrollTop = 0; albumGridEl.scrollTop = 0
}

// Album list sort: a header click sorts by it, again reverses. Remembered per browser.
type AlbumSortKey = 'quality' | 'album' | 'artist' | 'tracks' | 'passing' | 'lookup' | 'discs' | 'year' | 'genre' | 'format' | 'folder'
let albumSort: { key: AlbumSortKey; dir: 1 | -1 } = { key: 'artist', dir: 1 }
try { const s = JSON.parse(localStorage.getItem('tggr.albumSort') ?? 'null'); if (s?.key) albumSort = s } catch { /* storage blocked */ }
const RANK = { good: 0, fair: 1, poor: 2 }
function albumSortValue(r: AlbumRow, k: AlbumSortKey): string | number {
  switch (k) {
    case 'quality': { const q = albumQuality(r.quality ?? {}, r.tracks); return RANK[q.rating] * 1e6 + q.failing }
    case 'album':   return r.album.toLowerCase()
    case 'artist':  return (r.album_artist || r.values.artist?.[0] || r.artist || '').toLowerCase()
    case 'tracks':  return r.tracks
    // nearly done first when descending; every track tried, then the oldest try, last
    case 'passing': return r.total ? (r.passing ?? 0) / r.total : 0
    case 'lookup':  return r.lookup ? (r.lookup.failing ? r.lookup.tried / r.lookup.failing : 2) * 1e10 - (r.lookup.last ?? 0) : 0
    case 'discs':   return r.discs
    case 'year':    return r.year ?? ''
    case 'genre':   return (r.genre ?? r.values.genre?.[0] ?? '').toLowerCase()
    case 'format':  return (r.format ?? '') + String(1e7 + (r.bitrate ?? 0))
    case 'folder':  return r.directory.toLowerCase()
  }
}

async function renderAlbumList(quiet = false) {
  if (!quiet) albumListEl.innerHTML = '<div class="album-empty">Loading albums…</div>'
  let fetched: AlbumRow[]
  try { fetched = await api.library.albumList(viewParams()) } catch (e) { albumListEl.innerHTML = `<div class="album-empty">${esc(String(e))}</div>`; return }
  void refreshReviewButton()
  albumPageFor('list' + JSON.stringify(viewParams()), fetched.length)
  if (!fetched.length) { albumListEl.innerHTML = '<div class="album-empty">No albums found.</div>'; return }
  keepListedPicks(fetched)
  redrawAlbumList = () => drawAlbumList(fetched)
  drawAlbumList(fetched)
}

// After an edit the list can lose albums (added to a group that ignores this
// check, tag filled in...). Picked albums no longer listed stop being selected,
// and a still-listed one keeps only its listed tracks: otherwise the next pick
// silently carries tracks you can't see.
function keepListedPicks(fetched: AlbumRow[]) {
  if (!albumPicks.size) return
  const listed = new Map(fetched.map(r => [listKey(r), r.ids]))
  for (const k of [...albumPicks.keys()]) {
    const ids = listed.get(k)
    if (ids?.length) albumPicks.set(k, ids); else albumPicks.delete(k)
  }
  state.selectedIds = new Set([...albumPicks.values()].flat())
  if (!albumPicks.size) albumAnchor = null
  updateBulkBar()
  renderEditor()
}

function drawAlbumList(fetched: AlbumRow[]) {
  const { key: sk, dir } = albumSort
  // Ties keep the server's order (album artist, album, folder).
  const rows = fetched.map((r, i) => ({ r, i })).sort((a, b) => {
    const x = albumSortValue(a.r, sk), y = albumSortValue(b.r, sk)
    return (x < y ? -1 : x > y ? 1 : 0) * dir || a.i - b.i
  }).map(o => o.r)
  const th = (k: AlbumSortKey, label: string, cls = '', title = '') =>
    `<th data-al-sort="${k}" class="al-sortable ${cls}"${title ? ` title="${esc(title)}"` : ''}>${label}${sk === k ? (dir === 1 ? ' ↑' : ' ↓') : ''}</th>`
  // A data column: sortable, resizable (grip), keyed for its saved width.
  const dth = (k: AlbumSortKey, label: string, cls = '', title = '') =>
    `<th data-al-sort="${k}" data-al-col="${k}" class="al-sortable ${cls}"${title ? ` title="${esc(title)}"` : ''}>${label}${sk === k ? (dir === 1 ? ' ↑' : ' ↓') : ''}<span class="col-resizer" title="Drag to resize · double-click to reset all widths"></span></th>`
  const hover = (r: AlbumRow, f: string) => esc(`Not the same on every track:\n${(r.values[f] ?? []).join('\n')}`)
  const v = (r: AlbumRow, f: keyof AlbumRow) => r.mixed.includes(f as string)
    ? `<span class="al-mixed" title="${hover(r, f as string)}">mixed</span>` : esc(String(r[f] ?? ''))
  // No album artist and the track artists differ: the most common one, "+N".
  const artist = (r: AlbumRow) => r.album_artist ? esc(r.album_artist)
    : r.mixed.includes('artist') ? `<span title="${hover(r, 'artist')}">${esc(r.values.artist?.[0] ?? '')} <span class="al-mixed">+${(r.values.artist?.length ?? 1) - 1}</span></span>`
    : esc(r.artist ?? '')
  const tracks = (r: AlbumRow) => {
    if (r.expected == null) return `${r.tracks}`
    const from = r.expected_from === 'musicbrainz' ? 'its MusicBrainz release' : '“n/N” track numbers'
    // MusicBrainz knows which ones: the count is of positions, not files (a duplicate isn't a track found).
    const short = r.missing > 0 || (r.expected_from !== 'musicbrainz' && r.tracks < r.expected)
    const cls = short ? 'al-short' : r.tracks > r.expected ? 'al-over' : 'al-full'
    const list = r.missing_tracks.map(([d, p, t]) => `${r.discs > 1 ? `${d}-` : ''}${p}${t ? ` ${t}` : ''}`)
    const more = r.missing - list.length
    const tip = `${r.tracks} present of ${r.expected} expected (from ${from})` +
      (r.missing ? `\nMissing ${r.missing}${list.length ? `:\n${list.join('\n')}${more > 0 ? `\n+${more} more` : ''}` : ' (some tracks have no track number)'}` : '')
    return `<span class="${cls}" title="${esc(tip)}">${r.tracks} / ${r.expected}${r.missing ? ` <span class="al-missing">−${r.missing}</span>` : ''}</span>`
  }
  // Staged and not yet written: the track rows' amber, with what's waiting.
  const stagedMark = (r: AlbumRow) => [
    r.staged ? `<span class="al-staged" title="${plural(r.staged, 'track')} with staged changes — Review to write">✎ ${r.staged}</span>` : '',
    r.moving ? `<span class="al-staged" title="Folder will move to ${esc(r.moving)}">→ ${esc(shortPath(r.moving))}</span>` : '',
  ].join('')
  // Quality-check views: how much of the whole album already passes.
  const checked = rows.some(r => r.passing != null)
  const passing = (r: AlbumRow) => r.passing == null ? '' :
    `<span class="${r.passing === r.total ? 'al-full' : ''}" title="${r.passing} of the album's ${r.total} tracks pass this check; ${r.tracks} listed">${r.passing} / ${r.total}</span>`
  // Missing lyrics / No MusicBrainz album: of the failing tracks, how many a lookup found nothing for.
  const lookedUp = rows.some(r => r.lookup)
  const day = (t: number) => new Date(t * 1000).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
  const lookup = (r: AlbumRow) => {
    const l = r.lookup
    if (!l || !l.failing || !l.tried) return l?.failing ? '<span class="al-dim">not yet</span>' : ''
    const all = l.tried === l.failing
    return `<span class="${all ? 'al-tried-all' : ''}" title="${l.tried} of ${l.failing} tracks failing this check were looked up with nothing found${l.last ? `, last ${esc(day(l.last))}` : ''}${all ? ' — every one tried' : ''}">${all ? '✓ all' : `${l.tried} / ${l.failing}`}${l.last ? ` <span class="al-dim">${esc(day(l.last))}</span>` : ''}</span>`
  }
  const dot = (r: AlbumRow) => { const q = albumQuality(r.quality ?? {}, r.tracks); return `<span class="quality-dot quality-dot-${q.rating}" title="${esc(q.title)}"></span>` }
  // The data columns in display order. Passing / Not found belong to a Quality
  // view and show whenever it has them; the rest follow the Columns menu.
  type ACol = { k: AlbumSortKey; head: string; cell: (r: AlbumRow) => string }
  const cols: ACol[] = ([
    { k: 'album',   head: dth('album', 'Album'), cell: r => `<td>${esc(r.album || '(no album)')}${stagedMark(r)}</td>` },
    { k: 'artist',  head: dth('artist', 'Artist', '', 'Album artist, or the track artists when there is none'), cell: r => `<td>${artist(r)}</td>` },
    { k: 'tracks',  head: dth('tracks', 'Tracks', 'al-num'), cell: r => `<td class="al-num">${tracks(r)}</td>` },
    checked ? { k: 'passing', head: dth('passing', 'Passing', 'al-num', 'Tracks in the whole album that pass this check. Click to sort'), cell: r => `<td class="al-num">${passing(r)}</td>` } : null,
    lookedUp ? { k: 'lookup', head: dth('lookup', 'Not found', '', 'Tracks failing this check that a lookup found nothing for (LRCLIB, or MusicBrainz), and when. Click to sort'), cell: r => `<td>${lookup(r)}</td>` } : null,
    { k: 'discs',   head: dth('discs', 'Discs', 'al-num'), cell: r => `<td class="al-num">${r.discs > 1 ? r.discs : ''}</td>` },
    { k: 'year',    head: dth('year', 'Year'), cell: r => `<td>${v(r, 'year')}</td>` },
    { k: 'genre',   head: dth('genre', 'Genre'), cell: r => `<td>${v(r, 'genre')}</td>` },
    { k: 'format',  head: dth('format', 'Format'), cell: r => `<td>${v(r, 'format')}${r.bitrate ? ` <span class="al-dim">${Math.round(r.bitrate / 1000)}k</span>` : ''}</td>` },
    { k: 'folder',  head: dth('folder', 'Folder'), cell: r => `<td class="al-dim">${esc(shortPath(r.directory))}</td>` },
  ] as (ACol | null)[]).filter((c): c is ACol => !!c && (c.k === 'passing' || c.k === 'lookup' || albumCols.has(c.k)))
  albumListEl.innerHTML = `<table class="track-table album-table"><thead><tr>
      ${th('quality', '', 'al-q', 'Quality: the worst track decides. Click to sort')}<th class="col-check"><input type="checkbox" id="album-select-all" title="Select every album on this page" /></th><th class="al-cover"><span class="col-resizer" data-al-cover-resize title="Drag to resize the covers · double-click to reset"></span></th>${cols.map(c => c.head).join('')}</tr></thead><tbody>
    ${rows.map((r, i) => ({ r, i })).slice(albumPage.offset, albumPage.offset + state.pageSize).map(({ r, i }) => `<tr data-i="${i}" data-album-key="${esc(listKey(r))}" class="${albumPicks.has(listKey(r)) ? 'album-picked' : ''}${r.staged || r.moving ? ' row-staged' : ''}" title="${esc(r.directory)}\nClick to open · the box (or Ctrl/⌘-click) selects, Shift-click a range">
      <td class="al-q">${dot(r)}</td><td class="col-check">${r.ids.length ? `<input type="checkbox" class="album-check" ${albumPicks.has(listKey(r)) ? 'checked' : ''} aria-label="Select this album" />` : '<span class="ro-lock" title="Read-only">🔒</span>'}</td><td class="al-cover"><img loading="lazy" src="${coverUrl(r.cover_track_id)}" alt="" onerror="this.style.visibility='hidden'" /></td>
      ${cols.map(c => c.cell(r)).join('')}</tr>`).join('')}
    </tbody></table>`
  applyAlbumColWidths()
  albumListEl.querySelector('#album-select-all')!.addEventListener('click', (e) => {
    const page = rows.slice(albumPage.offset, albumPage.offset + state.pageSize)   // this page's albums, like tracks
    const all = page.every(r => !r.ids.length || albumPicks.has(listKey(r)))
    albumPicks.clear()
    if (!all) for (const r of page) if (r.ids.length) albumPicks.set(listKey(r), r.ids)
    albumAnchor = null
    state.selectedIds = new Set([...albumPicks.values()].flat())
    ;(e.target as HTMLInputElement).checked = !all
    updateBulkBar()
    renderEditor()
  })
  markAlbumPicks()
  albumListEl.querySelector('thead')!.addEventListener('click', (e) => {
    if ((e.target as HTMLElement).classList.contains('col-resizer')) return
    const h = (e.target as HTMLElement).closest<HTMLElement>('[data-al-sort]')
    if (!h) return
    const k = h.dataset.alSort as AlbumSortKey
    albumSort = { key: k, dir: albumSort.key === k ? (albumSort.dir === 1 ? -1 : 1) : 1 }
    try { localStorage.setItem('tggr.albumSort', JSON.stringify(albumSort)) } catch { /* storage blocked */ }
    drawAlbumList(fetched)
  })
  albumListEl.querySelector('tbody')!.addEventListener('click', async (e) => {
    const tr = (e.target as HTMLElement).closest<HTMLElement>('tr[data-i]')
    if (!tr) return
    if (e.metaKey || e.ctrlKey || e.shiftKey || (e.target as HTMLElement).closest('.album-check, .col-check')) {
      if ((e.target as HTMLElement).closest('.ro-lock')) return
      pickAlbum(e, Number(tr.dataset.i), j => listKey(rows[j]), async j => rows[j].ids)
      return
    }
    albumPicks.clear()
    const r = rows[Number(tr.dataset.i)]
    // Open the album: its folder in the Files tab, tracks in the list. (The
    // track view filters by folder only in Files mode.)
    state.viewMode = 'list'
    state.sidebarMode = 'files'
    state.tagPath = []; state.query = ''; searchEl.value = ''
    state.selectedDirectory = r.directory
    state.selectedIds.clear(); state.offset = 0
    if (!state.rootNode || treeStale) await loadTree()
    renderSidebarTabs()
    renderFilesPanel()
    renderViewMode()
    await loadTracks()
    renderEditor()
  })
}

albumStyleEl.addEventListener('click', (e) => {
  const b = (e.target as HTMLElement).closest<HTMLElement>('[data-style]')
  if (!b) return
  albumStyle = b.dataset.style as 'list' | 'tiles'
  try { localStorage.setItem('tggr.albumStyle', albumStyle) } catch { /* storage blocked */ }
  renderViewMode()
})

function renderViewMode() {
  const albums = state.viewMode === 'albums'
  tableWrapEl.style.display  = state.viewMode === 'list' ? '' : 'none'
  albumGridEl.style.display  = albums && albumStyle === 'tiles' ? 'grid' : 'none'
  albumListEl.style.display  = albums && albumStyle === 'list' ? '' : 'none'
  renderPagination()
  // The side panel counts albums in the album view, tracks otherwise.
  if (state.sidebarMode === 'tags') renderTagsPanel()
  else if (state.sidebarMode === 'quality' && state.qualityIssues) renderQualityPanel()
  albumStyleEl.hidden = !albums
  // Sheet edit is for the track list only.
  document.getElementById('grid-edit-btn')!.hidden = albums
  document.getElementById('missing-rows-btn')!.hidden = albums
  setTopCount()
  albumStyleEl.querySelectorAll<HTMLElement>('[data-style]').forEach(b => b.classList.toggle('active', b.dataset.style === albumStyle))
  viewListBtn.classList.toggle('active',   state.viewMode === 'list')
  viewAlbumsBtn.classList.toggle('active', state.viewMode === 'albums')
  // Album tiles have no columns; otherwise the menu lists the current view's.
  const noCols = albums && albumStyle === 'tiles'
  colPickerBtn.hidden = noCols
  if (noCols) { state.colPickerOpen = false; colPickerEl.hidden = true }
  else if (state.colPickerOpen) renderColPicker()
  if (albums) renderAlbumView()
}

// ─── Column picker ────────────────────────────────────────────────────────────

function renderColPicker() {
  colPickerEl.innerHTML = ''
  if (state.viewMode === 'albums') {
    for (const col of ALBUM_COLS) {
      const label = document.createElement('label')
      label.className = 'col-picker-item'
      const cb = document.createElement('input')
      cb.type = 'checkbox'
      cb.checked = albumCols.has(col.key)
      cb.dataset.albumCol = col.key
      label.appendChild(cb)
      label.append(' ' + col.label)
      colPickerEl.appendChild(label)
    }
    return
  }
  for (const col of orderedCols()) {
    const label = document.createElement('label')
    label.className = 'col-picker-item'
    const cb = document.createElement('input')
    cb.type = 'checkbox'
    cb.checked = state.visibleCols.has(col.key)
    cb.dataset.col = col.key
    label.appendChild(cb)
    label.append(' ' + col.label)
    colPickerEl.appendChild(label)
  }
}

// ─── Sorting and filtering ─────────────────────────────────────────────────────

// Sorting and the Quality/Format filters run on the server over the whole
// view (every page), so this is just the page as delivered.
function getSortedFilteredTracks(): Track[] {
  return state.tracks
}

/** Filters + sort for the current view, for /tracks, select-all and export. */
function viewParams(): Record<string, string | number> {
  const p = currentViewParams()
  filterParams(p)
  if (selView && selToken) p.sel = selToken
  if (state.sortKey) { p.sort = state.sortKey; p.sort_dir = state.sortDir }
  return p
}

// ─── Keyboard navigation ──────────────────────────────────────────────────────

function navigateTrack(dir: 1 | -1) {
  const displayedTracks = getSortedFilteredTracks()
  if (!displayedTracks.length) return
  const lastId = [...state.selectedIds][state.selectedIds.size - 1]
  const idx = displayedTracks.findIndex(t => t.id === lastId)
  const nextIdx = Math.max(0, Math.min(displayedTracks.length - 1, idx + dir))
  const nextTrack = displayedTracks[nextIdx]
  state.selectedIds.clear()
  state.selectedIds.add(nextTrack.id)
  renderTracks()
  renderEditor()
  const tr = trackTbody.querySelector<HTMLTableRowElement>(`tr[data-id="${nextTrack.id}"]`)
  tr?.scrollIntoView({ block: 'nearest' })
}

// ─── Track table ──────────────────────────────────────────────────────────────

function renderColHeaders() {
  const qualityTh = state.visibleCols.has('quality') ? '<th class="col-quality" title="Quality — red: no title, artist or album · yellow: no album artist, year, track #, genre, cover art or MusicBrainz IDs · green: nothing missing. Checks switched off in the Quality panel are skipped. Hover a dot for details."></th>' : ''
  trackTheadRow.innerHTML = `${qualityTh}<th class="col-check"><input type="checkbox" id="select-all" /></th>`
  for (const col of orderedCols()) {
    if (col.key === 'quality') continue
    if (!state.visibleCols.has(col.key)) continue
    const th = document.createElement('th')
    th.className = col.cls
    th.dataset.sort = col.key
    th.style.cursor = 'pointer'
    let label = col.label
    if (state.sortKey === col.key) {
      label += state.sortDir === 'asc' ? ' ↑' : ' ↓'
    }
    th.textContent = label
    th.dataset.col = col.key
    th.draggable = true
    const grip = document.createElement('span')
    grip.className = 'col-resizer'
    grip.title = 'Drag to resize · double-click to reset all widths'
    th.appendChild(grip)
    th.addEventListener('click', (e) => {
      if ((e.target as HTMLElement).classList.contains('col-resizer')) return
      if (state.sortKey === col.key) {
        state.sortDir = state.sortDir === 'asc' ? 'desc' : 'asc'
      } else {
        state.sortKey = col.key
        state.sortDir = 'asc'
      }
      renderColHeaders()
      state.offset = 0
      loadTracks()
    })
    trackTheadRow.appendChild(th)
  }
  selectAll()?.addEventListener('change', onSelectAll)
  applyColWidths()
}

// ─── Column reordering ────────────────────────────────────────────────────────
// Drag a header onto another: it lands before or after it (whichever half of
// the target the pointer is over). The order persists and the Columns menu
// follows it.

let draggingCol: string | null = null

trackTheadRow.addEventListener('dragstart', (e) => {
  const th = (e.target as HTMLElement).closest<HTMLElement>('th[data-col]')
  if (!th) return
  draggingCol = th.dataset.col!
  e.dataTransfer!.effectAllowed = 'move'
  e.dataTransfer!.setData('text/plain', draggingCol)
  th.classList.add('col-dragging')
})

trackTheadRow.addEventListener('dragover', (e) => {
  const th = (e.target as HTMLElement).closest<HTMLElement>('th[data-col]')
  if (!draggingCol || !th || th.dataset.col === draggingCol) return
  e.preventDefault()
  const r = th.getBoundingClientRect()
  const after = e.clientX > r.left + r.width / 2
  trackTheadRow.querySelectorAll('.col-drop-before, .col-drop-after').forEach(x => x.classList.remove('col-drop-before', 'col-drop-after'))
  th.classList.add(after ? 'col-drop-after' : 'col-drop-before')
})

trackTheadRow.addEventListener('drop', (e) => {
  const th = (e.target as HTMLElement).closest<HTMLElement>('th[data-col]')
  if (!draggingCol || !th || th.dataset.col === draggingCol) return
  e.preventDefault()
  const after = th.classList.contains('col-drop-after')
  const keys = orderedCols().map(c => c.key).filter(k => k !== draggingCol)
  keys.splice(keys.indexOf(th.dataset.col!) + (after ? 1 : 0), 0, draggingCol)
  saveColOrder(keys)
  renderColHeaders()
  renderTracks()
  if (state.colPickerOpen) renderColPicker()
})

trackTheadRow.addEventListener('dragend', () => {
  draggingCol = null
  trackTheadRow.querySelectorAll('.col-dragging, .col-drop-before, .col-drop-after')
    .forEach(x => x.classList.remove('col-dragging', 'col-drop-before', 'col-drop-after'))
})

// ─── Column resizing ──────────────────────────────────────────────────────────
// Dragging a header's right edge sets that column's width in px. The first
// drag freezes every column at its current width (fixed layout), so one
// column grows or shrinks without the others reflowing; the table can then
// be wider than the pane and scrolls sideways. Double-click resets.

let colWidths = loadColWidths()
const trackTable = trackTheadRow.closest('table') as HTMLTableElement

// A Quality view's own column sizes under "view:<key>", apart from the user's columns.
const widthKey = (th: HTMLElement) => th.dataset.col ?? th.dataset.width

function dataThs(): HTMLTableCellElement[] {
  return [...trackTheadRow.querySelectorAll<HTMLTableCellElement>('th')]
}

const FIXED_COL_WIDTHS: Record<string, number> = { 'col-check': 36, 'col-quality': 24 }

function applyColWidths() {
  const ths = dataThs()
  if (!Object.keys(colWidths).length) {
    trackTable.style.tableLayout = ''; trackTable.style.width = ''
    ths.forEach(th => { th.style.width = '' })
    return
  }
  let total = 0
  for (const th of ths) {
    const key = widthKey(th)
    // The check/quality cells have a set width: measured, they could come back
    // stretched (auto layout shares spare width out) and stay so, with no grip.
    // Other unsized columns (new ones) keep their current width.
    const w = (key && colWidths[key]) || FIXED_COL_WIDTHS[th.className] || th.getBoundingClientRect().width || 80
    th.style.width = `${w}px`
    total += w
  }
  trackTable.style.tableLayout = 'fixed'
  trackTable.style.width = `${total}px`
}

trackTheadRow.addEventListener('mousedown', (e) => {
  const grip = e.target as HTMLElement
  if (!grip.classList.contains('col-resizer')) return
  e.preventDefault()
  const th = grip.parentElement as HTMLTableCellElement
  if (!Object.keys(colWidths).length) {
    for (const h of dataThs()) { const k = widthKey(h); if (k) colWidths[k] = Math.round(h.getBoundingClientRect().width) }
    applyColWidths()
  }
  const key = widthKey(th)!
  const startX = e.clientX, startW = th.getBoundingClientRect().width
  document.body.classList.add('col-resizing')
  const move = (ev: MouseEvent) => {
    colWidths[key] = Math.max(40, Math.round(startW + ev.clientX - startX))
    applyColWidths()
  }
  const up = () => {
    document.removeEventListener('mousemove', move)
    document.removeEventListener('mouseup', up)
    document.body.classList.remove('col-resizing')
    saveColWidths(colWidths)
  }
  document.addEventListener('mousemove', move)
  document.addEventListener('mouseup', up)
})

trackTheadRow.addEventListener('dblclick', (e) => {
  if (!(e.target as HTMLElement).classList.contains('col-resizer')) return
  colWidths = {}
  saveColWidths(colWidths)
  applyColWidths()
})

/** The folder's audio files tggr can't read: greyed rows after the tracks, each
 *  with why and what to do on hover. Not selectable (they aren't tracks). */
function renderUnreadable() {
  const u = state.unreadable
  if (!u.total) return
  const cols = trackTheadRow.children.length || 1
  const base = state.selectedDirectory ?? ''
  const rel = (d: string) => d.startsWith(base) ? d.slice(base.length).replace(/^\//, '') : d
  const head = document.createElement('tr')
  head.className = 'row-unreadable-head'
  head.innerHTML = `<td colspan="${cols}">${u.total} audio file${u.total !== 1 ? 's' : ''} here tggr can't read — hover one for why and what to do</td>`
  trackTbody.appendChild(head)
  for (const f of u.files) {
    const tr = document.createElement('tr')
    tr.className = 'row-unreadable'
    tr.title = `${f.why}\n\nWhat to do: ${f.fix}`
    const where = rel(f.directory)
    tr.innerHTML = `<td colspan="${cols}"><span class="ur-ext">${esc(f.ext.slice(1).toUpperCase())}</span>${esc(f.name)}` +
      `<span class="ur-meta">${fmtBytes(f.size)}${where ? ' · ' + esc(where) : ''}</span></td>`
    trackTbody.appendChild(tr)
  }
  if (u.total > u.files.length) {
    const more = document.createElement('tr')
    more.className = 'row-unreadable-head'
    more.innerHTML = `<td colspan="${cols}">+${u.total - u.files.length} more</td>`
    trackTbody.appendChild(more)
  }
}

// ─── Missing tracks (placeholder rows) ────────────────────────────────────────
// The toggle shows, in track # order only, the tracks an album's MusicBrainz
// release has and no file here has (core/mbreleases.py), as greyed rows that
// can't be selected or edited.
const MISSING_PREF = 'tggr.showMissingTracks'
let showMissing = (() => { try { return localStorage.getItem(MISSING_PREF) === '1' } catch { return false } })()
let missingRows: MissingTrack[] = []
const missingRowsBtn = document.getElementById('missing-rows-btn')!

async function loadMissing() {
  const want = showMissing && !state.sortKey && state.viewMode === 'list' && state.tracks.length > 0
  const dirs = want ? [...new Set(state.tracks.map(t => t.directory))] : []
  let rows: MissingTrack[] = []
  if (dirs.length) { try { rows = await api.library.missingTracks(dirs) } catch { /* the tracks still show */ } }
  if (!rows.length && !missingRows.length) return
  missingRows = rows
  renderTracks()
}

function renderMissingBtn() {
  missingRowsBtn.setAttribute('aria-pressed', String(showMissing))
  missingRowsBtn.classList.toggle('active', showMissing)
}
renderMissingBtn()
missingRowsBtn.addEventListener('click', () => {
  showMissing = !showMissing
  try { localStorage.setItem(MISSING_PREF, showMissing ? '1' : '0') } catch { /* this visit only */ }
  renderMissingBtn()
  if (showMissing && state.sortKey) toast('Missing tracks show in track # order: click the sorted column until it\'s unsorted', 'info')
  void loadMissing()
})

function renderTracks() {
  gridBeforeRender()
  // Emptying the table can clamp the scroll (Quality views measure widths
  // mid-rebuild), so a click on a row would jump the view.
  const { scrollTop, scrollLeft } = tableWrapEl
  trackTbody.innerHTML = ''

  if (!state.tracks.length && state.unreadable.total) {
    trackEmpty.hidden = true
    renderUnreadable()
  } else if (!state.tracks.length) {
    const pristine = state.total === 0 && !state.query && !state.artists.length
      && !state.tagPath.length
      && state.selectedDirectory === null && !state.selectedIssue
    trackEmpty.innerHTML = pristine
      ? 'Your library is empty. Click <strong>Scan Library</strong> to index your music.'
      : 'No tracks found.'
    trackEmpty.hidden = false
    trackLoading.hidden = true
    setTopCount()
    updateBulkBar()
    return
  }

  trackEmpty.hidden = true
  trackLoading.hidden = true

  const displayedTracks = getSortedFilteredTracks()
  setTopCount()

  const visibleCols = orderedCols().filter(c => state.visibleCols.has(c.key))
  // The Quality view's own column(s), right after Title (else last), so
  // they're never scrolled off; the header follows the view.
  const extra = viewCols()
  const afterTitle = visibleCols.some(c => c.key === 'title')
  trackTheadRow.querySelectorAll('th.col-view').forEach(th => th.remove())
  const titleTh = trackTheadRow.querySelector('th[data-col="title"]')
  const viewThs = extra.map(c => `<th class="col-view" data-width="view:${c.key}">${esc(c.label)}<span class="col-resizer" title="Drag to resize · double-click to reset all widths"></span></th>`).join('')
  if (titleTh) titleTh.insertAdjacentHTML('afterend', viewThs)
  else trackTheadRow.insertAdjacentHTML('beforeend', viewThs)
  if (extra.length) applyColWidths()
  const extraCells = (t: Track) => extra.map(col => `<td class="${col.cls}">${col.render(t)}</td>`).join('')

  // Missing tracks (the toggle): greyed rows where MusicBrainz has a track no file has.
  const ghostsFor = new Map<string, MissingTrack[]>()
  for (const m of missingRows) {
    const k = `${m.directory}\0${m.album}`
    ghostsFor.set(k, [...(ghostsFor.get(k) ?? []), m])
  }
  const ghost = (m: MissingTrack) => {
    const tr = document.createElement('tr')
    tr.className = 'row-ghost'
    tr.title = `Missing: MusicBrainz lists ${m.title ? `“${m.title}”` : 'this track'} on the release (disc ${m.disc}, track ${m.position}); no file here has it`
    let cells = `${state.visibleCols.has('quality') ? '<td class="col-quality"></td>' : ''}<td class="col-check"></td>`
    for (const col of visibleCols) {
      if (col.key === 'quality') continue
      const v = col.key === 'title' ? `<span class="ghost-title">${esc(m.title ?? '(untitled)')}</span>`
        : col.key === 'track_number' ? String(m.position)
        : col.key === 'disc_number' ? String(m.disc)
        : col.key === 'duration' ? fmtDuration(m.duration)
        : ''
      cells += `<td class="${col.cls}">${v}</td>`
      if (col.key === 'title') cells += extra.map(c => `<td class="${c.cls}"></td>`).join('')
    }
    if (!afterTitle) cells += extra.map(c => `<td class="${c.cls}"></td>`).join('')
    tr.innerHTML = cells
    trackTbody.appendChild(tr)
  }
  const place = (t: Track | null, prevKey: string | null) => {
    const key = t ? `${t.directory}\0${t.album ?? ''}` : null
    // Left the previous album: what it still lacks goes after its last track.
    if (prevKey && prevKey !== key) { (ghostsFor.get(prevKey) ?? []).forEach(ghost); ghostsFor.delete(prevKey) }
    if (!t || !key) return
    const d = parseInt(String(t.disc_number ?? '1'), 10) || 1, n = parseInt(String(t.track_number ?? ''), 10)
    if (!n) return
    const waiting = ghostsFor.get(key) ?? []
    const now = waiting.filter(m => m.disc < d || (m.disc === d && m.position < n))
    now.forEach(ghost)
    if (now.length) ghostsFor.set(key, waiting.filter(m => !now.includes(m)))
  }
  let prevKey: string | null = null

  for (const t of displayedTracks) {
    if (missingRows.length) { place(t, prevKey); prevKey = `${t.directory}\0${t.album ?? ''}` }
    const selected = state.selectedIds.has(t.id)
    const tr = document.createElement('tr')
    tr.dataset.id = String(t.id)
    tr.draggable = !gridActive()
    if (selected) tr.classList.add('selected')
    if (t.staged) {
      tr.classList.add('row-staged')
      if (t.staged.new_path) {
        tr.classList.add('row-moving')
        tr.title = `Will move to ${shortPath(t.staged.new_path)}`
      }
    }
    const q = trackQuality(t)
    const qualityCell = state.visibleCols.has('quality')
      ? `<td class="col-quality" title="${esc(qualityTitle(t))}"><span class="quality-dot quality-dot-${q}"></span></td>`
      : ''
    // Read-only: no checkbox -- it can be opened (view only), never bulk-selected.
    const check = t.read_only ? '<span class="ro-lock" title="Read-only — view only">🔒</span>'
      : `<input type="checkbox"${selected ? ' checked' : ''} />`
    let cells = `${qualityCell}<td class="col-check">${check}</td>`
    if (t.read_only) tr.classList.add('row-readonly')
    if (t.missing) tr.classList.add('row-missing')
    const shown = gridView(t)
    for (const col of visibleCols) {
      if (col.key === 'quality') continue
      const was = t._orig && col.key in t._orig ? t._orig[col.key] : undefined
      const g = gridCell(t, col.key)
      cells += was === undefined || g.cls
        ? `<td class="${col.cls}${g.cls}"${g.attrs}>${col.render(shown)}</td>`
        : `<td class="${col.cls} cell-staged"${g.attrs} title="Staged — on file: ${esc(was || '(empty)')}">${col.render(shown)}</td>`
      if (col.key === 'title') cells += extraCells(t)
    }
    if (!afterTitle) cells += extraCells(t)
    tr.innerHTML = cells
    tr.querySelectorAll<HTMLElement>('.tag-link').forEach(link => {
      link.addEventListener('click', (e) => {
        e.stopPropagation()
        navigateTo(link.dataset.artist ?? '', link.dataset.album)
      })
    })
    trackTbody.appendChild(tr)
  }
  // The last page: what the last album lacks after its end (else it may continue on the next page).
  if (missingRows.length && state.offset + state.tracks.length >= state.total) place(null, prevKey)
  if (state.tracks.length && state.offset + state.tracks.length >= state.total) renderUnreadable()
  tableWrapEl.scrollTop = scrollTop; tableWrapEl.scrollLeft = scrollLeft
  gridAfterRender()

  const sa = selectAll()
  if (sa) {
    const allSel = state.tracks.every(t => state.selectedIds.has(t.id))
    const anySel = state.tracks.some(t => state.selectedIds.has(t.id))
    sa.checked       = allSel && state.tracks.length > 0   // no tracks (only unreadable files): nothing to tick
    sa.indeterminate = !allSel && anySel
  }

  updateBulkBar()
}

// ─── "Selected only" ─────────────────────────────────────────────────────────
// Clicking "N selected" narrows the view to the selection (the server keeps
// the ids under a token: POST /api/library/selection). Unticking removes rows
// as you go; when none are left the emptied-view rule goes back.
// The list is the selection as it was when opened (selSnapshot): clicking a row
// to look at it doesn't shrink it; unticking a box does.
let selView = false
let selToken = ''
let selTokenKey = ''
let selSnapshot = new Set<number>()
const selKey = () => [...selSnapshot].sort((a, b) => a - b).join(',')

async function syncSelToken() {
  const key = selKey()
  if (key === selTokenKey) return false
  selTokenKey = key
  selToken = (await api.library.selection([...selSnapshot])).token
  return true
}

function renderSelChip() {
  document.getElementById('sel-chip')!.hidden = !selView
  document.getElementById('selection-count')!.classList.toggle('active', selView)
}

async function showSelected() {
  if (selView || !state.selectedIds.size) return
  selView = true
  selSnapshot = new Set(state.selectedIds)
  await syncSelToken()
  renderSelChip()
  state.offset = 0
  await loadTracks()
}

document.getElementById('selection-count')!.addEventListener('click', () => {
  if (selView) history.back()
  else showSelected()
})
document.getElementById('sel-chip-x')!.addEventListener('click', () => history.back())

// Ticking or unticking while showing the selection: follow it.
const followSelection = debounce(async () => {
  if (!selView) return
  const gone = [...selSnapshot].filter(i => !state.selectedIds.has(i))
  // A plain click on one row leaves just it selected: that's looking, not removing.
  if (!gone.length || (state.selectedIds.size === 1 && gone.length > 1)) return
  gone.forEach(i => selSnapshot.delete(i))
  if (await syncSelToken()) await loadTracks()
}, 250)

/** The top line's count: albums in the album view, else tracks. */
function setTopCount() {
  const albums = state.viewMode === 'albums'
  const total = albums ? albumPage.total : state.total
  trackCount.textContent = plural(total, albums ? 'album' : 'track') + (filtersActive() ? ' (filtered)' : '')
}

// Albums picked in the album view: the selection is those albums.
const albumSelection = () => state.viewMode === 'albums' && albumPicks.size > 0

function updateBulkBar() {
  const n = state.selectedIds.size
  if (selView) followSelection()
  // A read-only track is only ever selected alone, to view: no bulk actions.
  bulkActions.hidden = n === 0 || state.tracks.some(t => t.read_only && state.selectedIds.has(t.id))
  selectionBar.hidden = n === 0
  trackCount.hidden = n > 0
  setTopCount()
  const albums = albumSelection()
  const offPage = n - state.tracks.filter(t => state.selectedIds.has(t.id)).length
  selectionCount.textContent = albums
    ? `${plural(albumPicks.size, 'album')} selected (${plural(n, 'track')})`
    : offPage > 0
      ? `${n.toLocaleString()} selected (${offPage.toLocaleString()} on other pages)`
      : `${n.toLocaleString()} selected`
  // Track-only actions leave the menus when albums are selected.
  autonumberBtn.hidden = albums
  ;(document.getElementById('parse-names-btn') as HTMLElement).hidden = albums
  const matchTitle = albums && albumPicks.size > 1 ? 'Match albums on MusicBrainz…' : 'Match album on MusicBrainz…'
  mbAlbumBtn.title = matchTitle; mbAlbumBtn.setAttribute('aria-label', matchTitle)
  // Whole page selected but the view is bigger: offer the rest.
  const pageAll = state.tracks.some(t => !t.read_only)
    && state.tracks.every(t => t.read_only || state.selectedIds.has(t.id))
  selectViewBtn.hidden = !(pageAll && state.total > n)
  selectViewBtn.textContent = `Select all ${state.total.toLocaleString()} in this view`
  replaygainBtn.hidden = !(n > 0 && replaygainAvailable)
  markAlbumPicks()
  updateStatusBar()
  lyricsLookupBtn.textContent = n ? `Look up ${n.toLocaleString()} selected…` : `Look up all ${state.total.toLocaleString()}…`
}

// ─── Pagination ───────────────────────────────────────────────────────────────


// The pager pages tracks, or albums in the album view (list and tiles, paged here).
const albumsPaged = () => state.viewMode === 'albums'
const pageTotalOf = () => albumsPaged() ? albumPage.total : state.total
const pageOffset = () => albumsPaged() ? albumPage.offset : state.offset
const paged = () => pageTotalOf() > state.pageSize || pageOffset() > 0

/** Go to the page starting at `offset` (clamped). */
async function goToOffset(offset: number) {
  offset = Math.max(0, Math.min(offset, Math.max(0, pageTotalOf() - 1)))
  if (albumsPaged()) { albumPage.offset = offset; redrawAlbums(); renderPagination() }
  else { state.offset = offset; await loadTracks() }
}

async function movePage(dir: -1 | 1) {
  await goToOffset(pageOffset() + dir * state.pageSize)
}

const pageNav     = document.getElementById('page-nav')!
const pageTop     = document.getElementById('page-top') as HTMLInputElement
const pageEnd     = document.getElementById('page-end')!
const pageTotal   = document.getElementById('page-total')!
const pageNum     = document.getElementById('page-num')!
const pageCount   = document.getElementById('page-count')!
const pagePrev    = document.getElementById('page-prev') as HTMLButtonElement
const pageNext    = document.getElementById('page-next') as HTMLButtonElement
const pageSizeWrap = document.getElementById('page-size-wrap')!
const pageSize    = document.getElementById('page-size') as HTMLSelectElement
const pageUnit    = document.getElementById('page-unit')!
pageSize.innerHTML = PAGE_SIZES.map(n => `<option value="${n}">${n}</option>`).join('')

/** The pager under the list, when there's paging to do (where you are and the selection: the status bar). */
function renderPagination() {
  const total = pageTotalOf(), offset = pageOffset()
  // Albums always show where you are ("albums 1–40 of 40 · page 1 of 1"); tracks only when paged.
  const p = paged() || (albumsPaged() && total > 0)
  const sizable = total > PAGE_SIZES[0]
  pageNav.hidden = !p
  pageSizeWrap.hidden = !sizable
  document.getElementById('pagination')!.hidden = !p && !sizable
  pageSize.value = String(state.pageSize)
  pageUnit.textContent = albumsPaged() ? 'albums' : 'rows'
  if (!p) return
  const shown = albumsPaged() ? Math.min(state.pageSize, total - offset) : state.tracks.length
  if (document.activeElement !== pageTop) pageTop.value = String(offset + 1)
  pageTop.max = String(total)
  pageEnd.textContent = (offset + shown).toLocaleString()
  pageTotal.textContent = total.toLocaleString()
  pageNum.textContent = (Math.floor(offset / state.pageSize) + 1).toLocaleString()
  pageCount.textContent = Math.ceil(total / state.pageSize).toLocaleString()
  pagePrev.disabled = offset === 0
  pageNext.disabled = offset + state.pageSize >= total
}

pagePrev.addEventListener('click', () => movePage(-1))
pageNext.addEventListener('click', () => movePage(1))
pageTop.addEventListener('change', () => {
  const row = parseInt(pageTop.value, 10)
  if (!(row >= 1)) { pageTop.value = String(pageOffset() + 1); return }
  goToOffset(row - 1)
})
pageSize.addEventListener('change', () => {
  state.pageSize = Number(pageSize.value)
  savePageSize(state.pageSize)
  if (albumsPaged()) { albumPage.offset = 0; redrawAlbums() }
  loadTracks()
})

// ─── Tag editor ───────────────────────────────────────────────────────────────

const editorFileEl = document.getElementById('editor-file')!

/** The selected file's name and full path (and a warning when it's gone). */
function renderEditorFile(t: Track | null) {
  editorFileEl.hidden = !t
  if (!t) return
  editorFileEl.classList.toggle('editor-file-missing', !!t.missing)
  editorFileEl.innerHTML = `
    ${t.missing ? '<div class="editor-file-warn">⚠ File not found on disk — moved or deleted since the last scan. Tag edits can\'t be written; rescan or put the file back.</div>' : ''}
    <div class="editor-file-name" title="${esc(t.filename)}">${esc(t.filename)}</div>
    <div class="editor-file-path" title="${esc(t.path)}">${esc(t.directory)}</div>
    ${t.staged?.new_path ? `<div class="editor-file-move" title="${esc(t.staged.new_path)}">→ ${esc(shortPath(t.staged.new_path))}</div>` : ''}
    ${t.layout_path && !t.staged?.new_path ? `<div class="editor-file-layout" data-diff-from="${esc(sourcePath(t.path))}" data-diff-to="${esc(sourcePath(t.layout_path))}">Layout puts it at ${esc(shortPath(t.layout_path))}</div>` : ''}`
}

// The tag editor's unsaved changes: typed fields and chip adds/removes.
let editorFor = new Set<number>()   // the tracks the form was last filled for
// Only what Save would write counts: a tag field (or Compilation) whose value differs
// from what the form was filled with, or chip adds/removes on a multi-track selection.
// (Other controls in the editor -- chip search boxes, lookups -- aren't edits.)
function editorDirty(): boolean {
  if (tagEditor.hidden) return false
  for (const field of TAG_FIELDS) {
    const el = tagForm.elements.namedItem(field) as HTMLInputElement | HTMLTextAreaElement | null
    if (el && el.dataset.dirty === '1' && el.value !== (el.dataset.filled ?? '')) return true
  }
  const cb = compilationCheckbox()
  if (cb.dataset.dirty === '1' && !cb.indeterminate && String(cb.checked) !== cb.dataset.filled) return true
  return editorFor.size > 1 && [...valueChips.values()].some(c => c.dirty)
}
function clearEditorDirty() {
  tagForm.querySelectorAll<HTMLElement>('[data-dirty="1"]').forEach(el => delete el.dataset.dirty)
}
window.addEventListener('beforeunload', (e) => { if (editorDirty()) { e.preventDefault(); e.returnValue = '' } })
const sameSet = (a: Set<number>, b: Set<number>) => a.size === b.size && [...a].every(x => b.has(x))

// The editor can be closed while something is selected (the panel icon on the
// top line); remembered per browser.
let editorClosed = (() => { try { return localStorage.getItem('tggr.editorClosed') === '1' } catch { return false } })()
const editorToggle = document.getElementById('editor-toggle') as HTMLButtonElement
function renderEditorToggle() {
  editorToggle.hidden = state.selectedIds.size === 0
  editorToggle.setAttribute('aria-pressed', String(!editorClosed))
  editorToggle.title = editorClosed ? 'Show the tag editor' : 'Hide the tag editor'
  editorToggle.setAttribute('aria-label', editorToggle.title)
}
editorToggle.addEventListener('click', () => {
  if (!editorClosed && editorDirty() && !confirm('Discard your unsaved changes in the tag editor?')) return
  if (!editorClosed) clearEditorDirty()
  editorClosed = !editorClosed
  try { localStorage.setItem('tggr.editorClosed', editorClosed ? '1' : '0') } catch { /* storage blocked */ }
  renderEditor()
})

/**
 * Every selection change ends here. With unsaved editor changes for other tracks,
 * ask first; Cancel puts the selection back. Same tracks: keep the typed values.
 */
function renderEditor() {
  let keep = false
  if (editorDirty()) {
    if (sameSet(state.selectedIds, editorFor)) keep = true
    else if (!confirm('Discard your unsaved changes in the tag editor?')) {
      state.selectedIds.clear(); editorFor.forEach(id => state.selectedIds.add(id))
      renderTracks()
      return
    } else clearEditorDirty()
  }
  // Several albums: no editor; the selection's actions do the work.
  renderEditorToggle()
  if (state.selectedIds.size === 0 || editorClosed) { tagEditor.hidden = true; editorResizer.hidden = true; lookupPanel.hidden = true; state.pendingCoverAlbumId = null; state.pendingLookupResult = null; playerEl.pause(); playerEl.hidden = true; editorRenamePreviewEl.hidden = true; return }
  tagEditor.hidden = false
  editorResizer.hidden = false
  // Only show lookup/infer for single selection; hide panel when selection changes
  lookupBtn.hidden = state.selectedIds.size !== 1
  inferBtn.hidden = state.selectedIds.size !== 1
  lyricsSearchBtn.hidden = state.selectedIds.size !== 1
  autoFixBtn.hidden = state.selectedIds.size === 0
  if (state.selectedIds.size !== 1) lookupPanel.hidden = true
  const sel = state.tracks.filter(t => state.selectedIds.has(t.id))
  const n = state.selectedIds.size
  editorTitle.textContent = albumSelection() ? (albumPicks.size > 1 ? `${albumPicks.size.toLocaleString()} albums` : sel[0]?.album || '1 album')
    : n === 1 && sel.length === 1 ? (sel[0].title || sel[0].filename) : `${n.toLocaleString()} tracks`
  renderEditorFile(n === 1 && sel.length === 1 ? sel[0] : null)
  if (!keep) fillEditorForm()
  updateCoverPreview()
  updatePlayer()
  updateEditorRenamePreview()
  updateSpectro()
}

function updateSpectro() {
  // Shown for a single selection; collapsed by default (rendering is lazy).
  const show = state.selectedIds.size === 1 && spectrogramAvailable
  spectroSection.hidden = !show
  spectroWrap.hidden = true
  spectroImg.removeAttribute('src')
  spectroImg.style.display = 'none'
  spectroPopout.style.display = 'none'
  spectroBtn.textContent = 'Spectrogram ▾'
}

function toggleSpectro() {
  if (state.selectedIds.size !== 1) return
  if (!spectroWrap.hidden) {
    spectroWrap.hidden = true
    spectroBtn.textContent = 'Spectrogram ▾'
    return
  }
  spectroWrap.hidden = false
  spectroBtn.textContent = 'Spectrogram ▴'
  const url = api.spectrogram.url([...state.selectedIds][0])
  if (spectroImg.getAttribute('src') !== url) {
    spectroStatus.textContent = 'Rendering…'
    spectroImg.style.display = 'none'
    spectroPopout.style.display = 'none'
    spectroImg.onload = () => {
      spectroImg.style.display = 'block'
      spectroPopout.style.display = 'block'
      spectroStatus.textContent = ''
    }
    spectroImg.onerror = () => { spectroStatus.textContent = 'Could not render spectrogram' }
    spectroImg.src = url
  } else if (spectroImg.getAttribute('src')) {
    spectroPopout.style.display = 'block'
  }
}

// Open the rendered spectrogram at full size in a dismissible lightbox.
function openSpectroLightbox() {
  const src = spectroImg.getAttribute('src')
  if (!src || spectroImg.style.display === 'none') return

  const overlay = document.createElement('div')
  overlay.className = 'spectro-lightbox-overlay'

  const box = document.createElement('div')
  box.className = 'spectro-lightbox'

  const img = document.createElement('img')
  img.src = src
  img.alt = 'Frequency spectrogram'

  const cap = document.createElement('div')
  cap.className = 'spectro-lightbox-cap'
  cap.textContent = editorTitle.textContent || ''

  const close = document.createElement('button')
  close.type = 'button'
  close.className = 'spectro-lightbox-close'
  close.setAttribute('aria-label', 'Close')
  close.textContent = '✕'

  box.append(img, cap, close)
  overlay.appendChild(box)

  const dismiss = () => { overlay.remove(); document.removeEventListener('keydown', onKey) }
  const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') dismiss() }
  overlay.addEventListener('click', e => { if (e.target === overlay) dismiss() })
  close.addEventListener('click', dismiss)
  document.addEventListener('keydown', onKey)

  document.body.appendChild(overlay)
}

const updateEditorRenamePreview = debounce(async () => {
  const one = state.selectedIds.size === 1
    ? state.tracks.find(t => state.selectedIds.has(t.id)) : undefined
  if (!one || !renameOnSave || !renameTemplate) {
    // Still show a move that is already staged (e.g. from a folder drag or Rename files).
    const staged = one?.staged?.new_path
    editorRenamePreviewEl.hidden = !staged
    if (staged) {
      editorRenamePreviewEl.textContent = 'Will move to: ' + shortPath(staged)
      editorRenamePreviewEl.classList.remove('rename-preview-error')
    }
    return
  }
  const tags: Record<string, string> = {}
  for (const field of TAG_FIELDS) {
    const el = tagForm.elements.namedItem(field) as HTMLInputElement | HTMLTextAreaElement | null
    if (el) tags[field] = el.value
  }
  const track = state.tracks.find(t => state.selectedIds.has(t.id))
  const ext = track ? '.' + (track.filename.split('.').pop() || 'flac') : '.flac'
  try {
    const res = await api.settings.renamePreview(renameTemplate, tags, ext, one.id)
    editorRenamePreviewEl.hidden = false
    editorRenamePreviewEl.textContent = res.ok ? 'Saves to: ' + res.preview : (res.error ?? '')
    editorRenamePreviewEl.classList.toggle('rename-preview-error', !res.ok)
  } catch {
    editorRenamePreviewEl.hidden = true
  }
}, 250)

function updatePlayer() {
  if (state.selectedIds.size === 1) {
    const url = `/api/stream/${[...state.selectedIds][0]}`
    if (playerEl.getAttribute('src') !== url) playerEl.src = url
    playerEl.hidden = false
  } else {
    playerEl.pause()
    playerEl.removeAttribute('src')
    playerEl.load()
    playerEl.hidden = true
  }
}

function updateCoverPreview() {
  if (state.selectedIds.size === 0) return
  const firstId = [...state.selectedIds][0]
  coverPlaceholder.style.display = 'flex'
  coverImg.style.display = 'none'
  // A staged cover shows as it will be ("none" = the placeholder).
  const staged = state.tracks.find(t => t.id === firstId)?.staged?.tags?.cover
  if (staged === 'none') return
  coverImg.src = staged ? api.covers.stored(staged) : coverUrl(firstId)
  coverImg.onload  = () => { coverImg.style.display = 'block'; coverPlaceholder.style.display = 'none' }
  coverImg.onerror = () => { coverImg.style.display = 'none';  coverPlaceholder.style.display = 'flex' }
}

const compilationCheckbox = () => tagForm.elements.namedItem('compilation') as HTMLInputElement

/**
 * Fill the editor for the selection. Part of it on other pages: ask the
 * server which values the whole selection shares (as staged).
 */
let formToken = 0
async function fillEditorForm() {
  editorFor = new Set(state.selectedIds)
  const sel = state.tracks.filter(t => state.selectedIds.has(t.id))
  if (sel.length === state.selectedIds.size) {
    setReadOnly(sel.filter(t => t.read_only).length, sel.length)
    populateForm(sel); return
  }
  const token = ++formToken
  try {
    const sum = await api.library.summary([...state.selectedIds])
    if (token !== formToken) return
    setReadOnly(sum.read_only ?? 0, sum.count)
    const fake = {} as Record<string, string | null>
    for (const [k, v] of Object.entries(sum.values)) fake[k] = v
    // Two pseudo-tracks that differ exactly on the mixed fields.
    const a = { ...fake } as unknown as Track, b = { ...fake } as unknown as Track
    for (const f of sum.mixed) { (a as unknown as Record<string, string>)[f] = 'a'; (b as unknown as Record<string, string>)[f] = 'b' }
    populateForm([a, b])
  } catch (e) {
    toast(`Failed to load the selection: ${e}`, 'error')
  }
}

/** Several tracks: the chip fields are edited as chips; one track: as plain text. */
let chipsToken = 0
function setChipMode() {
  const multi = state.selectedIds.size > 1
  const ids = [...state.selectedIds]
  const token = ++chipsToken
  for (const [field, chips] of valueChips) {
    (tagForm.elements.namedItem(field) as HTMLInputElement).hidden = multi
    chips.el.hidden = !multi
    if (!multi) continue
    chips.load(ids.length, [], state.tagValues.get(field) ?? [])
    Promise.all([
      api.library.valueCounts(ids, field),
      state.tagValues.has(field) ? Promise.resolve() : loadTagValues(field),
    ]).then(([counts]) => {
      if (token === chipsToken) chips.load(counts.count, counts.values, state.tagValues.get(field) ?? [])
    }).catch(e => toast(`Failed to load ${CHIP_FIELDS[field]}: ${e}`, 'error'))
  }
}

function populateForm(tracks: Track[]) {
  for (const field of TAG_FIELDS) {
    const el = tagForm.elements.namedItem(field) as HTMLInputElement | HTMLTextAreaElement | null
    if (!el) continue
    const vals = tracks.map(t => (t[field as keyof Track] as string | null) ?? '')
    const allSame = vals.every(v => v === vals[0])
    if (allSame) {
      el.value = vals[0]; el.placeholder = ''; delete (el as HTMLElement).dataset.mixed
    } else {
      el.value = ''; el.placeholder = '(multiple values)'; (el as HTMLElement).dataset.mixed = '1'
    }
    el.closest('.field-label')?.classList.toggle('field-staged', tracks.some(t => t._orig && field in t._orig))
    delete (el as HTMLElement).dataset.dirty
    el.dataset.filled = el.value
  }
  setChipMode()
  // compilation: boolean checkbox; indeterminate = mixed across the selection.
  const comp = tracks.map(t => t.compilation === '1')
  const compSame = comp.every(v => v === comp[0])
  const cb = compilationCheckbox()
  cb.indeterminate = !compSame
  cb.checked = compSame ? comp[0] : false
  delete cb.dataset.dirty
  cb.dataset.filled = cb.indeterminate ? 'mixed' : String(cb.checked)
  applyEditorRules()
  markEditorFields(tracks)
  renderSourceChips(document.getElementById('source-chips')!, tracks, async () => {
    state.qualityIssues = null
    if (state.sidebarMode === 'quality') renderQualityPanel()
    await loadTracks()
    await fillEditorForm()
  })
}

// ─── Editor rules: one album, and locked fields ──────────────────────────────

// Fields that belong to each track, not the album: left out when an album is selected.
const TRACK_ONLY = new Set(['title', 'track_number', 'disc_number', 'bpm', 'comment', 'lyrics'])
// On an album these hold per-track values, so they start locked even when all the same.
const ALBUM_LOCKED = new Set(['artist', 'composer'])
const fieldName = (f: string) => ({ track_number: 'track number', disc_number: 'disc number', album_artist: 'album artist', bpm: 'BPM' } as Record<string, string>)[f] ?? f

/**
 * One album selected: album fields only. Several tracks (or an album): a field
 * that would overwrite different values on each is locked until its lock is clicked.
 */
function applyEditorRules() {
  const n = state.selectedIds.size
  const album = albumSelection()
  for (const field of TAG_FIELDS) {
    const el = tagForm.elements.namedItem(field) as HTMLInputElement | HTMLTextAreaElement | null
    const label = el?.closest<HTMLElement>('.field-label')
    if (!el || !label) continue
    const trackOnly = album && TRACK_ONLY.has(field)
    ;(label.closest<HTMLElement>('.fld') ?? label).hidden = trackOnly
    const chips = valueChips.get(field as ChipField)
    const lock = n > 1 && !trackOnly && (el.dataset.mixed === '1' || (album && ALBUM_LOCKED.has(field)))
    setFieldLock(label, el, chips, lock, `Locked: anything you enter here replaces the ${fieldName(field)} on all ${plural(n, 'track')}. Click the lock to edit.`)
  }
  albumNote.hidden = !album
  renderCdBox()
}

function setFieldLock(label: HTMLElement, el: HTMLInputElement | HTMLTextAreaElement, chips: ValueChips | undefined, on: boolean, tip: string) {
  let btn = label.querySelector<HTMLButtonElement>(':scope .field-lock')
  label.classList.toggle('field-locked', on)
  el.readOnly = on
  chips?.el.classList.toggle('chips-locked', on)
  if (!on) { btn?.remove(); return }
  if (!btn) {
    btn = document.createElement('button')
    btn.type = 'button'
    btn.className = 'field-lock'
    btn.innerHTML = ICON.lock
    label.prepend(btn)
  }
  btn.title = tip
  btn.setAttribute('aria-label', tip)
}

const albumNote = document.createElement('div')
albumNote.className = 'editor-album-note'
albumNote.hidden = true
albumNote.textContent = 'Title, track #, disc #, BPM, comment and lyrics differ by track. Open the album or switch to the track list to edit them.'
compilationCheckbox().closest('.fld')!.after(albumNote)

// One album: what its CD rip recorded, and the MusicBrainz links that use it.
const cdBox = document.createElement('div')
cdBox.className = 'editor-cd-box'
cdBox.hidden = true
albumNote.after(cdBox)
let cdToken = 0
async function renderCdBox() {
  const t = ++cdToken
  if (!(albumSelection() && albumPicks.size === 1)) { cdBox.hidden = true; return }
  let info: DiscInfo
  try { info = await api.lookup.discInfo([...state.selectedIds]) } catch { cdBox.hidden = true; return }
  if (t !== cdToken) return
  const ids = info.discs.filter(d => d.disc_id)
  if (!info.ripped && !ids.length) { cdBox.hidden = true; return }
  const link = (href: string, text: string) => `<a href="${esc(href)}" target="_blank" rel="noopener">${esc(text)} ↗</a>`
  const lines: string[] = []
  for (const d of info.discs) {
    const which = info.discs.length > 1 ? `Disc ${esc(d.disc)}: ` : ''
    lines.push(d.disc_id
      ? `${which}disc ID <code title="${esc(d.toc ?? '')}">${esc(d.disc_id)}</code>${d.attach_url ? ' · ' + link(d.attach_url, 'Attach on MusicBrainz') : ''}`
      : `${which}no disc ID · Tags ▾ → Disc IDs from track lengths`)
  }
  if (info.barcode) lines.push(`Barcode ${esc(info.barcode)}`)
  if (info.isrcs) lines.push(`${info.isrcs} ISRC${info.isrcs === 1 ? '' : 's'}${info.isrc_url ? ' · ' + link(info.isrc_url, 'Submit to MusicBrainz (MagicISRC)') : info.mb_album_id ? '' : ' · match the album first to submit them'}`)
  const how: Record<string, string> = { exact: 'named by its disc ID', near: 'named by a near match: check it', none: 'not on MusicBrainz when ripped' }
  if (info.rip_match.length) lines.push(info.rip_match.map(m => how[m] ?? m).join('; '))
  if (info.ripped) lines.push(info.trouble.length
    ? `<span title="${esc(info.trouble.map(x => `${x.title}: ${x.quality}`).join('\n'))}">Read trouble on ${plural(info.trouble.length, 'track')}</span>`
    : 'Ripped clean')
  cdBox.innerHTML = `<b>From the CD</b>${lines.map(l => `<div>${l}</div>`).join('')}`
  cdBox.hidden = false
}

tagForm.addEventListener('click', (e) => {
  const btn = (e.target as HTMLElement).closest<HTMLElement>('.field-lock')
  if (!btn) return
  e.preventDefault()
  const label = btn.closest<HTMLElement>('.field-label')!
  const el = label.querySelector<HTMLInputElement | HTMLTextAreaElement>('input, textarea')!
  const chips = valueChips.get(el.name as ChipField)
  setFieldLock(label, el, chips, false, '')
  if (chips && !chips.el.hidden) chips.el.querySelector<HTMLInputElement>('input')?.focus()
  else el.focus()
})

// ─── MusicBrainz lookup ───────────────────────────────────────────────────────

const SOURCE_BADGES: Record<string, { cls: string; label: string }> = {
  acoustid: { cls: 'source-acoustid', label: 'AcoustID' },
  discogs:  { cls: 'source-discogs',  label: 'Discogs' },
  filename: { cls: 'source-filename', label: 'Filename' },
  musicbrainz: { cls: 'source-mb', label: 'MusicBrainz' },
}

function renderSourceBadge(source: string): string {
  const b = SOURCE_BADGES[source] ?? SOURCE_BADGES.musicbrainz
  return `<span class="lookup-source-badge ${b.cls}">${b.label}</span>`
}

function attachEditions(li: HTMLElement, r: LookupResult) {
  const btn = li.querySelector<HTMLButtonElement>('.lookup-editions-btn')
  if (!btn || !r.mb_track_id) return
  let panel: HTMLElement | null = null
  let loaded = false
  btn.addEventListener('click', async (e) => {
    e.stopPropagation()
    if (panel) { panel.hidden = !panel.hidden; return }
    panel = document.createElement('ul')
    panel.className = 'lookup-editions'
    panel.innerHTML = '<li class="lookup-editions-note">Loading editions…</li>'
    li.appendChild(panel)
    try {
      const releases = await api.lookup.releases(r.mb_track_id!)
      loaded = true
      if (!releases.length) { panel.innerHTML = '<li class="lookup-editions-note">No releases found</li>'; return }
      panel.innerHTML = ''
      for (const rel of releases) {
        const row = document.createElement('li')
        row.className = 'lookup-edition'
        const bits = [rel.year, rel.country, rel.format, rel.track_count ? `${rel.track_count} tracks` : null]
          .filter(Boolean).join(' · ')
        row.innerHTML = `<span class="lookup-edition-album">${esc(rel.album || '(unknown)')}</span><span class="lookup-edition-meta">${esc(bits)}</span>`
        row.addEventListener('click', (ev) => {
          ev.stopPropagation()
          applyLookupResult({ ...r, album: rel.album, year: rel.year, mb_album_id: rel.mb_album_id })
        })
        panel.appendChild(row)
      }
    } catch (err) {
      if (!loaded) panel.innerHTML = `<li class="lookup-editions-note">Error: ${esc(String(err))}</li>`
    }
  })
}

async function runLookup() {
  if (state.selectedIds.size !== 1) return
  const trackId = [...state.selectedIds][0]

  lookupBtn.disabled = true
  lookupBtn.textContent = 'Looking up…'
  lookupPanel.hidden = false
  lookupResults.innerHTML = '<li class="lookup-searching">Searching MusicBrainz…</li>'

  try {
    const results = await api.lookup.search(trackId)
    lookupResults.innerHTML = ''

    if (!results.length) {
      lookupResults.innerHTML = '<li class="lookup-empty">No results found.</li>'
      return
    }

    const cur = state.tracks.find(t => t.id === trackId)
    for (const r of results) {
      const li = document.createElement('li')
      li.className = 'lookup-result'
      // MusicBrainz IDs this result would replace (the track has others).
      const replaced = cur ? LOOKUP_IDS.filter(k => cur[k] && r[k] && cur[k] !== r[k]) : []
      const pct = Math.round(r.score * 100)
      const scoreClass = pct >= 90 ? 'score-high' : pct >= 70 ? 'score-mid' : 'score-low'
      const sourceBadge = renderSourceBadge(r.source)
      const thumbHtml = r.mb_album_id
        ? `<img class="lookup-thumb" loading="lazy" src="https://coverartarchive.org/release/${r.mb_album_id}/front-250" alt="" />`
        : `<div class="lookup-thumb lookup-thumb-empty">♪</div>`
      const canPickEdition = r.source === 'musicbrainz' && !!r.mb_track_id
      const editionsBtn = canPickEdition
        ? `<button class="lookup-editions-btn" title="Choose a specific release/edition">Editions ▾</button>`
        : ''
      li.innerHTML = `
        ${thumbHtml}
        <span class="lookup-score ${scoreClass}">${pct}%</span>
        <span class="lookup-info">
          <span class="lookup-track-title">${esc(r.title || '(unknown)')} ${sourceBadge}${r.tagged ? ' <span class="mb-badge" title="The recording and release this track is already tagged with">tagged</span>' : ''}${replaced.length ? ` <span class="mbid-chip" title="${esc('Replaces MusicBrainz IDs it already has:\n' + replaced.map(k => `${k.replace(/^mb_|_id$/g, '').replace('_', ' ')}: ${cur![k]} → ${r[k]}`).join('\n'))}">⚠ IDs</span>` : ''}</span>
          <span class="lookup-meta">${esc(r.artist || '')}${r.album ? ' · ' + esc(r.album) : ''}${r.year ? ' · ' + esc(r.year) : ''} ${editionsBtn}</span>
        </span>
      `
      // Hide broken thumbnails gracefully
      li.querySelector<HTMLImageElement>('.lookup-thumb')
        ?.addEventListener('error', function() { this.style.display = 'none' })
      li.addEventListener('click', () => applyLookupResult(r))
      if (canPickEdition) attachEditions(li, r)
      lookupResults.appendChild(li)
    }
  } catch (e) {
    lookupResults.innerHTML = `<li class="lookup-empty">Error: ${esc(String(e))}</li>`
  } finally {
    lookupBtn.disabled = false
    lookupBtn.textContent = 'Lookup'
  }
}

const LOOKUP_IDS = ['mb_track_id', 'mb_artist_id', 'mb_album_id', 'mb_album_artist_id'] as const

function applyLookupResult(r: LookupResult) {
  const fields: (keyof LookupResult)[] = ['title', 'artist', 'album', 'album_artist', 'year', 'track_number', 'disc_number']
  for (const field of fields) {
    const el = tagForm.elements.namedItem(field) as HTMLInputElement | null
    if (!el) continue
    el.value = (r[field] as string | null) ?? ''
    delete el.dataset.mixed
    el.dataset.dirty = '1'
  }

  // Store full lookup result so MB IDs are included on save
  state.pendingLookupResult = r
  state.pendingCoverAlbumId = r.mb_album_id
  if (r.mb_album_id) {
    coverPlaceholder.style.display = 'none'
    coverImg.style.display = 'block'
    coverImg.src = `https://coverartarchive.org/release/${r.mb_album_id}/front-250`
    coverImg.onerror = () => { coverImg.style.display = 'none'; coverPlaceholder.style.display = 'flex' }
  }

  lookupPanel.hidden = true
  const coverMsg = r.mb_album_id ? ' + cover art' : ''
  toast(`Applied${coverMsg} — review and save to write to file`, 'info')
}

// ─── Auto-fix ─────────────────────────────────────────────────────────────────

// Per track: the best recording match, plus what its release gives that the
// track search doesn't (credited album artist, genres, the song's composer).
// Only fields that would change are proposed; each field can be switched off.
const FIX_FIELDS: { key: string; label: string; ids?: string[] }[] = [
  { key: 'title',        label: 'Title'        },
  { key: 'artist',       label: 'Artist'       },
  { key: 'album',        label: 'Album'        },
  { key: 'album_artist', label: 'Album Artist' },
  { key: 'year',         label: 'Year'         },
  { key: 'track_number', label: 'Track #'      },
  { key: 'disc_number',  label: 'Disc #'       },
  { key: 'genre',        label: 'Genre'        },
  { key: 'composer',     label: 'Composer'     },
  { key: 'mb',           label: 'MusicBrainz IDs', ids: ['mb_track_id', 'mb_artist_id', 'mb_album_id', 'mb_album_artist_id', 'mb_release_group_id', 'mb_release_track_id'] },
]
const sameValues = (a: string, b: string) => {
  const set = (s: string) => s.split(';').map(x => x.trim().toLowerCase()).filter(Boolean).sort().join(';')
  return set(a) === set(b)
}

interface FixProposal {
  track:   Track
  score:   number
  source:  string
  update:  Record<string, string>
  results: LookupResult[]       // every match, for picking another one
  picked:  LookupResult
}

// A tag's MusicBrainz ID goes with it: leaving out a wrong album leaves its ID out too.
const ID_OF: Record<string, string> = { album: 'mb_album_id', album_artist: 'mb_album_artist_id', artist: 'mb_artist_id' }

async function proposalFrom(track: Track, r: LookupResult, results: LookupResult[]): Promise<FixProposal> {
  const found = { ...r } as unknown as Record<string, string | null | undefined>
  if (r.mb_album_id) {
    try {
      // The release itself: its title, credited artist, original year, the track's position.
      const rel = await api.lookup.releaseTags(r.mb_album_id, r.mb_track_id)
      for (const [k, v] of Object.entries(rel)) if (v != null || k === 'genre' || k === 'composer') found[k] = v
    } catch { /* the track search's values stand */ }
  }
  const update: Record<string, string> = {}
  for (const f of FIX_FIELDS) for (const k of f.ids ?? [f.key]) {
    const v = found[k], cur = (track as unknown as Record<string, string | null>)[k] ?? ''
    if (v != null && v !== '' && !sameValues(v, cur)) update[k] = v
  }
  return { track, score: r.score, source: r.source, update, results, picked: r }
}

async function buildProposal(track: Track): Promise<FixProposal | null> {
  const results = await api.lookup.search(track.id)
  if (!results.length) return null
  const p = await proposalFrom(track, results[0], results)
  return Object.keys(p.update).length ? p : null
}

function showFixConfirmation(proposals: FixProposal[], onConfirm: (p: FixProposal[]) => Promise<void>) {
  const overlay = document.createElement('div')
  overlay.className = 'fix-confirm-overlay'

  const modal = document.createElement('div')
  modal.className = 'fix-confirm-modal'

  const header = document.createElement('div')
  header.className = 'fix-confirm-header'
  header.innerHTML = `
    <span class="fix-confirm-title">Auto-fix — ${proposals.length} track${proposals.length !== 1 ? 's' : ''}</span>
    <button class="btn btn-ghost btn-icon fix-confirm-close">✕</button>
  `

  // Field switches for every track: only the fields some proposal would change.
  const offered = FIX_FIELDS.filter(f => proposals.some(p => (f.ids ?? [f.key]).some(k => k in p.update)))
  const off = new Set<string>()
  const fieldsEl = document.createElement('div')
  fieldsEl.className = 'pr-options fix-fields'
  fieldsEl.innerHTML = offered.map(f => `<button type="button" class="tog" aria-pressed="true" data-field="${f.key}" title="Click to leave ${esc(f.label)} out of every track">${esc(f.label)}</button>`).join('')

  const body = document.createElement('div')
  body.className = 'fix-confirm-body'

  // Per track: left out entirely, its own fields left out, genres left out.
  const skip = new Set<number>()
  const offRows = proposals.map(() => new Set<string>())
  const offGenres = proposals.map(() => new Set<string>())
  const splitG = (g: string) => g.split(';').map(x => x.trim()).filter(Boolean)
  const rowOff = (pi: number, key: string) => off.has(key) || offRows[pi].has(key)

  const sections = proposals.map((_, pi) => {
    const section = document.createElement('div')
    section.className = 'fix-confirm-track'
    section.dataset.p = String(pi)
    body.appendChild(section)
    return section
  })

  const render = (pi: number) => {
    const p = proposals[pi], section = sections[pi]
    const pct = Math.round(p.score * 100)
    const scoreClass = pct >= 90 ? 'score-high' : pct >= 70 ? 'score-mid' : 'score-low'
    const rows = FIX_FIELDS
      .filter(f => f.ids ? f.ids.some(k => p.update[k] && p.update[k] !== ((p.track as unknown as Record<string, string | null>)[k] ?? '')) : p.update[f.key] != null)
      .map(f => {
        const ids = f.ids ? f.ids.filter(k => k in p.update && !Object.entries(ID_OF).some(([t, id]) => id === k && rowOff(pi, t))) : []
        const had = (k: string) => (p.track as unknown as Record<string, string | null>)[k] ?? ''
        const replaced = ids.filter(k => had(k) && had(k) !== p.update[k])
        const added = ids.filter(k => !had(k) && p.update[k])
        const idName = (k: string) => k.replace(/^mb_|_id$/g, '').replace('_', ' ')
        const proposed = f.ids ? ids.map(k => k.replace(/^mb_|_id$/g, '').replace('_', ' ')).join(', ') : p.update[f.key]
        const current  = f.ids ? '' : (p.track[f.key as keyof Track] as string | null) ?? ''
        const idTip = replaced.map(k => `${k.replace(/^mb_|_id$/g, '').replace('_', ' ')}: ${had(k)} → ${p.update[k]}`).join('\n')
        const isOff = rowOff(pi, f.key)
        const tip = off.has(f.key) ? 'Left out of every track (switch above)' : isOff ? 'Click to write this' : 'Click to leave this out'
        return `<tr data-row="${f.key}" class="fix-row${isOff ? ' fix-row-off' : ''}${off.has(f.key) ? ' fix-row-locked' : ''}" title="${tip}">
          <td class="fix-col-field">${esc(f.label)}</td>
          <td class="fix-col-current">${f.ids ? (replaced.length ? `<span class="mbid-chip" title="${esc('Replaces MusicBrainz IDs it already has:\n' + idTip)}">⚠ replaces ${replaced.length}</span>` : `<span class="fix-empty" title="${esc('Added where it has none:\n' + added.map(idName).join(', '))}">added ${added.length}</span>`) : current ? esc(current) : '<span class="fix-empty">empty</span>'}</td>
          <td class="fix-col-arrow">→</td>
          <td class="fix-col-proposed">${f.key === 'genre'
            ? splitG(proposed).map(g => `<button type="button" class="mbb-chip ${offGenres[pi].has(g) ? 'mbb-off' : 'mbb-new'}" data-genre="${esc(g)}" title="Click to leave this genre out">${esc(g)}</button>`).join(' ')
            : esc(proposed)}</td>
        </tr>`
      }).join('')
    const matches = p.results.map((r, ri) => `
      <li class="fix-match${r === p.picked ? ' fix-match-on' : ''}" data-r="${ri}">
        <span class="fix-match-pick">
          <span class="lookup-score ${r.score >= 0.9 ? 'score-high' : r.score >= 0.7 ? 'score-mid' : 'score-low'}">${Math.round(r.score * 100)}%</span>
          ${esc(r.title || '(unknown)')} · ${esc(r.artist || '')}${r.album ? ' · ' + esc(r.album) : ''}${r.year ? ' · ' + esc(r.year) : ''}
        </span>
        ${r.mb_track_id ? '<button type="button" class="lookup-editions-btn" data-editions>Editions ▾</button>' : ''}
      </li>`).join('')
    section.classList.toggle('fix-track-skip', skip.has(pi))
    section.innerHTML = `
      <div class="fix-confirm-track-header">
        <span class="fix-confirm-track-name">${esc(p.track.title || p.track.filename)}</span>
        <span class="lookup-score ${scoreClass}">${pct}%</span>
        <span class="fix-confirm-source">${esc(p.source)}</span>
        <button type="button" class="lookup-editions-btn" data-other>Other matches ▾</button>
        <button type="button" class="fix-skip" data-skip title="${skip.has(pi) ? 'Put this track back' : 'Leave this track out'}">${skip.has(pi) ? '↺' : '✕'}</button>
      </div>
      <ul class="fix-matches" hidden>${matches}</ul>
      ${rows ? `<table class="fix-confirm-table"><tbody>${rows}</tbody></table>`
              : '<p class="fix-empty-note">This match changes nothing.</p>'}
    `
  }
  proposals.forEach((_, pi) => render(pi))

  const footer = document.createElement('div')
  footer.className = 'fix-confirm-footer'
  const cancelBtn = document.createElement('button')
  cancelBtn.className = 'btn btn-ghost'
  cancelBtn.textContent = 'Cancel'
  const applyBtn = document.createElement('button')
  applyBtn.className = 'btn btn-primary'
  // The proposals minus skipped tracks and left-out fields (and any left empty).
  const chosen = () => proposals.map((p, pi) => {
    if (skip.has(pi)) return { ...p, update: {} }
    const dropped = new Set<string>()
    for (const f of FIX_FIELDS) if (rowOff(pi, f.key)) {
      for (const k of f.ids ?? [f.key]) dropped.add(k)
      if (ID_OF[f.key]) dropped.add(ID_OF[f.key])
    }
    const update = Object.fromEntries(Object.entries(p.update).filter(([k]) => !dropped.has(k)))
    if (update.genre && offGenres[pi].size) {
      const keep = splitG(update.genre).filter(g => !offGenres[pi].has(g))
      if (keep.length) update.genre = keep.join('; '); else delete update.genre
    }
    return { ...p, update }
  }).filter(p => Object.keys(p.update).length)
  const label = () => {
    const n = chosen().length
    applyBtn.textContent = `Apply to ${n} track${n !== 1 ? 's' : ''}`
    applyBtn.disabled = !n
  }
  label()

  // Another match (or another edition of one) for a track: its proposal is rebuilt.
  const pick = async (pi: number, r: LookupResult) => {
    const p = proposals[pi]
    sections[pi].querySelector<HTMLElement>('.fix-confirm-table, .fix-empty-note')?.replaceWith(
      Object.assign(document.createElement('p'), { className: 'fix-empty-note', textContent: 'Looking up…' }))
    proposals[pi] = await proposalFrom(p.track, r, p.results.includes(r) ? p.results : [...p.results, r])
    offGenres[pi].clear()
    skip.delete(pi)
    render(pi)
    label()
  }

  body.addEventListener('click', async e => {
    const el = e.target as HTMLElement
    const section = el.closest<HTMLElement>('.fix-confirm-track')
    if (!section) return
    const pi = Number(section.dataset.p), p = proposals[pi]
    const chip = el.closest<HTMLElement>('[data-genre]')
    if (chip) {
      const set = offGenres[pi], g = chip.dataset.genre!
      if (!set.delete(g)) set.add(g)
      chip.classList.toggle('mbb-off', set.has(g)); chip.classList.toggle('mbb-new', !set.has(g))
      label()
      return
    }
    if (el.closest('[data-skip]')) {
      if (!skip.delete(pi)) skip.add(pi)
      render(pi); label()
      return
    }
    const row = el.closest<HTMLElement>('tr[data-row]')
    if (row) {
      const key = row.dataset.row!
      if (off.has(key) || skip.has(pi)) return
      if (!offRows[pi].delete(key)) offRows[pi].add(key)
      render(pi); label()
      return
    }
    if (el.closest('[data-other]')) {
      const ul = section.querySelector<HTMLElement>('.fix-matches')!
      ul.hidden = !ul.hidden
      return
    }
    const li = el.closest<HTMLElement>('.fix-match')
    if (!li) return
    const r = p.results[Number(li.dataset.r)]
    if (el.closest('[data-editions]')) {
      let list = li.querySelector<HTMLElement>('.lookup-editions')
      if (list) { list.hidden = !list.hidden; return }
      list = document.createElement('ul')
      list.className = 'lookup-editions'
      list.innerHTML = '<li class="lookup-editions-note">Loading editions…</li>'
      li.appendChild(list)
      try {
        const releases = await api.lookup.releases(r.mb_track_id!)
        list.innerHTML = releases.length ? '' : '<li class="lookup-editions-note">No releases found</li>'
        for (const rel of releases) {
          const row = document.createElement('li')
          row.className = 'lookup-edition'
          const bits = [rel.year, rel.country, rel.format, rel.track_count ? `${rel.track_count} tracks` : null].filter(Boolean).join(' · ')
          row.innerHTML = `<span class="lookup-edition-album">${esc(rel.album || '(unknown)')}</span><span class="lookup-edition-meta">${esc(bits)}</span>`
          row.addEventListener('click', ev => {
            ev.stopPropagation()
            void pick(pi, { ...r, album: rel.album, year: rel.year, mb_album_id: rel.mb_album_id })
          })
          list.appendChild(row)
        }
      } catch (err) {
        list.innerHTML = `<li class="lookup-editions-note">Error: ${esc(errText(err))}</li>`
      }
      return
    }
    if (el.closest('.lookup-editions')) return
    if (r !== p.picked) void pick(pi, r)
  })
  fieldsEl.addEventListener('click', e => {
    const b = (e.target as HTMLElement).closest<HTMLElement>('[data-field]')
    if (!b) return
    const key = b.dataset.field!, on = off.has(key)
    if (on) off.delete(key); else off.add(key)
    const name = FIX_FIELDS.find(f => f.key === key)!.label
    b.setAttribute('aria-pressed', String(on))
    b.title = on ? `Click to leave ${name} out of every track` : `${name} is left out of every track; click to write it`
    proposals.forEach((_, pi) => render(pi))
    label()
  })
  footer.append(cancelBtn, applyBtn)

  modal.append(header, fieldsEl, body, footer)
  overlay.appendChild(modal)
  document.body.appendChild(overlay)

  const close = () => overlay.remove()
  cancelBtn.addEventListener('click', close)
  header.querySelector<HTMLElement>('.fix-confirm-close')!.addEventListener('click', close)
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })

  applyBtn.addEventListener('click', async () => {
    applyBtn.disabled = true
    applyBtn.textContent = 'Applying…'
    try { await onConfirm(chosen()) } finally { close() }
  })
}

async function applyProposals(proposals: FixProposal[]) {
  let saved = 0
  let last
  for (const p of proposals) {
    try { last = await api.tags.update(p.track.id, p.update); saved++ } catch { /* skip */ }
  }
  editToast(last, `${saved} track${saved !== 1 ? 's' : ''}`)
  state.qualityIssues = null
  if (state.sidebarMode === 'tags') await loadLibrary()
  await loadTracks()
  if (state.sidebarMode === 'quality') await renderQualityPanel()
  await fillEditorForm()
  await refreshUndoButton()
}

async function gatherProposals(tracks: Track[], setLabel: (s: string) => void): Promise<FixProposal[]> {
  const proposals: FixProposal[] = []
  for (let i = 0; i < tracks.length; i++) {
    setLabel(tracks.length === 1 ? 'Looking up…' : `Looking up ${i + 1}/${tracks.length}…`)
    try { const p = await buildProposal(tracks[i]); if (p) proposals.push(p) } catch { /* skip */ }
  }
  return proposals
}

const autoFixBtn = document.getElementById('auto-fix-btn') as HTMLButtonElement

autoFixBtn.addEventListener('click', async () => {
  const tracks = state.tracks.filter(t => state.selectedIds.has(t.id))
  if (!tracks.length) return
  autoFixBtn.disabled = true
  const proposals = await gatherProposals(tracks, s => { autoFixBtn.textContent = s })
  autoFixBtn.disabled = false
  autoFixBtn.textContent = 'Auto-fix'
  if (!proposals.length) { toast('No matches found', 'info'); return }
  showFixConfirmation(proposals, applyProposals)
})

const fixAllBtn      = document.getElementById('fix-all-btn') as HTMLButtonElement
const dedupeBtn      = document.getElementById('dedupe-btn') as HTMLButtonElement
const albumsBtn      = document.getElementById('albums-btn') as HTMLButtonElement
const refileBtn      = document.getElementById('refile-btn') as HTMLButtonElement
const qualityToolbar = document.getElementById('quality-toolbar') as HTMLElement

const afterDedupe = async () => {
  state.qualityIssues = null
  await loadTracks()
  await renderQualityPanel()
  await refreshUndoButton()
}
// With tracks selected: only their groups, those copies kept.
dedupeBtn.addEventListener('click', () => openDuplicates(afterDedupe, undefined, [...state.selectedIds]))
albumsBtn.addEventListener('click', () => openAlbumCompare(afterDedupe))

// "Missing lyrics" view: look up the selection, or every track listed, in the
// background (Settings → Background); what's found is staged for review.
lyricsLookupBtn.addEventListener('click', async () => {
  // The selection, else exactly the tracks listed (filters included).
  let ids: number[]
  try { ids = state.selectedIds.size ? [...state.selectedIds] : (await api.library.trackIds(viewParams())).ids }
  catch (e) { toast(`Lyrics lookup failed: ${errText(e)}`, 'error'); return }
  const what = `${state.selectedIds.size ? 'the selected' : 'the listed'} ${plural(ids.length, 'track')}`
  const overlay = document.createElement('div')
  overlay.className = 'modal-overlay'
  overlay.innerHTML = `
    <div class="modal-card">
      <div class="modal-title">Look up lyrics</div>
      <div>Look up ${esc(what)} in the background. Each track goes through its lyrics group's queries. Found lyrics are ${stageChanges ? 'staged for Review' : 'written'}; tracks LRCLIB calls instrumental move to No lyrics.</div>
      <div class="al-dim">Tracks already looked up with nothing found are skipped.</div>
      ${lyricsRetryDays > 0 ? `<label class="lookup-retry"><input type="checkbox" id="lk-retry" /> <span>Also retry tracks not found more than ${lyricsRetryDays} days ago</span></label>` : ''}
      <div class="modal-actions">
        <button type="button" class="btn btn-ghost" id="lk-cancel">Cancel</button>
        <button type="button" class="btn btn-primary" id="lk-go">Look up</button>
      </div>
    </div>`
  document.body.appendChild(overlay)
  const close = () => overlay.remove()
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })
  overlay.querySelector('#lk-cancel')!.addEventListener('click', close)
  overlay.querySelector('#lk-go')!.addEventListener('click', async () => {
    const retry = overlay.querySelector<HTMLInputElement>('#lk-retry')?.checked
    close()
    lyricsLookupBtn.disabled = true
    try {
      const r = await api.lyrics.lookup({ track_ids: ids, retry_days: retry ? lyricsRetryDays : null })
      if (!r.job_id) { toast('Nothing to look up — every track listed was already tried (Search… one by hand)', 'info'); return }
      toast(`Looking up lyrics for ${r.tracks.toLocaleString()} tracks — progress under Settings → Background`, 'info')
      pollLyrics(r.job_id)
      watchJobs()
    } catch (e) {
      toast(`Lyrics lookup failed: ${errText(e)}`, 'error')
    } finally {
      lyricsLookupBtn.disabled = false
    }
  })
  overlay.querySelector<HTMLButtonElement>('#lk-go')!.focus()
})

function applyRetryDays(days: number | undefined) {
  lyricsRetryDays = days ?? 30
  setRetryDays(lyricsRetryDays)
}

function pollLyrics(jobId: string) {
  const timer = setInterval(async () => {
    try {
      const job = await api.jobs.get(jobId)
      if (job.status === 'running' || job.status === 'pending') return
      clearInterval(timer)
      const found = `${(job.changed ?? 0).toLocaleString()} of ${job.scanned.toLocaleString()} found`
      if (job.status === 'done') toast(`Lyrics lookup done — ${found}${stageChanges ? ', staged for Review' : ''}`, 'success')
      else if (job.status === 'cancelled') toast(`Lyrics lookup cancelled — ${found}`, 'info')
      else toast(`Lyrics lookup ${job.status}: ${job.error ?? ''}`, 'error')
      await refreshReviewButton()
      await refreshAfterEdit()
    } catch { clearInterval(timer) }
  }, 3000)
}

// "Not in layout" view: stage moves for the CHOSEN tracks only -- never the
// whole list in one click (that was the 11-01 Organize incident).
refileBtn.addEventListener('click', () => {
  const ids = [...state.selectedIds]
  if (!ids.length) { toast('Select the tracks to re-file first', 'info'); return }
  openLayoutMove(ids, stageChanges, async (staged) => {
    state.qualityIssues = null
    await (staged ? refreshAfterStage() : refreshAfterWrite())
    await renderQualityPanel()
  })
})
document.getElementById('layout-move-btn')!.addEventListener('click', () => {
  const ids = [...state.selectedIds]
  if (ids.length) openLayoutMove(ids, stageChanges, staged => staged ? refreshAfterStage() : refreshAfterWrite())
})
document.getElementById('library-move-btn')!.addEventListener('click', async () => {
  const ids = [...state.selectedIds]
  if (!ids.length) return
  try {
    const libs = (await api.settings.libraries()).filter(l => l.active).map(l => ({ name: l.name, path: l.path }))
    openLayoutMove(ids, stageChanges, staged => staged ? refreshAfterStage() : refreshAfterWrite(), libs)
  } catch (e) { toast(`Couldn't list the libraries: ${errText(e)}`, 'error') }
})

fixAllBtn.addEventListener('click', async () => {
  const tracks = [...state.tracks]
  if (!tracks.length) return
  fixAllBtn.disabled = true
  const proposals = await gatherProposals(tracks, s => { fixAllBtn.textContent = s })
  fixAllBtn.disabled = false
  fixAllBtn.textContent = 'Fix All'
  if (!proposals.length) { toast('No matches found', 'info'); return }
  showFixConfirmation(proposals, applyProposals)
})

// ─── Scan status ──────────────────────────────────────────────────────────────

// Every background job lights the indicators (topbar pill, Settings →
// Background dot, status bar): a scan from state.scanJob, the rest
// (conversions, lyrics, fingerprints) from watchJobs below.
let otherJobs: import('./api').ScanJob[] = []
const statusBgEl = document.getElementById('status-bg')!
const JOB_VERB: Record<string, string> = { convert: 'Converting', lyrics: 'Looking up lyrics', fingerprint: 'Fingerprinting' }

function jobText(job: import('./api').ScanJob): string {
  if (job.kind && job.kind !== 'scan') {
    const verb = JOB_VERB[job.kind] ?? 'Working'
    return job.total ? `${verb}… ${job.scanned.toLocaleString()}/${job.total.toLocaleString()}` : `${verb}…`
  }
  const listing = job.phase === 'listing' || (!job.scanned && job.phase !== 'reading')
  const pct = job.total && !listing ? Math.round((job.scanned / job.total) * 100) : 0
  return job.status === 'pending' ? 'Starting scan…'
    : listing ? `Finding files… ${job.total ? job.total.toLocaleString() : ''}`
    : `Scanning… ${job.scanned.toLocaleString()}/${job.total.toLocaleString()} (${pct}%)`
}

function renderScanStatus() {
  const scan = state.scanJob && (state.scanJob.status === 'running' || state.scanJob.status === 'pending') ? state.scanJob : null
  const live = [...(scan ? [scan] : []), ...otherJobs]
  scanStatusEl.hidden = statusBgEl.hidden = !live.length
  document.getElementById('bg-dot')!.hidden = !live.length
  if (!live.length) { scanStatusEl.textContent = statusBgEl.textContent = ''; return }
  const text = jobText(live[0]) + (live.length > 1 ? ` +${live.length - 1}` : '')
  scanStatusEl.textContent = text
  statusBgEl.textContent = text
  statusBgEl.title = live.map(jobText).join('\n') + '\nClick for Settings → Background'
}

// Non-scan jobs: polled while any runs. Started by a job starting here
// (the tggr:job event) or one found running at load.
let jobsTimer: ReturnType<typeof setInterval> | null = null
async function watchJobs() {
  const tick = async () => {
    try {
      const jobs = await api.jobs.list()
      otherJobs = jobs.filter(j => j.kind && j.kind !== 'scan' && (j.status === 'running' || j.status === 'pending'))
    } catch { otherJobs = [] }
    renderScanStatus()
    if (!otherJobs.length && jobsTimer) { clearInterval(jobsTimer); jobsTimer = null }
  }
  await tick()
  if (otherJobs.length && !jobsTimer) jobsTimer = setInterval(tick, 2000)
}
window.addEventListener('tggr:job', () => { watchJobs() })
// Config disk meter: the database and the trash share one volume, and a full
// one fails every write ("database or disk is full"). Amber from 80 %, red from 90 %.
const statusDiskEl = document.getElementById('status-disk')!
async function refreshDisk() {
  try {
    const d = await api.library.disk()
    const pct = d.total ? Math.round(d.used / d.total * 100) : 0
    statusDiskEl.hidden = !d.total
    statusDiskEl.classList.toggle('disk-warn', pct >= 80 && pct < 90)
    statusDiskEl.classList.toggle('disk-full', pct >= 90)
    statusDiskEl.querySelector<HTMLElement>('.status-disk-bar > span')!.style.width = `${Math.min(100, pct)}%`
    statusDiskEl.querySelector('.status-disk-pct')!.textContent = `${pct}%`
    statusDiskEl.title = `Config disk: ${fmtBytes(d.used)} of ${fmtBytes(d.total)} used (${pct}%), ${fmtBytes(d.free)} free\n` +
      `Database ${fmtBytes(d.db_bytes)}` + (d.old_trash_bytes ? ` · old trash here ${fmtBytes(d.old_trash_bytes)}` : '') +
      `\nTrash (on the music share) ${fmtBytes(d.trash_bytes - (d.old_trash_bytes ?? 0))}\nClick for Trash and History settings`
  } catch { /* not signed in yet */ }
}
statusDiskEl.addEventListener('click', async () => {
  if (!settingsModal.classList.contains('open')) await openSettings()
  showSettingsTab('settings')
  showSettingsSection('writing')
  document.getElementById('settings-trash')!.scrollIntoView({ block: 'start' })
})
refreshDisk()
setInterval(refreshDisk, 5 * 60 * 1000)

statusBgEl.addEventListener('click', async () => {
  if (!settingsModal.classList.contains('open')) await openSettings()
  showSettingsTab('background')
})

// ─── Data loading ─────────────────────────────────────────────────────────────

async function loadLibrary() {
  try {
    const [artists, albums] = await Promise.all([
      api.library.artists(),
      api.library.albums(),
    ])
    state.artists = artists
    // Group albums by artist; expand all artists by default
    state.albumsByArtist = new Map()
    for (const alb of albums) {
      const key = alb.artist ?? ''
      if (!state.albumsByArtist.has(key)) {
        state.albumsByArtist.set(key, [])
      }
      state.albumsByArtist.get(key)!.push(alb)
    }
    // Values change with every write: refetch the open tags, forget the rest.
    const open = [...state.expandedTags]
    state.tagValues = new Map()
    state.nodeValues = new Map()
    await Promise.all(open.map(loadTagValues))
    await Promise.all([...state.expandedNodes].map(k => loadNodeValues(parsePath(k))))
    renderTagsPanel()
  } catch (e) {
    toast(`Failed to load library: ${e}`, 'error')
  }
}

function expandedPaths(node: DirNode | null, out: string[] = []): string[] {
  if (!node) return out
  if (node.expanded && node.path) out.push(node.path)
  for (const c of node.children ?? []) expandedPaths(c, out)
  return out
}

// Folders changed while the Files tab was hidden: reload it when it's next shown.
let treeStale = false

async function loadTree() {
  treeStale = false
  // Reloading after a write: re-open what was open (folders that moved away just stay shut).
  const reopen = expandedPaths(state.rootNode).sort((a, b) => a.length - b.length)
  try {
    const result = await api.fs.tree()
    const name = result.path
      ? (result.path.split('/').filter(Boolean).pop() ?? result.path)
      : 'Music Library'
    state.rootNode = {
      name,
      path:     result.path,
      children: result.dirs.map(d => ({ name: d.name, path: d.path, hasDirs: d.has_dirs, tracks: d.tracks, unreadable: d.unreadable, children: null, loading: false, expanded: false })),
      loading:  false,
      expanded: true,
    }
    for (const path of reopen) {
      const node = findDirNode(path)
      if (node && node !== state.rootNode && !node.expanded) await expandDirNode(node)
    }
    renderFilesPanel()
  } catch (e) {
    toast(`Failed to load directory tree: ${e}`, 'error')
  }
}

async function expandDirNode(node: DirNode) {
  if (node.loading) return
  if (node.children !== null) {
    node.expanded = !node.expanded
    renderFilesPanel()
    return
  }
  node.loading = true
  renderFilesPanel()
  try {
    const result = await api.fs.tree(node.path)
    node.children = result.dirs.map(d => ({ name: d.name, path: d.path, hasDirs: d.has_dirs, tracks: d.tracks, unreadable: d.unreadable, children: null, loading: false, expanded: false }))
    node.expanded  = true
    node.loading   = false
  } catch (e) {
    node.loading = false
    toast(`Failed to expand directory: ${e}`, 'error')
  }
  renderFilesPanel()
}

async function loadTracks() {
  leaveHome()
  gridCommit()
  recordView()
  trackLoading.hidden = false
  trackTbody.innerHTML = ''
  trackEmpty.hidden = true

  try {
    let result
    if (state.sidebarMode === 'quality' && !state.query && !state.selectedIssue) {
      state.tracks = []; state.total = 0; renderTracks(); renderPagination(); return
    }
    if (state.sidebarMode === 'quality' && !state.query && state.selectedIssue === 'missing_files') {
      result = await api.library.dead()
    } else {
      result = await api.library.tracks({ ...viewParams(), limit: state.pageSize, offset: state.offset })
      // Past the end (the view shrank): back to its last page.
      if (!result.tracks.length && state.offset > 0 && result.total > 0) {
        state.offset = Math.floor((result.total - 1) / state.pageSize) * state.pageSize
        result = await api.library.tracks({ ...viewParams(), limit: state.pageSize, offset: state.offset })
      }
    }
    state.unreadable = { total: 0, files: [] }
    if (state.sidebarMode === 'files' && state.selectedDirectory && !state.query && !filtersActive()) {
      try { state.unreadable = await api.library.unreadable(state.selectedDirectory) } catch { /* listed or not, the tracks still show */ }
    }
    if (!state.unreadable.total && emptiedInPlace(result.total)) { trackLoading.hidden = true; leaveEmptiedView(); return }
    state.tracks = result.tracks.map(overlayStaged)
    state.total  = result.total
    missingRows = []
    void refreshReviewButton()        // no track shows as staged without the Review button
    renderTracks()
    void loadMissing()
    renderPagination()
    if (state.viewMode === 'albums' && albumStyle === 'list') renderAlbumList()   // same filters as the tracks
    setSearchInvalid('')
  } catch (e) {
    trackLoading.hidden = true
    // A regex half typed: say so on the box, not with a toast per keystroke.
    const bad = /→ 400: .*"(Bad regex: [^"]*)"/.exec(String(e))
    if (bad) { setSearchInvalid(bad[1]); state.tracks = []; state.total = 0; renderPagination(); return }
    toast(`Failed to load tracks: ${e}`, 'error')
  }
}

// ─── Scan ─────────────────────────────────────────────────────────────────────

/** Primary (first-time setup) until there are tracks. */
async function updateScanBtnStyle() {
  try { scanBtn.classList.toggle('btn-primary', (await api.about()).tracks === 0) } catch { /* keep as is */ }
}

/** The folder the header's Scan covers: the Files tab's selection, any level; else everything. */
function scanTarget(): string | undefined {
  return state.sidebarMode === 'files' ? state.selectedDirectory ?? undefined : undefined
}

function updateScanBtns() {
  const dir = scanTarget()
  scanBtn.disabled = state.scanPollTimer !== null
  scanBtn.textContent = dir ? `Scan ${dir.split('/').filter(Boolean).pop()}` : 'Scan all'
  scanBtn.title = dir ? `Scan ${shortPath(dir)} — new, changed and removed files` : 'Scan the whole library'
  const movable = isMovableFolder(state.selectedDirectory)
  moveFolderBtn.disabled = renameFolderBtn.disabled = !movable
}

async function startScan(directory?: string) {
  try {
    scanBtn.disabled = true
    const { job_id } = await api.jobs.startScan(directory)
    pollScan(job_id)
  } catch (e) {
    const msg = String(e).includes('409') ? 'A scan is already running' : `Scan failed to start: ${e}`
    toast(msg, 'error')
    updateScanBtns()
  }
}

function pollScan(jobId: string) {
  if (state.scanPollTimer) clearInterval(state.scanPollTimer)
  state.scanPollTimer = setInterval(async () => {
    try {
      const job = await api.jobs.get(jobId)
      state.scanJob = job
      renderScanStatus()
      if (job.status !== 'running' && job.status !== 'pending') {
        clearInterval(state.scanPollTimer!)
        state.scanPollTimer = null
        updateScanBtns()
        updateScanBtnStyle()
        if (job.status === 'done') {
          toast(`Scan complete — ${job.total.toLocaleString()} files, ${(job.changed ?? 0).toLocaleString()} changed`, 'success')
          state.qualityIssues = null
          await loadLibrary()
          await loadTree()
          await loadTracks()
          if (state.sidebarMode === 'quality') await renderQualityPanel()
        } else if (job.status === 'cancelled') {
          toast('Scan cancelled — what it read is kept', 'info')
          await loadTracks()
        } else {
          toast(`Scan ${job.status}: ${job.error ?? ''}`, 'error')
        }
        renderScanStatus()
      }
    } catch (e) {
      clearInterval(state.scanPollTimer!)
      state.scanPollTimer = null
      updateScanBtns()
      toast(`Scan polling failed: ${e}`, 'error')
    }
  }, 1000)
}

// ─── Tag saving ───────────────────────────────────────────────────────────────

async function saveTags(e: Event) {
  e.preventDefault()
  const update: Record<string, string> = {}
  // Only fields the user changed: the form may stand for tracks on other
  // pages whose values it doesn't show, so re-sending the rest could clobber them.
  for (const field of TAG_FIELDS) {
    const el = tagForm.elements.namedItem(field) as HTMLInputElement | HTMLTextAreaElement | null
    if (!el || (el as HTMLElement).dataset.dirty !== '1') continue
    update[field] = el.value
  }
  const cb = compilationCheckbox()
  if (cb.dataset.dirty === '1' && !cb.indeterminate) update.compilation = cb.checked ? '1' : ''
  // Attach MB IDs from pending lookup result
  if (state.pendingLookupResult) {
    const r = state.pendingLookupResult
    if (r.mb_track_id)        update.mb_track_id        = r.mb_track_id
    if (r.mb_artist_id)       update.mb_artist_id       = r.mb_artist_id
    if (r.mb_album_id)        update.mb_album_id        = r.mb_album_id
    if (r.mb_album_artist_id) update.mb_album_artist_id = r.mb_album_artist_id
  }

  const chips = state.selectedIds.size > 1 ? [...valueChips].filter(([, c]) => c.dirty) : []
  if (Object.keys(update).length === 0 && !chips.length) { toast('No changes to save', 'info'); return }

  const ids = [...state.selectedIds]
  try {
    let res: import('./api').EditResult | undefined
    if (Object.keys(update).length) {
      res = ids.length === 1
        ? await api.tags.update(ids[0], update)
        : await api.tags.bulk(ids, update)
    }
    for (const [field, c] of chips) {
      const r = await api.tags.editValues(ids, field, c.add, c.remove)
      if (r.changed || !res) res = r
      state.tagValues.delete(field)
    }
    const what = ids.length === 1 ? 'tags' : `tags on ${ids.length} tracks`

    // Write cover art from Cover Art Archive if one was selected via lookup
    if (state.pendingCoverAlbumId) {
      const albumId = state.pendingCoverAlbumId
      try {
        // Where Settings → Cover Art says, staged with the tags' review.
        const cov = await api.covers.set(ids, { mb_album_id: albumId })
        state.pendingCoverAlbumId = null
        state.pendingLookupResult = null
        state.coverBust++
        if (cov.errors.length) toast(`Cover art: ${cov.errors[0].error}`, 'error')
        editToast(res ?? cov, `${what} and cover art`)
      } catch (e) {
        toast(`Cover art failed: ${errText(e)}`, 'error')
      }
    } else {
      state.pendingLookupResult = null
      editToast(res, what)
    }

    state.qualityIssues = null
    if (state.sidebarMode === 'tags') await loadLibrary()
    await loadTracks()
    await fillEditorForm()
    await refreshUndoButton()
  } catch (e) {
    toast(`Save failed: ${e}`, 'error')
  }
}

// ─── Normalize case ───────────────────────────────────────────────────────────

async function normalizeCaseBulk() {
  const selected = state.tracks.filter(t => state.selectedIds.has(t.id))
  if (!selected.length) return

  const tasks: Array<Promise<import('./api').EditResult>> = []
  let changeCount = 0

  for (const track of selected) {
    const upd: Record<string, string> = {}
    for (const field of NORMALIZE_FIELDS) {
      const val = track[field] as string | null
      if (needsNormalization(val)) upd[field as string] = toTitleCase(val!)
    }
    if (Object.keys(upd).length) {
      changeCount++
      tasks.push(api.tags.update(track.id, upd))
    }
  }

  if (!tasks.length) { toast('No tags needed normalization', 'info'); return }

  normalizeCaseBtn.disabled = true
  try {
    const results = await Promise.all(tasks)
    editToast(results[0], `case on ${changeCount} track${changeCount !== 1 ? 's' : ''}`)
    state.qualityIssues = null
    if (state.sidebarMode === 'tags') await loadLibrary()
    await loadTracks()
    if (state.sidebarMode === 'quality') await renderQualityPanel()
    await fillEditorForm()
    await refreshUndoButton()
  } catch (e) {
    toast(`Normalize failed: ${e}`, 'error')
  } finally {
    normalizeCaseBtn.disabled = false
  }
}

// ─── Remove dead tracks ───────────────────────────────────────────────────────

async function removeFromLibrary() {
  const ids = [...state.selectedIds]
  if (!ids.length) return
  removeTracksBtn.disabled = true
  try {
    const { removed } = await api.library.removeTracks(ids)
    toast(`Removed ${removed} track${removed !== 1 ? 's' : ''} from library`, 'success')
    state.selectedIds.clear()
    state.qualityIssues = null
    await loadTracks()
    renderEditor()
    await renderQualityPanel()
    await refreshUndoButton()
  } catch (e) {
    toast(`Failed to remove tracks: ${e}`, 'error')
  } finally {
    removeTracksBtn.disabled = false
  }
}

// ─── Delete files ─────────────────────────────────────────────────────────────────

function deleteFiles() {
  const ids = [...state.selectedIds]
  if (!ids.length) return
  openDeleteFiles(ids, async () => {
    state.selectedIds.clear()
    await refreshAfterFolders()
  })
}


// ─── Folder move / rename ───────────────────────────────────────────────────────

function isMovableFolder(path: string | null): boolean {
  return path !== null && path !== ''
    && !state.musicDirs.includes(path)
    && !state.libraryRoots.some(r => r === path || r.startsWith(path + '/'))
}

function rootOf(path: string): string | undefined {
  return [...state.libraryRoots].sort((a, b) => b.length - a.length)
    .find(r => path.startsWith(r + '/'))
}

async function afterFolderStage(res: import('./api').EditResult, what: string) {
  if (res.staged) toast(`Staged ${what} — Review to write`, 'info')
  else if (res.missing) toast(`Nothing written: ${missingText(res.errors ?? [])}`, 'error')
  else if (res.errors?.length) toast(`${what} failed: ${res.errors[0].error}`, 'error')
  else toast(`Done: ${what}`, 'success')
  if (res.staged) { await refreshAfterStage(); return }
  if (state.selectedDirectory && !(await dirExists(state.selectedDirectory))) state.selectedDirectory = null
  await refreshAfterWrite()
}

async function dirExists(path: string): Promise<boolean> {
  try { await api.fs.tree(path); return true } catch { return false }
}

function showMoveFolder() {
  const src = state.selectedDirectory
  if (!src) return
  const from = rootOf(src)
  const rel = from ? src.slice(from.length + 1) : src.split('/').pop()!
  const overlay = document.createElement('div')
  overlay.className = 'modal-overlay'
  overlay.innerHTML = `
    <form class="modal-card modal-wide" id="mv-form">
      <div class="modal-title">Move folder</div>
      <div class="modal-path">${esc(shortPath(src))}</div>
      <label class="field-label">To library
        <select id="mv-root">${state.libraryRoots.map(r =>
          `<option value="${esc(r)}"${r === from ? ' selected' : ''}>${esc(shortPath(r))}</option>`).join('')}</select>
      </label>
      <label class="field-label">As folder
        <input id="mv-rel" type="text" autocomplete="off" value="${esc(rel)}" />
      </label>
      <div id="mv-preview" class="rename-preview"></div>
      <p class="settings-hint">Everything in the folder moves with it — cover art too. Staged: nothing moves until you write it from Review.</p>
      <div class="modal-actions">
        <button type="button" class="btn btn-ghost" id="mv-cancel">Cancel</button>
        <button type="submit" class="btn btn-primary">Stage move</button>
      </div>
    </form>`
  document.body.appendChild(overlay)
  const close = () => overlay.remove()
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })
  overlay.querySelector('#mv-cancel')!.addEventListener('click', close)
  const rootEl = overlay.querySelector<HTMLSelectElement>('#mv-root')!
  const relEl  = overlay.querySelector<HTMLInputElement>('#mv-rel')!
  const prevEl = overlay.querySelector<HTMLElement>('#mv-preview')!
  const dst = () => rootEl.value + '/' + relEl.value.split('/').map(p => p.trim()).filter(Boolean).join('/')
  const preview = () => { prevEl.textContent = '→ ' + shortPath(dst()) }
  rootEl.addEventListener('change', preview)
  relEl.addEventListener('input', preview)
  preview()
  relEl.focus()
  overlay.querySelector<HTMLFormElement>('#mv-form')!.addEventListener('submit', async (e) => {
    e.preventDefault()
    try {
      const res = await api.fs.move(src, dst())
      close()
      await afterFolderStage(res, `move of ${src.split('/').pop()}`)
    } catch (err) {
      toast(`Can't move: ${errText(err)}`, 'error')
    }
  })
}

function showRenameFolder() {
  const path = state.selectedDirectory
  if (!path) return
  const name = path.split('/').pop()!
  const overlay = document.createElement('div')
  overlay.className = 'modal-overlay'
  overlay.innerHTML = `
    <form class="modal-card modal-wide" id="rn-form">
      <div class="modal-title">Rename folder</div>
      <div class="modal-path">${esc(shortPath(path))}</div>
      <label class="field-label">New name<input id="rn-name" type="text" autocomplete="off" value="${esc(name)}" /></label>
      <div class="modal-actions">
        <button type="button" class="btn btn-ghost" id="rn-cancel">Cancel</button>
        <button type="submit" class="btn btn-primary">Stage rename</button>
      </div>
    </form>`
  document.body.appendChild(overlay)
  const close = () => overlay.remove()
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })
  overlay.querySelector('#rn-cancel')!.addEventListener('click', close)
  const input = overlay.querySelector<HTMLInputElement>('#rn-name')!
  input.focus()
  input.select()
  overlay.querySelector<HTMLFormElement>('#rn-form')!.addEventListener('submit', async (e) => {
    e.preventDefault()
    try {
      const res = await api.fs.rename(path, input.value)
      close()
      await afterFolderStage(res, `rename of ${name}`)
    } catch (err) {
      toast(`Can't rename: ${errText(err)}`, 'error')
    }
  })
}

moveFolderBtn.addEventListener('click', showMoveFolder)

// Bulk rename: list order = the view's order (counters number in that order).
document.getElementById('mb-album-btn')!.addEventListener('click', async () => {
  const ids = [...state.selectedIds]
  if (!ids.length) return
  // More than one album folder: match each, then approve the lot.
  let plan
  try { plan = await api.covers.plan(ids) } catch (e) { toast(`Match: ${errText(e)}`, 'error'); return }
  if (plan.albums.length > 1) openMbAlbums(plan.albums, refreshAfterEdit)
  else openMbAlbum(ids, refreshAfterEdit, { hasCover: plan.albums.some(a => a.folder || a.embedded > 0) })
})
// Add to MusicBrainz: POST the album to MusicBrainz's Add release page in a
// new tab (the server builds the fields); MusicBrainz sends you back with
// ?release_mbid=… once it's submitted (handleMbReturn).
const MB_ADD_KEY = 'tggr.mbAddPending'
// MusicBrainz opens in a tab tggr names, and its redirect back lands there.
// That tab hands the new release to the tab that started it (this page,
// found by TAB_ID over a BroadcastChannel) and closes, so you carry on in
// the view you left. If that tab is gone, the returning tab carries on itself.
const MB_WINDOW = 'tggr-musicbrainz'
const TAB_ID = Math.random().toString(36).slice(2)
const mbChannel = 'BroadcastChannel' in window ? new BroadcastChannel('tggr-musicbrainz') : null

function mbPending(): { ids: number[]; at: number; tab?: string } | null {
  try {
    const v = JSON.parse(localStorage.getItem(MB_ADD_KEY) || 'null')
    return v && Date.now() - v.at < 864e5 ? v : null
  } catch { return null }
}

mbChannel?.addEventListener('message', (e: MessageEvent) => {
  const d = e.data as { type?: string; release?: string }
  if (d?.type !== 'added' || !d.release) return
  const v = mbPending()
  if (!v || v.tab !== TAB_ID) return                 // another tggr tab started it
  try { localStorage.removeItem(MB_ADD_KEY) } catch { /* storage blocked */ }
  mbChannel.postMessage({ type: 'taken', release: d.release })
  window.focus()
  mbAddedNext(v.ids, d.release)
})

document.getElementById('mb-add-btn')!.addEventListener('click', async () => {
  const ids = [...state.selectedIds]
  if (!ids.length) return
  // Opened now, while the click still counts: a window opened after the
  // artist lookups would be blocked as a popup.
  const win = window.open('', MB_WINDOW)
  win?.document.write('<p id="mb-progress" style="font: 15px system-ui; padding: 2em">Looking up the artists on MusicBrainz…</p>')
  const progress = (text: string) => { const el = win?.document.getElementById('mb-progress'); if (el) el.textContent = text }
  let seed
  try {
    // One artist per request: a whole album's guests in one call outlasts the proxy's 30 s.
    const { lookup } = await api.lookup.mbSeedArtists(ids)
    const found: Record<string, { status: string; mbid: string | null }> = {}
    for (const [i, name] of lookup.entries()) {
      if (win?.closed) return
      progress(`Looking up the artists on MusicBrainz: ${i + 1} of ${lookup.length} (${name})…`)
      try { found[name] = await api.lookup.mbArtist(name) } catch { found[name] = { status: 'unknown', mbid: null } }
    }
    progress('Opening the Add release page…')
    seed = await api.lookup.mbSeed(ids, location.origin + location.pathname, found)
  } catch (e) {
    win?.close()
    toast(`Add to MusicBrainz: ${errText(e)}`, 'error'); return
  }
  try { localStorage.setItem(MB_ADD_KEY, JSON.stringify({ ids, at: Date.now(), tab: TAB_ID })) } catch { /* storage blocked */ }
  const form = document.createElement('form')
  form.method = 'POST'; form.action = seed.action; form.target = win ? MB_WINDOW : '_blank'; form.acceptCharset = 'UTF-8'
  for (const [k, v] of seed.fields) {
    const i = document.createElement('input'); i.type = 'hidden'; i.name = k; i.value = v; form.appendChild(i)
  }
  document.body.appendChild(form); form.submit(); form.remove()
  win?.focus()
  const a = seed.artists
  const todo = [
    a.ambiguous.length ? `pick ${a.ambiguous.join(', ')} (several on MusicBrainz)` : '',
    a.unknown.length ? `add ${a.unknown.join(', ')} (not on MusicBrainz)` : '',
    a.unchecked.length ? `link ${plural(a.unchecked.length, 'more artist')} (too many to look up)` : '',
  ].filter(Boolean)
  toast(`MusicBrainz is open with ${seed.album} filled in${a.linked ? `, ${plural(a.linked, 'artist')} already linked` : ''}.`
    + (todo.length ? ` Still to do there: ${todo.join('; ')}.` : ' Check it and submit.')
    + ' When you submit, this tab carries on.', 'info', 12000)
})

/** This page is MusicBrainz's redirect back (?release_mbid=…): hand it to the tab that started it. */
function handleMbReturn() {
  const p = new URLSearchParams(location.search)
  const rel = p.get('release_mbid')
  if (!rel) return
  p.delete('release_mbid')
  history.replaceState(history.state, '', location.pathname + (p.toString() ? '?' + p : '') + location.hash)
  const carryOn = () => {
    const v = mbPending()
    try { localStorage.removeItem(MB_ADD_KEY) } catch { /* storage blocked */ }
    if (!v) { toast(`Added to MusicBrainz (${rel}). Select the album and Match it to fill its IDs.`, 'success', 8000); return }
    mbAddedNext(v.ids, rel)
  }
  if (!mbChannel || !mbPending()?.tab) { carryOn(); return }
  let taken = false
  const onMsg = (e: MessageEvent) => {
    if (e.data?.type !== 'taken' || e.data.release !== rel) return
    taken = true
    mbChannel.removeEventListener('message', onMsg)
    window.close()
    // Still open (the browser wouldn't let a page close this tab): say where to look.
    setTimeout(() => toast('Added to MusicBrainz: carry on in the tggr tab you started from. This tab can be closed.', 'success', 15000), 300)
  }
  mbChannel.addEventListener('message', onMsg)
  mbChannel.postMessage({ type: 'added', release: rel })
  setTimeout(() => { if (!taken) { mbChannel.removeEventListener('message', onMsg); carryOn() } }, 1500)
}

/**
 * After Add to MusicBrainz: the release exists, so its disc ID can be attached
 * (the release editor has no field for it), then the album matched to it.
 */
async function mbAddedNext(ids: number[], rel: string) {
  let attach: string[] = []
  try { attach = (await api.lookup.discInfo(ids)).discs.map(d => d.attach_url).filter((u): u is string => !!u) } catch { /* no disc info */ }
  const relUrl = `https://musicbrainz.org/release/${encodeURIComponent(rel)}`
  const overlay = document.createElement('div')
  overlay.className = 'fix-confirm-overlay'
  overlay.innerHTML = `<div class="fix-confirm-modal" role="dialog" aria-label="Added to MusicBrainz">
      <div class="fix-confirm-header"><span class="fix-confirm-title">Added to MusicBrainz</span>
        <button class="btn btn-ghost btn-icon fix-confirm-close" aria-label="Close">✕</button></div>
      <div class="fix-confirm-body mb-next">
        <p>The release is in: <a href="${esc(relUrl)}" target="_blank" rel="noopener">view it ↗</a>.</p>
        ${attach.length ? `<p><b>1. Attach the disc ID.</b> MusicBrainz takes it only once the release exists. The link opens its Attach CD TOC page with this disc's ID filled in: search for the release you just added and pick it.</p>
        <p>${attach.map((u, i) => `<a class="btn btn-sm" href="${esc(u)}" target="_blank" rel="noopener">Attach disc ID${attach.length > 1 ? ` (disc ${i + 1})` : ''} ↗</a>`).join(' ')}</p>
        <p><b>2. Match the album</b> to the new release, to fill in its MusicBrainz IDs.</p>`
        : `<p>This rip has no disc ID to attach (ripped before the ripper recorded it: Tags ▾ → Disc IDs from track lengths). Match the album to the new release to fill in its MusicBrainz IDs.</p>`}
      </div>
      <div class="fix-confirm-footer"><button class="btn btn-primary" id="mb-next-match">Match album</button></div></div>`
  const close = () => overlay.remove()
  overlay.addEventListener('click', e => { if (e.target === overlay || (e.target as HTMLElement).closest('.fix-confirm-close')) close() })
  overlay.querySelector('#mb-next-match')!.addEventListener('click', () => { close(); openMbAlbum(ids, refreshAfterEdit, { release: rel }) })
  document.body.appendChild(overlay)
}

document.getElementById('disc-ids-btn')!.addEventListener('click', async () => {
  const ids = [...state.selectedIds]
  if (!ids.length) return
  toast('Working out disc IDs and checking MusicBrainz…', 'info')
  let res
  try { res = await api.lookup.discIds(ids) } catch (e) { toast(`Disc IDs: ${errText(e)}`, 'error'); return }
  showDiscIdResults(res.results)
  if (res.results.some(r => r.status === 'staged')) await (res.staged ? refreshAfterStage() : refreshAfterWrite())
})

function showDiscIdResults(results: DiscIdResult[]) {
  const line = (r: DiscIdResult) => {
    if (r.status === 'has one') return 'already has a disc ID'
    if (r.status === 'skipped') return `skipped: ${r.why}`
    const on = r.on_musicbrainz
    const where = on === undefined ? 'not checked on MusicBrainz (only the first 15 are)'
      : r.matches_album ? '✓ MusicBrainz has it on this album\'s release'
      : on.length ? `on MusicBrainz, on ${plural(on.length, 'other release')}: is this album matched to the right one?`
      : 'not on MusicBrainz yet: Attach it from the album (From the CD), or Add to MusicBrainz'
    return `<code>${esc(r.disc_id ?? '')}</code> · ${where}`
  }
  const staged = results.filter(r => r.status === 'staged').length
  const overlay = document.createElement('div')
  overlay.className = 'fix-confirm-overlay'
  overlay.innerHTML = `<div class="fix-confirm-modal" role="dialog" aria-label="Disc IDs from track lengths">
      <div class="fix-confirm-header"><span class="fix-confirm-title">Disc IDs from track lengths · ${plural(staged, 'disc')} staged</span>
        <button class="btn btn-ghost btn-icon fix-confirm-close" aria-label="Close">✕</button></div>
      <div class="fix-confirm-body"><table class="pr-table"><tbody>
        ${results.map(r => `<tr><td>${esc(r.album)}</td><td>${line(r)}</td></tr>`).join('')}
      </tbody></table>
      <p class="ma-dim">Worked out from each track's exact length: right for a plain audio CD, wrong for one with a hidden track before track 1 or a data track. Review lists the tags before anything is written.</p></div></div>`
  const close = () => overlay.remove()
  overlay.addEventListener('click', e => { if (e.target === overlay || (e.target as HTMLElement).closest('.fix-confirm-close')) close() })
  document.body.appendChild(overlay)
}

document.getElementById('lyrics-btn')!.addEventListener('click', () => {
  const ids = [...state.selectedIds]
  if (ids.length) openLyrics(ids, refreshAfterEdit)
})
document.getElementById('lyrics-group-btn')!.addEventListener('click', () => {
  const ids = [...state.selectedIds]
  if (ids.length) openGroupMembership(ids, async () => {
    await refreshAfterBulk()
    if (state.sidebarMode === 'groups') await renderGroupsPanel()
    refreshGroups()
  })
})
lyricsSearchBtn.addEventListener('click', () => {
  if (state.selectedIds.size !== 1) { toast('Select one track to search its lyrics', 'info'); return }
  openLyricsSearch([...state.selectedIds][0], undefined, refreshAfterEdit)
})
document.getElementById('covers-btn')!.addEventListener('click', () => {
  const ids = [...state.selectedIds]
  if (ids.length) openCovers(ids, async () => { state.qualityIssues = null; state.coverBust++; await refreshAfterEdit() })
})
document.getElementById('merge-albums-btn')!.addEventListener('click', () => {
  const ids = [...state.selectedIds]
  if (ids.length) openMergeAlbums(ids, refreshAfterEdit)
})
document.getElementById('fill-album-btn')!.addEventListener('click', () => {
  const ids = [...state.selectedIds]
  if (ids.length) openFillAlbum(ids, refreshAfterEdit)
})
document.getElementById('parse-names-btn')!.addEventListener('click', () => {
  const ids = [...state.selectedIds]
  if (ids.length) openParseNames(ids, refreshAfterEdit)
})
document.getElementById('bulk-rename-btn')!.addEventListener('click', () => {
  const onPage = state.tracks.filter(t => state.selectedIds.has(t.id)).map(t => t.id)
  const ids = onPage.length === state.selectedIds.size ? onPage : [...state.selectedIds]
  if (ids.length) openBulkRename(ids, refreshAfterStage)
})

// ─── Drag and drop: folders and tracks onto a folder in the Files tree ─────────
// A drop stages a move (same as Move…); nothing touches disk until written.

const DND_DIR = 'application/x-tggr-dir'
const DND_TRACKS = 'application/x-tggr-tracks'
let dragExpandTimer: ReturnType<typeof setTimeout> | null = null
let dragOverRow: HTMLElement | null = null

function dragBadge(e: DragEvent, text: string) {
  const el = document.createElement('div')
  el.className = 'drag-badge'
  el.textContent = text
  document.body.appendChild(el)
  e.dataTransfer!.setDragImage(el, -10, -10)
  setTimeout(() => el.remove(), 0)
}

dirTreeEl.addEventListener('dragstart', (e) => {
  const row = (e.target as HTMLElement).closest<HTMLElement>('.tree-row')
  if (!row?.dataset.path || !row.draggable) { e.preventDefault(); return }
  e.dataTransfer!.setData(DND_DIR, row.dataset.path)
  e.dataTransfer!.effectAllowed = 'move'
  dragBadge(e, '📁 ' + row.dataset.path.split('/').pop())
})

trackTbody.addEventListener('dragstart', (e) => {
  const tr = (e.target as HTMLElement).closest<HTMLTableRowElement>('tr')
  if (!tr?.dataset.id) return
  const id = parseInt(tr.dataset.id, 10)
  // Dragging an unselected row moves just that row; a selected one, the selection.
  if (!state.selectedIds.has(id)) {
    state.selectedIds.clear()
    state.selectedIds.add(id)
    renderTracks()
    renderEditor()
  }
  const ids = [...state.selectedIds]
  e.dataTransfer!.setData(DND_TRACKS, JSON.stringify(ids))
  e.dataTransfer!.effectAllowed = 'move'
  dragBadge(e, `♪ ${ids.length} track${ids.length !== 1 ? 's' : ''}`)
})

function clearDropTarget() {
  dragOverRow?.classList.remove('drop-target')
  dragOverRow = null
  if (dragExpandTimer) { clearTimeout(dragExpandTimer); dragExpandTimer = null }
}

dirTreeEl.addEventListener('dragover', (e) => {
  const types = e.dataTransfer?.types ?? []
  if (!types.includes(DND_DIR) && !types.includes(DND_TRACKS)) return
  const row = (e.target as HTMLElement).closest<HTMLElement>('.tree-row')
  if (!row?.dataset.path) { clearDropTarget(); return }
  e.preventDefault()
  e.dataTransfer!.dropEffect = 'move'
  if (row === dragOverRow) return
  clearDropTarget()
  dragOverRow = row
  row.classList.add('drop-target')
  // Hover a closed folder to open it, so drops can go deep.
  const node = findDirNode(row.dataset.path)
  if (node && !node.expanded) {
    dragExpandTimer = setTimeout(() => { expandDirNode(node) }, 700)
  }
})

dirTreeEl.addEventListener('dragleave', (e) => {
  if (!dirTreeEl.contains(e.relatedTarget as Node)) clearDropTarget()
})

dirTreeEl.addEventListener('drop', async (e) => {
  const row = (e.target as HTMLElement).closest<HTMLElement>('.tree-row')
  const target = row?.dataset.path
  clearDropTarget()
  if (!target) return
  e.preventDefault()
  const dir = e.dataTransfer!.getData(DND_DIR)
  const tracks = e.dataTransfer!.getData(DND_TRACKS)
  try {
    if (dir) {
      const name = dir.split('/').pop()!
      if (target === dir || target.startsWith(dir + '/') || dir.slice(0, dir.lastIndexOf('/')) === target) return
      const res = await api.fs.move(dir, `${target}/${name}`)
      await afterFolderStage(res, `move of ${name} → ${target.split('/').pop()}`)
    } else if (tracks) {
      const ids = JSON.parse(tracks) as number[]
      const res = await api.tags.moveTo(ids, target)
      const errNote = res.errors.length ? ` — ${res.errors.length} skipped: ${res.errors[0].error}` : ''
      if (res.missing) toast(`Nothing written: ${missingText(res.errors)}`, 'error')
      else if (!res.planned && !res.errors.length) toast('Already in that folder', 'info')
      else if (res.staged) toast(`Staged moving ${res.planned} track${res.planned !== 1 ? 's' : ''} → ${target.split('/').pop()} — Review to write${errNote}`, res.planned ? 'info' : 'error')
      else toast(`Moved ${res.moved} track${res.moved !== 1 ? 's' : ''}${errNote}`, res.moved ? 'success' : 'error')
      await (res.staged ? refreshAfterStage() : refreshAfterWrite())
    }
  } catch (err) {
    toast(`Can't move there: ${errText(err)}`, 'error')
  }
})
renameFolderBtn.addEventListener('click', showRenameFolder)

// ─── Album flows: auto-number & find/replace ────────────────────────────────────

async function refreshAfterBulk() {
  state.qualityIssues = null
  if (state.sidebarMode === 'tags') await loadLibrary()
  await loadTracks()
  if (state.sidebarMode === 'quality') await renderQualityPanel()
  await fillEditorForm()
  await refreshUndoButton()
}

async function autoNumber() {
  const ids = [...state.selectedIds]
  if (!ids.length) return
  autonumberBtn.disabled = true
  try {
    const res = await api.tags.autonumber(ids)
    editToast(res, `numbers on ${res.numbered} track${res.numbered !== 1 ? 's' : ''}`)
    await (res.staged ? refreshAfterStage() : refreshAfterBulk())
  } catch (e) {
    toast(`Auto-number failed: ${e}`, 'error')
  } finally {
    autonumberBtn.disabled = false
  }
}

// ─── Infer tags from filename ───────────────────────────────────────────────────

async function inferFromFilename() {
  if (state.selectedIds.size !== 1) return
  const trackId = [...state.selectedIds][0]
  inferBtn.disabled = true
  inferBtn.textContent = 'Reading…'
  try {
    const result = await api.lookup.infer(trackId)
    if (!result) { toast('Could not infer anything from the file name', 'info'); return }
    applyLookupResult(result)
  } catch (e) {
    toast(`Inference failed: ${e}`, 'error')
  } finally {
    inferBtn.disabled = false
    inferBtn.textContent = 'From filename'
  }
}

// ─── Export current view as M3U ─────────────────────────────────────────────────

/** The view's tracks; a search looks only in them unless ⌂ (search the whole library) is on. */
function currentViewParams(): Record<string, string | number> {
  if (!state.query) return scopeParams()
  const q: Record<string, string | number> = state.queryMode ? { q: state.query, q_mode: state.queryMode } : { q: state.query }
  return state.searchRoot ? q : { ...scopeParams(), ...q }
}

/** What the sidebar picked: a folder, group, Quality check or tag path. */
function scopeParams(): Record<string, string | number> {
  if (state.sidebarMode === 'files') {
    return state.selectedDirectory !== null ? { directory: state.selectedDirectory } : {}
  }
  if (state.sidebarMode === 'groups') return { group: state.selectedGroup ?? '*' }
  if (state.sidebarMode === 'quality') {
    return state.selectedIssue && state.selectedIssue !== 'missing_files'
      ? { issue: state.selectedIssue }
      : {}
  }
  const params: Record<string, string | number> = {}
  if (state.tagPath.length) params.path = pathKey(state.tagPath)
  return params
}

/** The selection as an .m3u playlist, in the view's order. */
async function exportM3u() {
  const ids = [...state.selectedIds]
  if (!ids.length) return
  let body: string
  try { body = await api.library.exportM3u(ids, viewParams()) } catch (e) { toast(`Export: ${errText(e)}`, 'error'); return }
  const a = document.createElement('a')
  a.href = URL.createObjectURL(new Blob([body], { type: 'audio/x-mpegurl' }))
  a.download = 'tggr-export.m3u'
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(a.href), 1000)
}

// ─── ReplayGain scan ────────────────────────────────────────────────────────────

async function scanReplayGain() {
  const ids = [...state.selectedIds]
  if (!ids.length) return
  replaygainBtn.disabled = true
  toast(`Measuring ReplayGain for ${plural(ids.length, 'track')}…`, 'info')
  try {
    const res = await api.tags.replaygain(ids)
    const failed = res.errors.filter(e => !e.id)
    if (failed.length) toast(`ReplayGain failed for ${failed.map(e => `${e.name} (${e.error})`).join(', ')}`, 'error')
    if (res.measured) {
      const what = `ReplayGain for ${plural(res.measured, 'track')}${res.albums ? ` (album gain for ${plural(res.albums, 'album')})` : ''}`
      toast(res.staged ? `Staged ${what} — Review to write it` : `Wrote ${what}`, 'success')
      await (res.staged ? refreshAfterStage() : refreshAfterWrite())
    }
  } catch (e) {
    toast(`ReplayGain failed: ${errText(e)}`, 'error')
  } finally {
    replaygainBtn.disabled = false
  }
}

// ─── Undo / history ─────────────────────────────────────────────────────────────

// ↶ undoes the newest STAGED step first (nothing on disk changes); with
// nothing staged it undoes the newest written change.
let undoTarget: { kind: 'staged' } | { kind: 'written'; id: number } | null = null

async function refreshReviewButton() {
  try {
    const { count } = await api.staged.count()
    reviewBtn.hidden = count === 0
    reviewBtn.textContent = `Review ${count} change${count !== 1 ? 's' : ''}`
  } catch {
    reviewBtn.hidden = true
  }
}

/** Reload everything an edit, write or undo can change. */
/** After staging only: nothing on disk moved, so leave the tree alone. */
/** Views filter on the files, so staging changes no rows: show the staged
 *  values where the rows are, and recalculate the view once they're written. */
async function refreshAfterStage() {
  if (state.sidebarMode === 'quality' && !state.query && state.selectedIssue === 'missing_files') {
    await loadTracks()
  } else {
    try {
      const res = await api.library.tracks({ ...viewParams(), limit: state.pageSize, offset: state.offset })
      const fresh = new Map(res.tracks.map(t => [t.id, overlayStaged(t)]))
      state.tracks = state.tracks.map(t => fresh.get(t.id) ?? t)
    } catch (e) {
      toast(`Failed to load tracks: ${errText(e)}`, 'error')
    }
    renderTracks()
  }
  if (state.viewMode === 'albums') await refreshAlbumView()
  renderEditor()
  await refreshUndoButton()
}

/** Album view after staging: the staged marks come from the server. */
async function refreshAlbumView() {
  if (albumStyle === 'tiles') await loadLibrary()
  renderAlbumView()
}

/** After a bulk tag edit: staged, or written (Settings → Stage changes off). */
const refreshAfterEdit = () => stageChanges ? refreshAfterStage() : refreshAfterBulk()

async function refreshAfterWrite() {
  state.qualityIssues = null
  if (state.sidebarMode === 'tags') await loadLibrary()
  if (state.sidebarMode === 'files') await loadTree()
  else if (state.rootNode) treeStale = true
  await loadTracks()
  // The album list reloads with the tracks; the tiles come from the library.
  if (state.viewMode === 'albums' && albumStyle === 'tiles') {
    if (state.sidebarMode !== 'tags') await loadLibrary()
    renderAlbumGrid()
  }
  if (state.sidebarMode === 'quality') await renderQualityPanel()
  renderEditor()
  await refreshUndoButton()
}

/** After folders were deleted: drop a deleted one from the view, and from the Files tree. */
async function refreshAfterFolders() {
  if (state.selectedDirectory && !(await dirExists(state.selectedDirectory))) state.selectedDirectory = null
  await refreshAfterWrite()
}

async function refreshUndoButton() {
  refreshReviewButton()
  syncGeneration()
  try {
    const st = await api.staged.count()
    if (st.last_step) {
      undoTarget = { kind: 'staged' }
      undoBtn.hidden = false
      undoBtn.title = `Undo staged: ${st.last_step.summary}`
      return
    }
    const history = await api.library.history(10)
    const undoable = history.find(h => !h.undone)
    undoTarget = undoable ? { kind: 'written', id: undoable.id } : null
    undoBtn.hidden = !undoable
    undoBtn.title = undoable ? `Undo: ${undoable.summary}` : 'Nothing to undo'
  } catch {
    undoBtn.hidden = true
  }
}

async function undoLast() {
  const target = undoTarget
  if (!target) return
  undoBtn.disabled = true
  try {
    if (target.kind === 'staged') {
      const r = await api.staged.undo()
      toast(`Undid staged: ${r.summary}`, 'success')
      await refreshAfterWrite()
      return
    }
    undoToast(await undoChange(target.id, undoBtn.title.replace(/^Undo: /, '')))
    state.qualityIssues = null
    if (state.sidebarMode === 'tags') await loadLibrary()
    await loadTracks()
    if (state.sidebarMode === 'quality') await renderQualityPanel()
    renderEditor()
  } catch (e) {
    toast(`Undo failed: ${errText(e)}`, 'error')
  } finally {
    undoBtn.disabled = false
    await refreshUndoButton()
  }
}

// ─── Event handlers ───────────────────────────────────────────────────────────

function onSelectAll() {
  const sa = selectAll()
  if (!sa) return
  state.tracks.forEach(t => {
    if (sa.checked && !t.read_only) state.selectedIds.add(t.id); else state.selectedIds.delete(t.id)
  })
  renderTracks()
  renderEditor()
}

// ─── Event wiring ─────────────────────────────────────────────────────────────

selectViewBtn.addEventListener('click', async () => {
  selectViewBtn.disabled = true
  try {
    const { ids } = await api.library.trackIds(viewParams())
    state.selectedIds = new Set(ids)
    renderTracks()
    renderEditor()
  } catch (e) {
    toast(`Select all failed: ${e}`, 'error')
  } finally {
    selectViewBtn.disabled = false
  }
})

document.getElementById('sidebar-toggle')!.addEventListener('click', () => {
  appEl.classList.toggle('sidebar-collapsed')
})

// On phones/tablets the sidebar overlays the content, so start it collapsed
// and close it once the user picks something from it.
const MOBILE_BP = 820
if (window.innerWidth <= MOBILE_BP) appEl.classList.add('sidebar-collapsed')
document.querySelector('.sidebar')!.addEventListener('click', (e) => {
  if (window.innerWidth > MOBILE_BP) return
  if ((e.target as HTMLElement).closest('.nav-item, .tree-row, .quality-issue-item')) {
    appEl.classList.add('sidebar-collapsed')
  }
})

// ─── Resizable panes ──────────────────────────────────────────────────────────
// The left nav and the right tag editor can each be widened by dragging the
// divider beside them; widths persist per-browser and reset on double-click.
const PANE = {
  sidebar: { key: 'tggr_sidebar_w', varName: '--sidebar-w', def: 220, min: 160, max: 560, el: sidebarEl },
  editor:  { key: 'tggr_editor_w',  varName: '--editor-w',  def: 272, min: 240, max: 720, el: tagEditor },
} as const
type PaneName = keyof typeof PANE

const clampPane = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v))

function applyPaneWidth(name: PaneName, px: number) {
  document.documentElement.style.setProperty(PANE[name].varName, `${Math.round(px)}px`)
}

function restorePaneWidths() {
  for (const name of Object.keys(PANE) as PaneName[]) {
    const p = PANE[name]
    const saved = parseInt(localStorage.getItem(p.key) || '', 10)
    if (!Number.isNaN(saved)) applyPaneWidth(name, clampPane(saved, p.min, p.max))
  }
}

function beginPaneResize(e: PointerEvent) {
  if (window.innerWidth <= MOBILE_BP) return   // panes overlay on mobile; no resize
  const handle = e.currentTarget as HTMLElement
  const name = handle.dataset.resize as PaneName
  const p = PANE[name]
  e.preventDefault()
  const startX = e.clientX
  const startW = p.el.getBoundingClientRect().width
  handle.classList.add('dragging')
  document.body.classList.add('resizing-pane')
  handle.setPointerCapture(e.pointerId)

  const onMove = (ev: PointerEvent) => {
    // Sidebar sits left of its handle (drag right = wider); editor sits right
    // of its handle (drag left = wider).
    const delta = name === 'sidebar' ? ev.clientX - startX : startX - ev.clientX
    applyPaneWidth(name, clampPane(startW + delta, p.min, p.max))
  }
  const onUp = () => {
    handle.releasePointerCapture(e.pointerId)
    handle.removeEventListener('pointermove', onMove)
    handle.removeEventListener('pointerup', onUp)
    handle.classList.remove('dragging')
    document.body.classList.remove('resizing-pane')
    localStorage.setItem(p.key, String(Math.round(p.el.getBoundingClientRect().width)))
  }
  handle.addEventListener('pointermove', onMove)
  handle.addEventListener('pointerup', onUp)
}

for (const handle of document.querySelectorAll<HTMLElement>('.pane-resizer')) {
  handle.addEventListener('pointerdown', beginPaneResize)
  handle.addEventListener('dblclick', () => {
    const name = handle.dataset.resize as PaneName
    applyPaneWidth(name, PANE[name].def)
    localStorage.removeItem(PANE[name].key)
  })
}
restorePaneWidths()

// Sidebar tabs
document.querySelector('.sidebar-tabs')!.addEventListener('click', async (e) => {
  const btn = (e.target as HTMLElement).closest<HTMLButtonElement>('.stab')
  if (!btn?.dataset.mode) return
  const mode = btn.dataset.mode as 'tags' | 'files' | 'quality' | 'groups'
  if (mode === state.sidebarMode) return
  state.sidebarMode = mode
  updateScanBtns()
  if (mode === 'tags') {
    state.selectedDirectory = null
    if (!state.artists.length) await loadLibrary()
  } else if (mode === 'files') {
    state.tagPath = []
    if (!state.rootNode || treeStale) await loadTree()
  } else if (mode === 'groups') {
    state.tagPath = []; state.selectedDirectory = null; state.selectedGroup = null
    await renderGroupsPanel()
  } else {
    state.selectedIssue = null
    qualityToolbar.hidden = true
    renderSidebarTabs()
    await renderQualityPanel()
    state.selectedIds.clear()
    state.tracks = []; state.total = 0
    renderTracks()
    renderEditor()
    recordView()
    return
  }
  state.selectedIds.clear()
  state.offset = 0
  renderSidebarTabs()
  await loadTracks()
  renderEditor()
})

// Tags panel: tag headers open/close; values and albums filter the tracks.
async function selectInTags(path: TagStep[]) {
  state.tagPath = path
  state.selectedIds.clear()
  state.offset = 0
  renderTagsPanel()
  await loadTracks()
  renderEditor()
}

artistListEl.addEventListener('click', async (e) => {
  const target = e.target as HTMLElement
  const editor = target.closest<HTMLElement>('.path-editor')
  if (editor) {
    const top = editor.dataset.top!, chain = state.browsePaths[top] ?? []
    const remove = target.closest<HTMLElement>('[data-remove]')
    const add = target.closest<HTMLElement>('.path-chip-free')
    if (remove) await saveBrowsePath(top, chain.filter(f => f !== remove.dataset.remove))
    else if (add) await saveBrowsePath(top, [...chain, add.dataset.field!])
    return
  }
  const li = target.closest<HTMLElement>('.nav-item')
  if (!li) return

  if (li.dataset.all === '1') {
    await selectInTags([])
    return
  }

  // A value at any depth: the arrow opens it, the label selects it.
  if (li.dataset.path) {
    const path = parsePath(li.dataset.path)
    const key = li.dataset.path
    if (target.dataset.toggle === '1' && (state.browsePaths[path[0].field] ?? []).length >= path.length) {
      if (state.expandedNodes.has(key)) state.expandedNodes.delete(key)
      else { state.expandedNodes.add(key); await loadNodeValues(path) }
      renderTagsPanel()
      return
    }
    await selectInTags(path)
    return
  }

  const field = li.dataset.tag!
  if (target.closest('[data-edit-path]')) {
    editingPath = editingPath === field ? null : field
    renderTagsPanel()
    return
  }
  // Tag header: open/close, loading its values the first time
  if (state.expandedTags.has(field)) {
    state.expandedTags.delete(field)
  } else {
    state.expandedTags.add(field)
    if (!state.tagValues.has(field)) await loadTagValues(field)
  }
  renderTagsPanel()
})

// Browse-path editor: drag a tag into the path or along it; drag one out to remove it.
let dragField: string | null = null
const clearDropMarks = () => artistListEl.querySelectorAll('.drop-before, .drop-end, .drop-target')
  .forEach(el => el.classList.remove('drop-before', 'drop-end', 'drop-target'))

/** Where in the path a drop at (x, y) lands: before the chip it's left of, across wrapped rows. */
function dropIndex(zone: HTMLElement, x: number, y: number): { i: number; chips: HTMLElement[] } {
  const chips = [...zone.querySelectorAll<HTMLElement>('.path-chip')].filter(c => c.dataset.field !== dragField)
  const i = chips.findIndex(c => {
    const r = c.getBoundingClientRect()
    return y < r.top || (y <= r.bottom && x < r.left + r.width / 2)
  })
  return { i: i < 0 ? chips.length : i, chips }
}

artistListEl.addEventListener('dragstart', (e) => {
  const chip = (e.target as HTMLElement).closest<HTMLElement>('.path-editor .path-chip')
  if (!chip) return
  dragField = chip.dataset.field!
  e.dataTransfer!.effectAllowed = 'move'
  e.dataTransfer!.setData('text/plain', dragField)
  chip.classList.add('dragging')
})
artistListEl.addEventListener('dragend', (e) => {
  dragField = null
  clearDropMarks();
  (e.target as HTMLElement).classList?.remove('dragging')
})
artistListEl.addEventListener('dragover', (e) => {
  const zone = dragField && (e.target as HTMLElement).closest<HTMLElement>('.path-editor [data-zone]')
  if (!zone) return
  e.preventDefault()
  clearDropMarks()
  if (zone.dataset.zone === 'free') { zone.classList.add('drop-target'); return }
  const { i, chips } = dropIndex(zone, e.clientX, e.clientY)
  if (i < chips.length) chips[i].classList.add('drop-before')
  else zone.classList.add('drop-end')
})
artistListEl.addEventListener('drop', async (e) => {
  const zone = dragField && (e.target as HTMLElement).closest<HTMLElement>('.path-editor [data-zone]')
  if (!zone || !dragField) return
  e.preventDefault()
  const top = zone.closest<HTMLElement>('.path-editor')!.dataset.top!
  const chain = (state.browsePaths[top] ?? []).filter(f => f !== dragField)
  if (zone.dataset.zone === 'chain') chain.splice(dropIndex(zone, e.clientX, e.clientY).i, 0, dragField)
  dragField = null
  await saveBrowsePath(top, chain)
})

// Tags panel: expand/collapse all
document.getElementById('expand-all-btn')!.addEventListener('click', async () => {
  for (const t of BROWSE_TAGS) state.expandedTags.add(t.field)
  await Promise.all(BROWSE_TAGS.filter(t => !state.tagValues.has(t.field)).map(t => loadTagValues(t.field)))
  renderTagsPanel()
})

document.getElementById('collapse-all-btn')!.addEventListener('click', () => {
  state.expandedTags.clear()
  state.expandedNodes.clear()
  renderTagsPanel()
})

// Files panel: directory tree clicks
dirTreeEl.addEventListener('click', async (e) => {
  const target = e.target as HTMLElement
  const row = target.closest<HTMLElement>('.tree-row')
  if (!row) return
  const path = row.dataset.path ?? null

  if (target.dataset.toggle === '1') {
    const node = findDirNode(path)
    if (node) { await expandDirNode(node); return }
  }

  state.selectedDirectory = path === '' ? null : path
  state.selectedIds.clear()
  state.offset = 0
  renderFilesPanel()
  await loadTracks()
  renderEditor()
})

function findDirNode(path: string | null): DirNode | null {
  if (!state.rootNode || path === null) return null
  function search(node: DirNode): DirNode | null {
    if (node.path === path) return node
    if (node.children) for (const c of node.children) { const r = search(c); if (r) return r }
    return null
  }
  return search(state.rootNode)
}

// Tag-link navigation
async function navigateTo(artist: string, album?: string) {
  const path: TagStep[] = []
  if (artist) path.push({ field: 'artist', value: artist })
  if (album) path.push({ field: 'album', value: album })
  await revealPath(path)
}

/** A merged tile: the album under its album artist, whoever the track artists are. */
async function navigateToAlbumArtist(albumArtist: string, album: string) {
  await revealPath([{ field: 'album_artist', value: albumArtist }, { field: 'album', value: album }])
}

async function revealPath(path: TagStep[]) {
  state.sidebarMode = 'tags'
  state.tagPath     = path
  await openPath(path)
  state.selectedIds.clear()
  state.offset = 0
  renderSidebarTabs()
  renderTagsPanel()
  await loadTracks()
  renderEditor()
}

// Track table clicks
let rangeAnchor: number | null = null   // the last track clicked: shift-click ranges start here

initGridEdit({
  tbody: trackTbody,
  tracks: () => state.tracks,
  rerender: renderTracks,
  staging: () => stageChanges,
  afterStage: res => res?.staged ? refreshAfterStage() : refreshAfterWrite(),
  // Sheet mode edits in the table only: no selection, so no tag editor beside it.
  beforeStart: () => {
    state.selectedIds.clear(); albumPicks.clear()
    renderEditor()                       // asks first if the editor has unsaved changes
    if (state.selectedIds.size) return false
    renderTracks()
    return true
  },
})

trackTbody.addEventListener('click', async (e) => {
  const search = (e.target as HTMLElement).closest<HTMLElement>('[data-lyrics-search]')
  if (search) { openLyricsSearch(Number(search.dataset.lyricsSearch), undefined, refreshAfterEdit); return }
  const dup = (e.target as HTMLElement).closest<HTMLElement>('[data-dup]')
  if (dup) { e.stopPropagation(); void openDuplicates(afterDedupe, Number(dup.dataset.dup)); return }
  if (gridActive()) return   // sheet mode: clicks edit cells, they don't select
  const tr = (e.target as HTMLElement).closest<HTMLTableRowElement>('tr')
  if (!tr?.dataset.id) return   // the greyed rows of files tggr can't read aren't tracks
  const id = parseInt(tr.dataset.id, 10)
  const isCheckbox = (e.target as HTMLElement).matches('input[type=checkbox]')
  const cb = tr.querySelector<HTMLInputElement>('input[type=checkbox]')
  const readOnly = new Set(state.tracks.filter(t => t.read_only).map(t => t.id))

  if (readOnly.has(id) && !isCheckbox) {
    // View only, and only on its own.
    const only = state.selectedIds.size === 1 && state.selectedIds.has(id)
    state.selectedIds.clear()
    if (!only) state.selectedIds.add(id)
  } else if ((e.metaKey || e.ctrlKey) && !e.shiftKey) {
    // ⌘/Ctrl-click: add or remove this one track, keeping the rest.
    for (const i of readOnly) state.selectedIds.delete(i)
    state.selectedIds.has(id) ? state.selectedIds.delete(id) : state.selectedIds.add(id)
    rangeAnchor = id
  } else if (e.shiftKey && rangeAnchor !== null && state.selectedIds.size > 0) {
    // From the last clicked track to this one -- on another page too: then
    // the range comes from the whole view, in its order.
    let ids = [...trackTbody.querySelectorAll<HTMLTableRowElement>('tr')].map(r => parseInt(r.dataset.id!, 10))
    if (!ids.includes(rangeAnchor)) {
      try { ids = (await api.library.trackIds(viewParams())).ids } catch (err) { toast(`Select failed: ${errText(err)}`, 'error'); return }
    }
    const from = ids.indexOf(rangeAnchor), to = ids.indexOf(id)
    if (from >= 0 && to >= 0) {
      const [lo, hi] = from < to ? [from, to] : [to, from]
      ids.slice(lo, hi + 1).forEach(i => { if (!readOnly.has(i)) state.selectedIds.add(i) })
    }
    for (const i of readOnly) state.selectedIds.delete(i)
    rangeAnchor = id
  } else if (isCheckbox && cb) {
    for (const i of readOnly) state.selectedIds.delete(i)
    cb.checked ? state.selectedIds.add(id) : state.selectedIds.delete(id)
    rangeAnchor = id
  } else {
    rangeAnchor = id
    if (state.selectedIds.has(id) && state.selectedIds.size === 1) {
      state.selectedIds.clear()
    } else {
      state.selectedIds.clear()
      state.selectedIds.add(id)
    }
  }
  renderTracks()
  renderEditor()
})

// MusicBrainz lookup
lookupBtn.addEventListener('click', runLookup)
spectroBtn.addEventListener('click', toggleSpectro)
spectroPopout.addEventListener('click', openSpectroLightbox)
spectroImg.addEventListener('click', openSpectroLightbox)
document.getElementById('lookup-close')!.addEventListener('click', () => { lookupPanel.hidden = true })

// View toggle
viewListBtn.addEventListener('click', () => {
  if (state.viewMode === 'list') return
  state.viewMode = 'list'
  renderViewMode()
  recordView()
})

viewAlbumsBtn.addEventListener('click', () => {
  if (state.viewMode === 'albums' || !gridConfirmLeave()) return
  state.viewMode = 'albums'
  renderViewMode()
  recordView()
})

// Change cover: from disk, the Cover Art Archive or a URL (covers.ts)
document.getElementById('change-cover-btn')!.addEventListener('click', async () => {
  const ids = [...state.selectedIds]
  if (!ids.length) return
  const done = async () => {
    state.coverBust++
    state.qualityIssues = null
    await refreshAfterEdit()          // staged: the Review button and the editor's preview follow
    updateCoverPreview()
  }
  // More than one album folder: find a cover for each.
  let plan
  try { plan = await api.covers.plan(ids) } catch (e) { toast(`Covers: ${errText(e)}`, 'error'); return }
  if (plan.albums.length > 1) { openBulkCovers(plan.albums, done); return }
  const sel = state.tracks.filter(t => state.selectedIds.has(t.id))
  const mbIds = new Set(sel.map(t => t.staged?.tags?.mb_album_id ?? t.mb_album_id).filter(Boolean))
  // A search to start from: the tags, or the folder names when the tags are a ripper's placeholders.
  const real = (v?: string | null) => v && !/^unknown( (artist|album))?$/i.test(v.trim()) ? v : ''
  const parts = (sel[0]?.directory ?? '').split('/').filter(Boolean)
  const guess = { album: real(sel[0]?.album) || (parts[parts.length - 1] ?? '').replace(/_/g, ' '),
                  artist: real(sel[0]?.album_artist) || real(sel[0]?.artist) || (parts[parts.length - 2] ?? '').replace(/_/g, ' ') }
  openChangeCover(ids, mbIds.size === 1 ? [...mbIds][0] as string : null, guess, done)
})

// Column picker
colPickerBtn.addEventListener('click', (e) => {
  e.stopPropagation()
  state.colPickerOpen = !state.colPickerOpen
  colPickerEl.hidden  = !state.colPickerOpen
  if (state.colPickerOpen) renderColPicker()
})

colPickerEl.addEventListener('change', (e) => {
  const cb = e.target as HTMLInputElement
  if (cb.dataset.albumCol) {
    if (cb.checked) albumCols.add(cb.dataset.albumCol)
    else            albumCols.delete(cb.dataset.albumCol)
    saveAlbumCols(albumCols)
    redrawAlbums()
    return
  }
  if (!cb.dataset.col) return
  if (cb.checked) state.visibleCols.add(cb.dataset.col)
  else            state.visibleCols.delete(cb.dataset.col)
  saveColPrefs(state.visibleCols)
  renderColHeaders()
  renderTracks()
})

document.addEventListener('click', (e) => {
  if (state.colPickerOpen && !colPickerEl.contains(e.target as Node) && !colPickerBtn.contains(e.target as Node)) {
    state.colPickerOpen = false
    colPickerEl.hidden  = true
  }
})

// The selection's icon bar: Tags and Files open menus; picking an item closes them.
function closeIbMenus(except?: Element) {
  document.querySelectorAll<HTMLElement>('[data-ib-menu]').forEach(b => {
    const m = document.getElementById(b.dataset.ibMenu!)!
    if (m === except) return
    m.hidden = true; b.setAttribute('aria-expanded', 'false'); b.classList.remove('open')
  })
}
bulkActions.addEventListener('click', (e) => {
  const t = e.target as HTMLElement
  const b = t.closest<HTMLElement>('[data-ib-menu]')
  if (b) {
    const m = document.getElementById(b.dataset.ibMenu!)!
    closeIbMenus(m)
    m.hidden = !m.hidden
    b.setAttribute('aria-expanded', String(!m.hidden)); b.classList.toggle('open', !m.hidden)
  } else if (t.closest('.ib-mi')) closeIbMenus()
})
document.addEventListener('click', (e) => { if (!(e.target as HTMLElement).closest('#bulk-actions')) closeIbMenus() })
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeIbMenus() })

document.getElementById('clear-selection')!.addEventListener('click', () => {
  state.selectedIds.clear(); renderTracks(); renderEditor()
})

normalizeCaseBtn.addEventListener('click', normalizeCaseBulk)
removeTracksBtn.addEventListener('click', removeFromLibrary)
deleteFilesBtn.addEventListener('click', deleteFiles)
autonumberBtn.addEventListener('click', autoNumber)
findReplaceBtn.addEventListener('click', () => {
  if (state.selectedIds.size) openFindReplace([...state.selectedIds], res => res.staged ? refreshAfterStage() : refreshAfterBulk())
})
// Clean up: a small menu -- tag separators, or folders with no tracks left.
{
  const btn = document.getElementById('cleanup-btn')!, menu = document.getElementById('cleanup-menu')!
  const shut = () => { menu.hidden = true; btn.setAttribute('aria-expanded', 'false') }
  btn.addEventListener('click', (e) => { e.stopPropagation(); menu.hidden = !menu.hidden; btn.setAttribute('aria-expanded', String(!menu.hidden)) })
  document.addEventListener('click', (e) => { if (!(e.target as HTMLElement).closest('#cleanup-menu')) shut() })
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') shut() })
  document.getElementById('cleanup-tags-btn')!.addEventListener('click', () => { shut()
    openCleanup([...state.selectedIds], async () => { state.tagValues = new Map(); await refreshAfterEdit() }) })
  document.getElementById('cleanup-convert-btn')!.addEventListener('click', () => { shut()
    openConvertAudio(refreshAfterWrite).catch(e => toast(`Convert audio: ${errText(e)}`, 'error')) })
  document.getElementById('cleanup-boxnum-btn')!.addEventListener('click', () => { shut()
    openBoxNumbers([...state.selectedIds], staged => staged ? refreshAfterStage() : refreshAfterBulk())
      .catch(e => toast(`Box set numbers: ${errText(e)}`, 'error')) })
  document.getElementById('cleanup-mp3ids-btn')!.addEventListener('click', () => { shut()
    openMp3Ids().catch(e => toast(`MP3 recording IDs: ${errText(e)}`, 'error')) })
  document.getElementById('cleanup-folders-btn')!.addEventListener('click', () => { shut()
    openEmptyFolders(refreshAfterFolders).catch(e => toast(`Empty folders: ${errText(e)}`, 'error')) })
}
replaygainBtn.addEventListener('click', scanReplayGain)
inferBtn.addEventListener('click', inferFromFilename)
exportM3uBtn.addEventListener('click', exportM3u)
undoBtn.addEventListener('click', undoLast)
reviewBtn.addEventListener('click', () => openReview(refreshAfterWrite))
document.getElementById('history-btn')!.addEventListener('click', () => openHistory(refreshAfterWrite))
wireMessageLog(document.getElementById('msglog-btn')!)
initHoldTips()

// Filter selects
initFilterBar(() => { state.offset = 0; loadTracks(); recordView() })


// Keyboard shortcuts
document.addEventListener('keydown', (e) => {
  const target = e.target as HTMLElement
  if (target.matches('input, textarea, select') || target.isContentEditable) return
  if (gridActive() && (e.key === 'Escape' || e.key === 'ArrowUp' || e.key === 'ArrowDown')) return

  if (e.key === 'Escape') {
    if (!tagEditor.hidden) {
      state.selectedIds.clear()
      renderTracks()
      renderEditor()
    }
  } else if (e.key === 'ArrowUp') {
    if (state.selectedIds.size > 0) {
      e.preventDefault()
      navigateTrack(-1)
    }
  } else if (e.key === 'ArrowDown') {
    if (state.selectedIds.size > 0) {
      e.preventDefault()
      navigateTrack(1)
    }
  } else if ((e.ctrlKey || e.metaKey) && e.key === 's') {
    if (!tagEditor.hidden) {
      e.preventDefault()
      tagForm.requestSubmit()
    }
  } else if (e.key === '?') {
    e.preventDefault()
    showKeyboardHelp()
  }
})

const SHORTCUTS: [string, string][] = [
  ['↑ / ↓', 'Move between tracks'],
  ['Click', 'Select a track'],
  ['Shift-click', 'Select a range'],
  ['Ctrl/⌘ + S', 'Save tags'],
  ['✎', 'Edit tags in the table: click a cell or move with Enter, Tab and the arrows'],
  ['Ctrl/⌘ + Z / ⇧Z', 'Undo / redo an edit in the table'],
  ['Esc', 'Close the editor'],
  ['?', 'Show this help'],
]

function showKeyboardHelp() {
  if (document.querySelector('.modal-overlay')) return
  const overlay = document.createElement('div')
  overlay.className = 'modal-overlay'
  const rows = SHORTCUTS.map(([k, d]) => `<tr><td class="kbd-key"><kbd>${esc(k)}</kbd></td><td>${esc(d)}</td></tr>`).join('')
  overlay.innerHTML = `
    <div class="modal-card">
      <div class="modal-title">Keyboard shortcuts</div>
      <table class="kbd-table"><tbody>${rows}</tbody></table>
      <div class="modal-actions"><button class="btn btn-primary" id="kbd-close">Close</button></div>
    </div>
  `
  document.body.appendChild(overlay)
  const close = () => overlay.remove()
  overlay.addEventListener('click', e => { if (e.target === overlay) close() })
  overlay.querySelector('#kbd-close')!.addEventListener('click', close)
}

// Quality panel: issue item clicks
qualityListEl.addEventListener('click', async (e) => {
  const li = (e.target as HTMLElement).closest<HTMLElement>('.quality-issue-item')
  if (!li?.dataset.issue) return
  const issue = li.dataset.issue
  if ((e.target as HTMLElement).closest('[data-q-gear]')) { VIEW_SETTINGS.get(issue)?.(); return }
  const sw = (e.target as HTMLElement).closest<HTMLButtonElement>('[data-q-switch]')
  if (sw) { sw.disabled = true; await setQualityCheck(issue as IssueKey, sw.getAttribute('aria-pressed') !== 'true'); return }
  const run = (e.target as HTMLElement).closest<HTMLButtonElement>('[data-q-run]')
  if (run) {
    run.disabled = true; run.classList.add('q-running')
    try {
      const got = await api.library.checkIssue(issue as IssueKey)
      if (state.qualityIssues) state.qualityIssues[issue as IssueKey] = got
      await renderQualityPanel()
    } catch (err) { toast(`Check failed: ${errText(err)}`, 'error'); run.disabled = false; run.classList.remove('q-running') }
    return
  }
  state.selectedIssue = state.selectedIssue === issue ? null : issue
  showIssueToolbar()
  // The same album in several folders: the album list shows them side by side.
  if (state.selectedIssue === 'duplicate_albums') { state.viewMode = 'albums'; albumStyle = 'list'; renderViewMode() }
  state.selectedIds.clear()
  state.offset = 0
  await renderQualityPanel()
  await loadTracks()
  renderEditor()
})

/** The Quality toolbar's buttons for the selected issue. */
function showIssueToolbar() {
  qualityToolbar.hidden = !state.selectedIssue || state.selectedIssue === 'missing_files'
  const isDupes = state.selectedIssue === 'duplicate_tracks'
  const isDupAlbums = state.selectedIssue === 'duplicate_albums'
  const isLayout = state.selectedIssue === 'not_in_layout'
  const isLyrics = state.selectedIssue === 'missing_lyrics'
  dedupeBtn.hidden = !isDupes
  albumsBtn.hidden = !isDupes && !isDupAlbums
  refileBtn.hidden = !isLayout
  lyricsLookupBtn.hidden = !isLyrics
  fixAllBtn.hidden = isDupes || isDupAlbums || isLayout || isLyrics
}

document.getElementById('close-editor')!.addEventListener('click', () => {
  state.selectedIds.clear(); renderTracks(); renderEditor()
})

tagForm.addEventListener('submit', saveTags)
tagForm.addEventListener('input', (e) => {
  const el = e.target as HTMLElement
  delete el.dataset.mixed
  el.dataset.dirty = '1'
  updateEditorRenamePreview()
})
tagForm.addEventListener('change', (e) => { (e.target as HTMLElement).dataset.dirty = '1' })

document.getElementById('revert-btn')!.addEventListener('click', () => { fillEditorForm() })

const debouncedSearch = debounce(async () => {
  state.selectedIds.clear()
  state.offset = 0
  await loadTracks()
  renderEditor()
}, 300)

searchEl.addEventListener('input', () => {
  state.query = searchEl.value.trim()
  debouncedSearch()
})

function setSearchInvalid(msg: string) {
  searchEl.classList.toggle('search-invalid', !!msg)
  searchEl.title = msg
}

function renderSearchMode() {
  for (const b of searchModeBtns) b.setAttribute('aria-pressed', String(b.dataset.qmode === state.queryMode))
  searchRootBtn.setAttribute('aria-pressed', String(state.searchRoot))
  searchEl.placeholder = { '': state.searchRoot ? 'Search all tracks…' : 'Search this view…', glob: 'Glob: love*, *[Ll]ive*', regex: 'Regex: ^\\d+ |live$' }[state.queryMode]
  if (state.queryMode !== 'regex') setSearchInvalid('')
}

try {
  const m = localStorage.getItem('tggr.queryMode')
  if (m === 'glob' || m === 'regex') state.queryMode = m
  state.searchRoot = localStorage.getItem('tggr.searchRoot') === '1'
} catch { /* storage blocked */ }
renderSearchMode()

searchRootBtn.addEventListener('click', () => {
  state.searchRoot = !state.searchRoot
  try { localStorage.setItem('tggr.searchRoot', state.searchRoot ? '1' : '0') } catch { /* storage blocked */ }
  renderSearchMode()
  searchEl.focus()
  if (state.query) debouncedSearch()
})

// Glob, regex, or neither (click the pressed one again).
for (const b of searchModeBtns) b.addEventListener('click', () => {
  const m = b.dataset.qmode as 'glob' | 'regex'
  state.queryMode = state.queryMode === m ? '' : m
  try { localStorage.setItem('tggr.queryMode', state.queryMode) } catch { /* storage blocked */ }
  renderSearchMode()
  searchEl.focus()
  if (state.query) debouncedSearch()
})

scanBtn.addEventListener('click', () => startScan(scanTarget()))
document.addEventListener('click', async (e) => {
  const b = (e.target as HTMLElement).closest<HTMLButtonElement>('[data-scan-now]')
  if (!b) return
  b.disabled = true
  await startScan()
  if (settingsModal.classList.contains('open')) showSettingsTab('background')
  b.disabled = false
})
updateScanBtnStyle()

// ─── Settings modal ───────────────────────────────────────────────────────────

const settingsModal     = document.getElementById('settings-sidebar')!
// Keys and tokens: the server says only which are set (never the values).
// A field is sent when typed into (replace) or removed; otherwise left alone.
const lrclibAppIdInput = document.getElementById('setting-lrclib-app-id') as HTMLInputElement
const lyricsRetryDaysInput = document.getElementById('setting-lyrics-retry-days') as HTMLInputElement
const trashMaxDaysInput = document.getElementById('setting-trash-max-days') as HTMLInputElement
const albumFetchInput = document.getElementById('setting-album-fetch') as HTMLInputElement
const albumScoreInput = document.getElementById('setting-album-score') as HTMLInputElement
const historyMaxDaysInput = document.getElementById('setting-history-max-days') as HTMLInputElement
const secretInputs = [...document.querySelectorAll<HTMLInputElement>('[data-secret]')]
function showSecrets(s: AppSettings) {
  for (const i of secretInputs) {
    const set = !!s.secrets_set?.[i.dataset.secret!]
    i.value = ''
    delete i.dataset.removed
    i.placeholder = set ? 'Saved — type to replace' : i.dataset.placeholder!
    i.parentElement!.querySelector<HTMLElement>('[data-secret-remove]')!.hidden = !set
  }
  document.querySelectorAll('.secrets-note').forEach(el => { el.innerHTML = s.secrets_encrypted
    ? '🔒 Keys and tokens are stored encrypted (<code>TGGR_SECRET_KEY</code>) and never shown again.'
    : '⚠ Keys and tokens are stored as plain text: set <code>TGGR_SECRET_KEY</code> on the server to encrypt them.' })
}
function readSecrets(): Partial<AppSettings> {
  const out: Record<string, string> = {}
  for (const i of secretInputs) {
    if (i.value.trim() || i.dataset.removed) out[i.dataset.secret!] = i.value.trim()
  }
  return out as Partial<AppSettings>
}
const paneSettings = document.getElementById('pane-settings')!
shapeSettings(paneSettings)
wireSourceSettings(paneSettings)
document.getElementById('pane-settings')!.addEventListener('click', async (e) => {
  const t = (e.target as HTMLElement).closest<HTMLButtonElement>('[data-source-test]')
  if (t) {
    e.preventDefault()
    const src = t.dataset.sourceTest!
    const out = document.querySelector<HTMLElement>(`[data-test-result="${src}"]`)!
    const typed = t.closest('.settings-section')!.querySelector<HTMLInputElement>('[data-secret]')?.value.trim() ?? ''
    t.disabled = true
    out.hidden = false; out.className = 'source-test-result'; out.textContent = 'Testing…'
    try {
      const sect = t.closest('.settings-section')!
      const urlIn = sect.querySelector<HTMLInputElement>('[data-integ-url]')
      const userIn = sect.querySelector<HTMLInputElement>('[data-integ-user]')
      const extra = urlIn ? { url: urlIn.value.trim(), ...(userIn ? { user: userIn.value.trim() } : {}) } : undefined
      const r = await api.settings.testSource(src, typed, src === 'lrclib' ? lrclibAppIdInput.value.trim() : undefined, extra)
      out.className = `source-test-result ${r.ok ? 'status-ok' : 'status-warn'}`
      out.textContent = `${r.ok ? '✓' : '⚠'} ${r.message}`
      setPill(paneSettings, src, r.ok ? 'ok' : 'warn', r.ok ? (INTEG_CARDS.includes(src) ? 'Connected' : 'Working') : 'Failed')
    } catch (err) {
      out.className = 'source-test-result status-warn'; out.textContent = `⚠ ${errText(err)}`
      setPill(paneSettings, src, 'warn', 'Failed')
    } finally { t.disabled = false }
    return
  }
  const b = (e.target as HTMLElement).closest<HTMLElement>('[data-secret-remove]')
  if (!b) return
  e.preventDefault()
  const i = b.parentElement!.querySelector<HTMLInputElement>('[data-secret]')!
  i.value = ''; i.dataset.removed = '1'; i.placeholder = 'Removed when you save'; b.hidden = true
})
const scanExcludeInput  = document.getElementById('setting-scan-exclude') as HTMLTextAreaElement
const autoScanInput     = document.getElementById('setting-auto-scan') as HTMLInputElement
const renameOnSaveInput = document.getElementById('setting-rename-on-save') as HTMLInputElement
const stageChangesInput = document.getElementById('setting-stage-changes') as HTMLInputElement
const followChangesBtn  = document.getElementById('setting-follow-changes') as HTMLButtonElement
function showFollowChanges(on: boolean) {
  followChangesBtn.setAttribute('aria-pressed', String(on))
  followChangesBtn.title = on
    ? 'On: the open page reloads its lists when a workflow, a scan or another tab changes the library. Click to turn off'
    : 'Off: lists reload when you act or reload the page; the Review count still updates when you come back to the window. Click to turn on'
}
followChangesBtn.addEventListener('click', () => showFollowChanges(followChangesBtn.getAttribute('aria-pressed') !== 'true'))
// Aurral: unmonitor each track it downloaded once a scan finds it (core/integrations.py).
const aurralUnmonitorBtn = document.getElementById('setting-aurral-unmonitor') as HTMLButtonElement
function showAurralUnmonitor(on: boolean) {
  aurralUnmonitorBtn.setAttribute('aria-pressed', String(on))
  aurralUnmonitorBtn.title = on
    ? "On: after each scan, tggr unmonitors in Aurral every track Aurral downloaded that the scan found, so moving it, renaming it or changing its recording ID can't make Aurral download it again. Click to turn off"
    : 'Off: Aurral keeps monitoring its downloads, and downloads one again if it loses sight of the file. Click to turn on'
}
aurralUnmonitorBtn.addEventListener('click', () => showAurralUnmonitor(aurralUnmonitorBtn.getAttribute('aria-pressed') !== 'true'))
function showAurralUnmonitorLast(x: RescanResult | undefined) {
  const el = document.getElementById('aurral-unmonitor-status')!
  el.textContent = x ? `Last unmonitor ${new Date(x.at * 1000).toLocaleString()}: ${x.ok ? '✓' : '⚠'} ${x.message}` : ''
  el.classList.toggle('status-warn', !!x && !x.ok)
}
for (const [id, dryRun] of [['aurral-unmonitor-preview', true], ['aurral-unmonitor-now', false]] as const) {
  document.getElementById(id)!.addEventListener('click', async (e) => {
    const b = e.currentTarget as HTMLButtonElement
    const status = document.getElementById('aurral-unmonitor-status')!
    const list = document.getElementById('aurral-unmonitor-list')!
    b.disabled = true
    try {
      const r = await api.settings.aurralUnmonitor(dryRun)
      const n = r.unmonitored
      status.textContent = r.error ?? [
        `${n} monitored track${n === 1 ? '' : 's'} ${dryRun ? 'would be unmonitored' : 'unmonitored'}`,
        r.already ? `${r.already} already unmonitored` : '',
        r.missing ? `${r.missing} not in Aurral` : '',
        r.failed ? `${r.failed} failed` : ''].filter(Boolean).join(' · ')
      status.classList.toggle('status-warn', !!r.error || r.failed > 0)
      list.innerHTML = r.tracks.slice(0, 200).map(t => `<li>${esc(t.title)} <span class="muted">(Aurral track ${esc(t.id)})</span></li>`).join('')
        + (r.tracks.length > 200 ? `<li class="muted">…and ${r.tracks.length - 200} more</li>` : '')
      list.hidden = !r.tracks.length
    } catch (err) { toast(`Aurral unmonitor failed: ${errText(err)}`, 'error') }
    finally { b.disabled = false }
  })
}
document.getElementById('aurral-unmonitored-open')!.addEventListener('click', () => {
  openAurralUnmonitored().catch(e => toast(`Unmonitored list: ${errText(e)}`, 'error')) })
const coverTargetInput  = document.getElementById('setting-cover-target') as HTMLSelectElement
const namingPreviewEl    = document.getElementById('naming-preview')!
const integInputs = {
  lidarr_url:     document.getElementById('setting-lidarr-url') as HTMLInputElement,
  navidrome_url:  document.getElementById('setting-navidrome-url') as HTMLInputElement,
  navidrome_user: document.getElementById('setting-navidrome-user') as HTMLInputElement,
  ma_url:         document.getElementById('setting-ma-url') as HTMLInputElement,
  aurral_url:     document.getElementById('setting-aurral-url') as HTMLInputElement,
}
const maProvidersInput = document.getElementById('setting-ma-providers') as HTMLInputElement
const navidromeFoldersInput = document.getElementById('setting-navidrome-folders') as HTMLTextAreaElement
const maFoldersInput   = document.getElementById('setting-ma-folders') as HTMLTextAreaElement
// "tggr folder = value" lines <-> {folder: value}; split on the first " = ".
const mapToLines = (m: Record<string, string> | undefined) => Object.entries(m ?? {}).map(([k, v]) => `${k} = ${v}`).join('\n')
const linesToMap = (t: string) => Object.fromEntries(t.split('\n').map(l => {
  const i = l.indexOf('=')
  return i < 0 ? ['', ''] : [l.slice(0, i).trim(), l.slice(i + 1).trim()]
}).filter(([k, v]) => k && v))
const rescanModeInput  = document.getElementById('setting-rescan-mode') as HTMLSelectElement
const rescanWaitInput  = document.getElementById('setting-rescan-wait') as HTMLInputElement
// The wait box holds seconds (delay) or minutes (quiet); each mode keeps its own number.
const rescanWaits = { delay: 30, quiet: 5 }
function showRescanMode() {
  const m = rescanModeInput.value as 'off' | 'delay' | 'quiet'
  document.getElementById('rescan-wait-wrap')!.hidden = m === 'off'
  if (m !== 'off') {
    rescanWaitInput.value = String(rescanWaits[m])
    document.getElementById('rescan-wait-unit')!.textContent = m === 'delay' ? 'seconds' : 'minutes'
  }
}
rescanModeInput.addEventListener('change', showRescanMode)
rescanWaitInput.addEventListener('input', () => {
  const m = rescanModeInput.value
  const n = parseInt(rescanWaitInput.value, 10)
  if ((m === 'delay' || m === 'quiet') && n >= 1) rescanWaits[m] = Math.min(n, 1440)
})
function showRescanPending(p: AppSettings['rescan_pending']) {
  document.getElementById('rescan-pending')!.textContent =
    p ? `Rescan due ${new Date(p.due * 1000).toLocaleTimeString()}: ${p.folders} folder${p.folders === 1 ? '' : 's'} changed since ${new Date(p.since * 1000).toLocaleTimeString()}` : ''
}

function showRescans(r: Record<string, RescanResult> | undefined) {
  document.querySelectorAll<HTMLElement>('[data-rescan-status]').forEach(el => {
    const x = r?.[el.dataset.rescanStatus!]
    el.textContent = x ? `Last rescan ${new Date(x.at * 1000).toLocaleString()}: ${x.ok ? '✓' : '⚠'} ${x.message}` : ''
    el.classList.toggle('status-warn', !!x && !x.ok)
  })
}
document.getElementById('rescan-now')!.addEventListener('click', async (e) => {
  const b = e.currentTarget as HTMLButtonElement
  b.disabled = true
  try { showRescans(await api.settings.rescan()); showRescanPending(null) }
  catch (err) { toast(`Rescan failed: ${errText(err)}`, 'error') }
  finally { b.disabled = false }
})
// ─── Characters in names: smart colons, a replacement per character, all others ──

const NAMING_CHARS = ['/', '\\', ':', '?', '*', '<', '>', '|', '"']
const namingCharsEl = document.getElementById('naming-chars')!
const smartColonBtn = document.getElementById('naming-smart-colon') as HTMLButtonElement
const LIDARR_CHARS: Record<string, string> = { '\\': '+', '/': '+', '?': '!', '*': '-' }
const NAMING_PRESETS: Record<string, Naming> = {
  lidarr:     { smart_colon: true, chars: LIDARR_CHARS, other: '' },
  remove:     { smart_colon: false, chars: {}, other: '' },
  underscore: { smart_colon: false, chars: {}, other: '_' },
  lookalike:  { smart_colon: false, other: '', chars: { '/': '／', '\\': '＼', ':': '：', '?': '？', '*': '＊', '<': '＜', '>': '＞', '|': '｜', '"': '＂' } },
}
const COLON_SUBS: Record<string, string> = { delete: '', dash: '-', space_dash: ' -', space_dash_space: ' - ' }

/** Lidarr's two settings (Replace Illegal Characters, Colon Replacement) as choices. */
function namingFromLidarr(replace: boolean, colon: string): Naming {
  if (!replace) return NAMING_PRESETS.remove
  return { smart_colon: colon === 'smart', other: '',
    chars: colon === 'smart' ? { ...LIDARR_CHARS } : { ...LIDARR_CHARS, ':': COLON_SUBS[colon] ?? '' } }
}

function renderNaming(n: Naming) {
  smartColonBtn.setAttribute('aria-pressed', String(n.smart_colon))
  namingCharsEl.innerHTML = NAMING_CHARS.map(c => {
    const own = c in n.chars
    return `<span class="naming-char"><button type="button" class="tog" data-naming-char="${esc(c)}" aria-pressed="${own}">${esc(c)}</button><input type="text" maxlength="4" spellcheck="false" data-naming-sub="${esc(c)}" value="${esc(own ? n.chars[c] : n.other)}" ${own ? '' : 'disabled'} aria-label="Replace ${esc(c)} with" /></span>`
  }).join('') + `<span class="naming-char naming-char-all">all others <input type="text" maxlength="4" spellcheck="false" id="naming-other" value="${esc(n.other)}" aria-label="Replace all others with" /></span>`
  markNaming()
}

/** Titles, and the colon's cell dimmed while smart colons handle it. */
function markNaming() {
  const smart = smartColonBtn.getAttribute('aria-pressed') === 'true'
  smartColonBtn.title = smart ? 'On — click to replace colons like the other characters' : 'Off — click for smart colons'
  namingCharsEl.querySelectorAll<HTMLButtonElement>('[data-naming-char]').forEach(b => {
    const own = b.getAttribute('aria-pressed') === 'true'
    const colon = b.dataset.namingChar === ':' && smart
    b.closest('.naming-char')!.classList.toggle('naming-char-smart', colon)
    b.title = colon ? 'Smart colons replace it' : own ? 'Its own replacement — click to use all others' : 'Uses all others — click to give it its own'
  })
}

function namingChoice(): Naming {
  const chars: Record<string, string> = {}
  namingCharsEl.querySelectorAll<HTMLButtonElement>('[data-naming-char][aria-pressed="true"]').forEach(b => {
    chars[b.dataset.namingChar!] = namingCharsEl.querySelector<HTMLInputElement>(`[data-naming-sub="${CSS.escape(b.dataset.namingChar!)}"]`)!.value
  })
  return { smart_colon: smartColonBtn.getAttribute('aria-pressed') === 'true', chars,
    other: (document.getElementById('naming-other') as HTMLInputElement | null)?.value ?? '' }
}

const namingChanged = () => { markNaming(); updateNamingPreview(); updateRenamePreview() }
smartColonBtn.addEventListener('click', () => {
  smartColonBtn.setAttribute('aria-pressed', String(smartColonBtn.getAttribute('aria-pressed') !== 'true'))
  namingChanged()
})
namingCharsEl.addEventListener('click', (e) => {
  const b = (e.target as HTMLElement).closest<HTMLButtonElement>('[data-naming-char]')
  if (!b) return
  const own = b.getAttribute('aria-pressed') !== 'true'
  b.setAttribute('aria-pressed', String(own))
  const i = namingCharsEl.querySelector<HTMLInputElement>(`[data-naming-sub="${CSS.escape(b.dataset.namingChar!)}"]`)!
  i.disabled = !own
  if (own) i.select()
  else i.value = namingChoice().other
  namingChanged()
})
namingCharsEl.addEventListener('input', (e) => {
  if ((e.target as HTMLElement).id === 'naming-other') {
    const v = (e.target as HTMLInputElement).value
    namingCharsEl.querySelectorAll<HTMLInputElement>('[data-naming-sub]:disabled').forEach(i => { i.value = v })
  }
  namingChanged()
})
document.querySelector('.naming-presets')!.addEventListener('click', async (e) => {
  const p = (e.target as HTMLElement).closest<HTMLButtonElement>('[data-naming-preset]')
  if (p) { renderNaming(NAMING_PRESETS[p.dataset.namingPreset!]); namingChanged(); return }
  const b = (e.target as HTMLElement).closest<HTMLButtonElement>('#naming-from-lidarr')
  if (!b) return
  const formats = document.getElementById('lidarr-formats')!
  b.disabled = true
  try {
    const n = await api.settings.lidarrNaming()
    renderNaming(namingFromLidarr(n.replace_illegal, n.colon)); namingChanged()
    formats.hidden = false
    formats.textContent = `Copied — Save to keep. Lidarr's folders: ${n.artist_folder_format || '?'} · tracks: ${n.track_format || '?'}` +
      (n.multi_disc_track_format ? ` · multi-disc: ${n.multi_disc_track_format}` : '')
  } catch (err) {
    formats.hidden = false; formats.textContent = `⚠ ${errText(err)}`
  } finally { b.disabled = false }
})

// The sample track has nothing to clean, so show the rules on a value that does.
const NAMING_SAMPLE = { album_artist: 'AC/DC', album: 'Live: At Donington?', title: 'Who Made Who', track_number: '1' }
const updateNamingPreview = debounce(async () => {
  try {
    const res = await api.settings.renamePreview('{album_artist}/{album}/{track_number:02d} {title}',
      NAMING_SAMPLE, '.flac', undefined, namingChoice())
    namingPreviewEl.textContent = res.ok ? `AC/DC · Live: At Donington? → ${res.preview}` : ''
  } catch {
    namingPreviewEl.textContent = ''
  }
}, 150)
const coverSizeInput    = document.getElementById('setting-cover-size') as HTMLSelectElement
const coverFolderSizeInput = document.getElementById('setting-cover-folder-size') as HTMLSelectElement
const libraryRootsInput = document.getElementById('setting-library-roots') as HTMLTextAreaElement
const libraryRootsDefaultEl   = document.getElementById('library-roots-default')!
const libraryRootsEffectiveEl = document.getElementById('library-roots-effective')!
const layoutTokensEl = document.getElementById('layout-tokens')!
layoutTokensEl.innerHTML = tokenChips()
wireTokenChips(layoutTokensEl)
const renameTemplateInput = document.getElementById('setting-rename-template') as HTMLInputElement
const renamePreviewEl   = document.getElementById('rename-preview')!
const replaygainStatusEl = document.getElementById('replaygain-status')!
const musicDirsDefaultEl  = document.getElementById('music-dirs-default')!
const musicDirsListEl     = document.getElementById('music-dirs-list')!
const musicDirInput       = document.getElementById('music-dir-input') as HTMLInputElement

let localMusicDirs: string[] = []

function renderMusicDirsList() {
  musicDirsListEl.innerHTML = ''
  for (const dir of localMusicDirs) {
    const li = document.createElement('li')
    li.className = 'music-dir-row'
    li.innerHTML = `<span class="music-dir-path">${esc(dir)}</span><button class="btn btn-ghost btn-sm btn-icon music-dir-remove" data-dir="${esc(dir)}" title="Remove">✕</button>`
    musicDirsListEl.appendChild(li)
  }
}
const acoustidStatusEl  = document.getElementById('acoustid-status')!

function getScanTagCheckboxes(): NodeListOf<HTMLInputElement> {
  return document.querySelectorAll<HTMLInputElement>('#scan-tags-list input[data-tag]')
}

const librariesListEl = document.getElementById('libraries-list') as HTMLElement
const libraryLayoutsEl = document.getElementById('library-layouts-list') as HTMLElement
const layoutCheckEl = document.getElementById('layout-check-libs')!
const libraryLayoutAdd = document.getElementById('library-layout-add') as HTMLSelectElement
const groupsListEl = document.getElementById('groups-list') as HTMLElement
wireGroups(groupsListEl, document.getElementById('group-add')!)

// Layouts: the default, then a row only for each library that overrides it
// (a group's own layout is set on the group, Settings → Groups).
let layoutLibs: { path: string; name: string }[] = []
let layoutsLoaded = false

function libraryLayoutRow(path: string, name: string, template: string): string {
  return `<tr data-layout-path="${esc(path)}"><td title="${esc(path)}">${esc(name)}</td>
    <td><input type="text" spellcheck="false" data-layout-input value="${esc(template)}" /></td>
    <td><button type="button" class="btn btn-ghost btn-sm btn-icon" data-layout-remove title="Remove: the default layout applies">✕</button></td></tr>`
}

/** The "Add…" picker offers only libraries without a layout row yet. */
function fillLayoutAdds() {
  const has = new Set([...libraryLayoutsEl.querySelectorAll<HTMLElement>('[data-layout-path]')].map(r => r.dataset.layoutPath!))
  const libs = layoutLibs.filter(l => !has.has(l.path))
  libraryLayoutAdd.innerHTML = `<option value="">${libs.length ? 'Add a library layout…' : 'Every library has its own layout'}</option>`
    + libs.map(l => `<option value="${esc(l.path)}">${esc(l.name)}</option>`).join('')
}
libraryLayoutAdd.addEventListener('focus', fillLayoutAdds)
libraryLayoutAdd.addEventListener('mousedown', fillLayoutAdds)
libraryLayoutAdd.addEventListener('change', () => {
  const l = layoutLibs.find(x => x.path === libraryLayoutAdd.value)
  if (l) {
    libraryLayoutsEl.insertAdjacentHTML('beforeend', libraryLayoutRow(l.path, l.name, renameTemplateInput.value.trim()))
    libraryLayoutsEl.querySelector<HTMLInputElement>('tr:last-child [data-layout-input]')!.focus()
  }
  fillLayoutAdds()
})
libraryLayoutsEl.addEventListener('click', (e) => {
  const r = (e.target as HTMLElement).closest('[data-layout-remove]')?.closest('tr')
  if (r) { r.remove(); fillLayoutAdds() }
})
layoutCheckEl.addEventListener('click', (e) => {
  const b = (e.target as HTMLElement).closest<HTMLButtonElement>('[data-layout-check]')
  if (b) b.setAttribute('aria-pressed', String(b.getAttribute('aria-pressed') !== 'true'))
})

// Settings sections: one shown at a time; the last one is remembered.
const settingsSubnav = document.querySelector<HTMLElement>('.settings-subnav')!
function showSettingsSection(name: string) {
  if (name === 'sources') name = 'metadata'   // split into Integrations and Metadata
  if (!settingsSubnav.querySelector(`[data-sect="${name}"]`)) name = 'libraries'
  settingsSubnav.querySelectorAll<HTMLElement>('[data-sect]').forEach(b => b.classList.toggle('active', b.dataset.sect === name))
  document.querySelectorAll<HTMLElement>('.settings-sect').forEach(el => { el.hidden = el.dataset.sect !== name })
  try { localStorage.setItem('tggr.settingsSection', name) } catch { /* private window */ }
}
settingsSubnav.addEventListener('click', (e) => {
  const b = (e.target as HTMLElement).closest<HTMLElement>('[data-sect]')
  if (b) showSettingsSection(b.dataset.sect!)
})
try { showSettingsSection(localStorage.getItem('tggr.settingsSection') ?? 'libraries') } catch { showSettingsSection('libraries') }

/** Libraries (and, opening Settings, the layout tables and group cards: those hold unsaved edits otherwise). */
async function renderLibraries(all = true) {
  try {
    const [libs, groups] = await Promise.all([api.settings.libraries(), api.groups.list()])
    const std = renameTemplateInput.value.trim()
    librariesListEl.innerHTML = libs.length ? libs.map(l => `
      <tr class="${l.active ? '' : 'library-off'}">
        <td><input type="checkbox" data-path="${esc(l.path)}" ${l.active ? 'checked' : ''} aria-label="Scan ${esc(l.name)}" /></td>
        <td title="${esc(l.path)}">${l.writable ? '' : '🔒 '}${esc(l.name)}</td>
        <td class="num">${l.active ? l.tracks.toLocaleString() : 'off'}</td>
      </tr>`).join('')
      : '<tr><td colspan="3" class="settings-hint">No library roots — every music directory is scanned.</td></tr>'
    if (!all) return
    layoutLibs = libs.map(l => ({ path: l.path, name: l.name }))
    layoutCheckEl.innerHTML = libs.map(l => `<button type="button" class="tog" data-layout-check="${esc(l.path)}" aria-pressed="${!!l.layout}" title="${esc(l.path)}">${esc(l.name)}</button>`).join('')
      || '<span class="settings-hint">No libraries yet.</span>'
    libraryLayoutsEl.innerHTML = libs.filter(l => l.template && l.template !== std).map(l => libraryLayoutRow(l.path, l.name, l.template)).join('')
    renderGroups(groupsListEl, groups)
    groupsListEl.dataset.loaded = '1'
    layoutsLoaded = true
    fillLayoutAdds()
  } catch (e) {
    librariesListEl.innerHTML = `<tr><td colspan="3" class="settings-hint">Failed to load libraries: ${esc(String(e))}</td></tr>`
  }
}

librariesListEl.addEventListener('change', async (e) => {
  const cb = e.target as HTMLInputElement
  if (!cb.dataset.path) return
  cb.disabled = true
  try {
    const r = await api.settings.setLibrary(cb.dataset.path, cb.checked)
    if (r.active) {
      toast(r.job_id ? 'Library on — scanning it now' : 'Library on — it will be included in the next scan', 'success')
      if (r.job_id) pollScan(r.job_id)
    } else {
      toast(`Library off — ${(r.removed ?? 0).toLocaleString()} tracks removed from tggr (files untouched)`, 'success')
      state.tagValues = new Map()
      await refreshAfterBulk()
    }
  } catch (err) {
    toast(`Failed: ${err}`, 'error'); cb.checked = !cb.checked
  } finally {
    await renderLibraries(false)
  }
})

const INTEG_CARDS = ['lidarr', 'navidrome', 'music_assistant', 'aurral']

/** Each tool card's pill from the saved settings (a Test then says Connected or Failed). */
function showCardPills(s: AppSettings, status: { fpcalc_installed?: boolean; acoustid_configured: boolean }, rg: { available: boolean }) {
  const has = (k: string) => !!(s as unknown as Record<string, unknown>)[k]
  // Keys and tokens are never sent back (blank in the settings), only whether
  // they are set: ask secrets_set, not the value.
  const secret = (k: string) => s.secrets_set?.[k] === true || has(k)
  const set = (key: string, on: boolean) => setPill(paneSettings, key, on ? 'ok' : 'off', on ? 'Set up' : 'Not set up')
  set('lidarr', has('lidarr_url') && secret('lidarr_api_key'))
  set('navidrome', has('navidrome_url') && has('navidrome_user'))
  set('music_assistant', has('ma_url') && secret('ma_token'))
  set('aurral', has('aurral_url') && secret('aurral_key'))
  set('discogs', secret('discogs_token'))
  if (status.fpcalc_installed === false) setPill(paneSettings, 'acoustid', 'warn', 'Tool missing')
  else set('acoustid', status.acoustid_configured)
  setPill(paneSettings, 'lrclib', 'ok', secret('lrclib_api_key') ? 'Key set' : 'Works without a key')
  setPill(paneSettings, 'replaygain', rg.available ? 'ok' : 'warn', rg.available ? 'Ready' : 'Tool missing')
}

async function openSettings() {
  let libsDone: Promise<void> = Promise.resolve()
  try {
    const [s, status, rgStatus] = await Promise.all([
      api.settings.get(), api.lookup.status(), api.tags.replaygainStatus(),
    ])
    showSecrets(s)
    loadSourceSettings(paneSettings, s)
    lrclibAppIdInput.value    = s.lrclib_app_id ?? ''
    lyricsRetryDaysInput.value = String(s.lyrics_retry_days ?? 30)
    trashMaxDaysInput.value = String(s.trash_max_days ?? 30)
    albumFetchInput.value = String(s.album_search_fetch ?? 40)
    albumScoreInput.value = String(s.album_search_score ?? 12)
    historyMaxDaysInput.value = String(s.history_max_days ?? 90)
    scanExcludeInput.value    = (s.scan_exclude ?? []).join('\n')
    autoScanInput.value       = String(s.auto_scan_minutes ?? 0)
    renameOnSaveInput.checked = s.rename_on_save
    stageChangesInput.checked = s.stage_changes ?? true
    showFollowChanges(!!s.follow_changes)
    showAurralUnmonitor(!!s.aurral_unmonitor)
    showAurralUnmonitorLast(s.rescans?.aurral_unmonitor)
    coverTargetInput.value    = s.cover_target ?? 'folder'
    renderNaming(s.naming_chars ? { smart_colon: s.naming_colon === 'smart', chars: s.naming_chars, other: s.naming_other ?? '' }
      : namingFromLidarr(s.naming_replace_illegal ?? true, s.naming_colon ?? 'smart'))
    for (const [k, el] of Object.entries(integInputs)) el.value = (s as unknown as Record<string, string>)[k] ?? ''
    maProvidersInput.value    = (s.ma_providers ?? []).join(', ')
    navidromeFoldersInput.value = mapToLines(s.navidrome_folders)
    maFoldersInput.value      = mapToLines(s.ma_folders)
    showRescans(s.rescans)
    rescanWaits.delay = s.rescan_delay_seconds ?? 30
    rescanWaits.quiet = s.rescan_quiet_minutes ?? 5
    rescanModeInput.value = s.rescan_mode ?? 'quiet'
    showRescanMode()
    showRescanPending(s.rescan_pending)
    updateNamingPreview()
    coverSizeInput.value      = String(s.cover_embed_size ?? 500)
    coverFolderSizeInput.value = String(s.cover_folder_size ?? 1200)
    libraryRootsInput.value   = (s.library_roots ?? []).join('\n')
    libraryRootsDefaultEl.textContent = s.env_library_roots?.length
      ? `TGGR_LIBRARY_ROOTS (${s.env_library_roots.join(', ')})`
      : 'the music directories'
    libraryRootsEffectiveEl.textContent = s.effective_library_roots?.length
      ? `Now: ${s.effective_library_roots.join(' · ')}`
      : 'No root folder exists yet — organizing is refused.'

    renameTemplateInput.value = s.rename_template
    updateRenamePreview()
    getScanTagCheckboxes().forEach(cb => {
      cb.checked = s.scan_tags.includes(cb.dataset.tag!)
    })
    for (const b of searchFieldBtns()) b.setAttribute('aria-pressed', String((s.search_fields ?? []).includes(b.dataset.searchField!)))
    libsDone = renderLibraries()
    musicDirsDefaultEl.textContent = s.default_music_dir ?? ''
    localMusicDirs = [...(s.music_dirs ?? [])]
    renderMusicDirsList()
    renderAcoustidStatus(status)
    showCardPills(s, status, rgStatus)
    replaygainStatusEl.innerHTML = rgStatus.available
      ? `<span class="status-ok">✓ ReplayGain available via ${rgStatus.tool}</span>`
      : '<span class="status-warn">⚠ No ReplayGain tool found — install <code>rsgain</code> (or loudgain) on the server</span>'
  } catch (e) {
    toast(`Failed to load settings: ${e}`, 'error')
  }
  logoutBtn.hidden = !authRequired
  refreshTrashStatus()
  settingsModal.classList.add('open')
  showSettingsTab('settings')
  settingsCancelBtn.hidden = true
  settingsBaseline = null
  await libsDone
  settingsBaseline = JSON.stringify(collectSettings())
  snapshotSettings(paneSettings)
  markSettingsDirty()
}

const trashStatusEl = document.getElementById('trash-status')!
const emptyTrashBtn = document.getElementById('empty-trash-btn') as HTMLButtonElement
const reviewTrashBtn = document.getElementById('review-trash-btn') as HTMLButtonElement

// Backup: download everything; restore replaces it (then reloads with the backup's preferences).
document.getElementById('backup-download-btn')!.addEventListener('click', async (e) => {
  const btn = e.currentTarget as HTMLButtonElement
  btn.disabled = true; btn.textContent = 'Preparing…'
  try {
    const parts = pressedParts('backup-parts')
    if (!parts.length) { toast('Pick at least one part to back up', 'info'); return }
    const secrets = document.getElementById('backup-secrets')!.getAttribute('aria-pressed') === 'true'
    const { blob, name } = await api.backup.download(exportPrefs(), parts, secrets)
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob); a.download = name
    document.body.appendChild(a); a.click(); a.remove()
    setTimeout(() => URL.revokeObjectURL(a.href), 5000)
  } catch (err) {
    toast(`Backup failed: ${errText(err)}`, 'error')
  } finally {
    btn.disabled = false; btn.textContent = 'Download backup'
  }
})
// Parts: pressed = in. Environment's "Include secrets" shows only with it.
const pressedParts = (id: string) => [...document.querySelectorAll<HTMLElement>(`#${id} [data-part][aria-pressed="true"]`)].map(b => b.dataset.part!)
for (const id of ['backup-parts', 'restore-parts', 'backup-secrets-row']) {
  document.getElementById(id)!.addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest<HTMLElement>('.tog')
    if (!b) return
    b.setAttribute('aria-pressed', String(b.getAttribute('aria-pressed') !== 'true'))
    document.getElementById('backup-secrets-row')!.hidden = !pressedParts('backup-parts').includes('environment')
  })
}
const backupFile = document.getElementById('backup-file') as HTMLInputElement
document.getElementById('backup-restore-btn')!.addEventListener('click', () => { backupFile.value = ''; backupFile.click() })
backupFile.addEventListener('change', async () => {
  const f = backupFile.files?.[0]
  if (!f) return
  const parts = pressedParts('restore-parts')
  const names: Record<string, string> = { data: 'database and trash', settings: 'settings', prefs: 'interface preferences' }
  const replacing = parts.filter(p => p in names).map(p => names[p])
  if (replacing.length && !confirm(`Replace tggr's ${replacing.join(', ')} with ${f.name}'s? What changed since that backup is lost.`)) return
  const status = document.getElementById('backup-status')!
  const envEl = document.getElementById('restore-env')!
  envEl.hidden = true
  status.textContent = 'Restoring…'
  try {
    const r = await api.backup.restore(f, parts)
    if (r.prefs) importPrefs(r.prefs)
    if (r.environment) { envEl.textContent = r.environment; envEl.hidden = false }
    const done = r.restored.map(p => names[p] ?? p)
    status.textContent = done.length
      ? `Restored ${done.join(', ')} from ${r.created ?? 'the backup'}${r.restored.includes('data') ? ` (${r.tracks.toLocaleString()} tracks)` : ''}.`
        + (r.environment ? ' Set the environment below on the container yourself.' : ' Reloading…')
      : 'Nothing restored: the environment is below, to set on the container.'
    if (done.length && !r.environment) setTimeout(() => location.reload(), 1500)
  } catch (err) {
    status.textContent = ''
    toast(`Restore failed: ${errText(err)}`, 'error')
  }
})


async function refreshTrashStatus() {
  refreshDisk()
  try {
    const { count, bytes } = await api.library.trashInfo()
    trashStatusEl.textContent = count
      ? `${count} file${count !== 1 ? 's' : ''} in trash · ${fmtBytes(bytes)}`
      : 'Trash is empty'
    emptyTrashBtn.disabled = count === 0
    reviewTrashBtn.disabled = count === 0
  } catch {
    trashStatusEl.textContent = ''
  }
}

reviewTrashBtn.addEventListener('click', () => openTrashReview(refreshTrashStatus))

emptyTrashBtn.addEventListener('click', async () => {
  if (!confirm('Permanently delete all files in the trash? This cannot be undone.')) return
  emptyTrashBtn.disabled = true
  try {
    const { removed, bytes } = await api.library.emptyTrash()
    toast(`Emptied trash — removed ${removed} file${removed !== 1 ? 's' : ''} (${fmtBytes(bytes)})`, 'success')
    await refreshTrashStatus()
  } catch (e) {
    toast(`Failed to empty trash: ${e}`, 'error')
  }
})

const updateRenamePreview = debounce(async () => {
  const tpl = renameTemplateInput.value.trim()
  if (!tpl) { renamePreviewEl.textContent = ''; return }
  try {
    const res = await api.settings.renamePreview(tpl, undefined, undefined, undefined, namingChoice())
    if (res.ok) {
      renamePreviewEl.textContent = 'Preview: ' + res.preview
      renamePreviewEl.classList.remove('rename-preview-error')
    } else {
      renamePreviewEl.textContent = res.error ?? 'Invalid template'
      renamePreviewEl.classList.add('rename-preview-error')
    }
  } catch {
    renamePreviewEl.textContent = ''
  }
}, 250)

// Tools on the server: say what to install only when it's missing.
function renderAcoustidStatus(status: { fpcalc_installed?: boolean; acoustid_configured: boolean; fpcalc_available: boolean; method: string }) {
  acoustidStatusEl.innerHTML = status.fpcalc_installed === false
    ? '<span class="status-warn">⚠ fpcalc not found — install chromaprint (<code>libchromaprint-tools</code>) on the server</span>'
    : status.acoustid_configured
      ? '<span class="status-ok">✓ AcoustID active — fingerprint lookup enabled</span>'
      : ''
}

function closeSettings() {
  settingsModal.classList.remove('open')
  settingsBaseline = null
  if (bgTimer) { clearInterval(bgTimer); bgTimer = null }
  stopWorkflows()
  stopLogs()
}

const paneBackground = document.getElementById('pane-background')!
const paneAbout = document.getElementById('pane-about')!
const paneWorkflows = document.getElementById('pane-workflows')!
const paneLogs = document.getElementById('pane-logs')!
let bgTimer: ReturnType<typeof setInterval> | null = null

async function refreshBackground() {
  const active = await renderBackground(paneBackground)
  watchJobs()
  if (active && (!active.kind || active.kind === 'scan')) {
    state.scanJob = active
    renderScanStatus()
    if (!state.scanPollTimer) pollScan(active.id)   // a scan started elsewhere (auto, another tab)
  }
}

function showSettingsTab(tab: string) {
  settingsModal.querySelectorAll<HTMLElement>('.settings-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === tab))
  settingsModal.querySelectorAll<HTMLElement>('.settings-pane').forEach(p => { p.hidden = p.id !== `pane-${tab}` })
  document.getElementById('settings-footer')!.hidden = tab !== 'settings'
  if (bgTimer) { clearInterval(bgTimer); bgTimer = null }
  if (tab === 'background') { refreshBackground(); bgTimer = setInterval(refreshBackground, 1500) }
  if (tab === 'about') renderAbout(paneAbout)
  if (tab === 'workflows') renderWorkflows(paneWorkflows)
  else stopWorkflows()
  if (tab === 'logs') renderLogs(paneLogs)
  else stopLogs()
}

settingsModal.querySelector('.settings-tabs')!.addEventListener('click', (e) => {
  const t = (e.target as HTMLElement).closest<HTMLElement>('.settings-tab')
  if (t) showSettingsTab(t.dataset.tab!)
})
wireBackground(paneBackground, refreshBackground)
wireWorkflows(paneWorkflows)
wireLogs(paneLogs)
wirePathDiff(document.body)
scanStatusEl.addEventListener('click', async () => {
  if (!settingsModal.classList.contains('open')) await openSettings()
  showSettingsTab('background')
})
// A workflow report's link (core/workflows.py): open Settings → Workflows.
if (location.hash === '#workflows' || location.hash === '#logs') openSettings().then(() => showSettingsTab(location.hash.slice(1)))
// A scan already running when the page loads (auto-scan, another tab).
api.jobs.list().then(jobs => {
  const active = jobs.find(j => (!j.kind || j.kind === 'scan') && (j.status === 'running' || j.status === 'pending'))
  if (active) { state.scanJob = active; renderScanStatus(); pollScan(active.id) }
  if (jobs.some(j => j.kind && j.kind !== 'scan' && (j.status === 'running' || j.status === 'pending'))) watchJobs()
}).catch(() => { /* not signed in yet */ })

document.getElementById('settings-btn')!.addEventListener('click', () => {
  settingsModal.classList.contains('open') ? leaveSettings() : openSettings()
})
document.getElementById('settings-modal-close')!.addEventListener('click', () => leaveSettings())

const logoutBtn = document.getElementById('settings-logout') as HTMLButtonElement
logoutBtn.addEventListener('click', async () => {
  try {
    await api.auth.logout()
    showLogin()
    closeSettings()
  } catch (e) {
    toast(`Logout failed: ${e}`, 'error')
  }
})


renameTemplateInput.addEventListener('input', () => {
  updateRenamePreview()
})

document.getElementById('music-dir-add-btn')!.addEventListener('click', () => {
  const val = musicDirInput.value.trim()
  if (!val) return
  if (!localMusicDirs.includes(val)) {
    localMusicDirs.push(val)
    renderMusicDirsList()
  }
  musicDirInput.value = ''
})

musicDirInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') document.getElementById('music-dir-add-btn')!.click()
})

musicDirsListEl.addEventListener('click', (e) => {
  const btn = (e.target as HTMLElement).closest<HTMLButtonElement>('.music-dir-remove')
  if (!btn) return
  const dir = btn.dataset.dir!
  localMusicDirs = localMusicDirs.filter(d => d !== dir)
  renderMusicDirsList()
})

const searchFieldBtns = () => [...document.querySelectorAll<HTMLButtonElement>('[data-search-field]')]
document.getElementById('search-fields')!.addEventListener('click', e => {
  const b = (e.target as HTMLElement).closest<HTMLButtonElement>('[data-search-field]')
  if (!b) return
  const on = b.getAttribute('aria-pressed') !== 'true'
  // Never none: the server would fall back to the defaults anyway.
  if (!on && searchFieldBtns().filter(x => x.getAttribute('aria-pressed') === 'true').length === 1) return
  b.setAttribute('aria-pressed', String(on))
})

/** The settings form as an update: what Save sends, and what Cancel compares with. */
function collectSettings(): Partial<AppSettings> {
  const scanTags: string[] = []
  getScanTagCheckboxes().forEach(cb => { if (cb.checked) scanTags.push(cb.dataset.tag!) })
  const update: Partial<AppSettings> = {
    ...readSecrets(),
    ...collectSourceSettings(paneSettings),
    lrclib_app_id:     lrclibAppIdInput.value.trim(),
    lyrics_retry_days: Math.max(0, Math.round(Number(lyricsRetryDaysInput.value) || 0)),
    trash_max_days:    Math.min(3650, Math.max(0, Math.round(Number(trashMaxDaysInput.value) || 0))),
    album_search_fetch: Math.min(100, Math.max(5, Math.round(Number(albumFetchInput.value) || 40))),
    album_search_score: Math.min(50, Math.max(1, Math.round(Number(albumScoreInput.value) || 12))),
    history_max_days:  Math.min(3650, Math.max(0, Math.round(Number(historyMaxDaysInput.value) || 0))),
    rename_on_save:    renameOnSaveInput.checked,
    stage_changes:     stageChangesInput.checked,
    follow_changes:    followChangesBtn.getAttribute('aria-pressed') === 'true',
    aurral_unmonitor:  aurralUnmonitorBtn.getAttribute('aria-pressed') === 'true',
    cover_target:      coverTargetInput.value as AppSettings['cover_target'],
    ...(() => { const n = namingChoice(); return { naming_colon: n.smart_colon ? 'smart' : 'chars', naming_chars: n.chars, naming_other: n.other } as Partial<AppSettings> })(),
    ...Object.fromEntries(Object.entries(integInputs).map(([k, el]) => [k, el.value.trim()])),
    ma_providers:      maProvidersInput.value.split(/[\s,]+/).filter(Boolean),
    navidrome_folders: linesToMap(navidromeFoldersInput.value),
    ma_folders:        linesToMap(maFoldersInput.value),
    rescan_mode:       rescanModeInput.value as AppSettings['rescan_mode'],
    rescan_delay_seconds: rescanWaits.delay,
    rescan_quiet_minutes: rescanWaits.quiet,
    cover_embed_size:  parseInt(coverSizeInput.value, 10),
    cover_folder_size: parseInt(coverFolderSizeInput.value, 10),
    library_roots:     libraryRootsInput.value.split('\n').map(x => x.trim()).filter(Boolean),
    rename_template:   renameTemplateInput.value.trim(),
    scan_tags:         scanTags,
    search_fields:     searchFieldBtns().filter(b => b.getAttribute('aria-pressed') === 'true').map(b => b.dataset.searchField!),
    music_dirs:        localMusicDirs,
    scan_exclude:      scanExcludeInput.value.split('\n').map(x => x.trim()).filter(Boolean),
    auto_scan_minutes: Math.max(0, parseInt(autoScanInput.value, 10) || 0),
  }
  // Layouts: only when the library list loaded (else leave them as they are).
  // A layout equal to the standard one isn't an override -- it follows the standard.
  if (layoutsLoaded) {
    const std = renameTemplateInput.value.trim()
    const layoutRows = [...libraryLayoutsEl.querySelectorAll<HTMLElement>('[data-layout-path]')]
    update.layout_libraries = [...layoutCheckEl.querySelectorAll<HTMLElement>('[data-layout-check][aria-pressed="true"]')].map(b => b.dataset.layoutCheck!)
    update.library_templates = Object.fromEntries(layoutRows.map(r => {
      const v = r.querySelector<HTMLInputElement>('[data-layout-input]')!.value.trim()
      return [r.dataset.layoutPath!, v === std ? '' : v]
    }).filter(([, v]) => v))
  }
  const groups = readGroups(groupsListEl)
  if (groups) update.groups = groups
  return update
}

// Unsaved settings: Cancel shows only then, and leaving asks first.
const settingsCancelBtn = document.getElementById('settings-cancel') as HTMLButtonElement
let settingsBaseline: string | null = null
const settingsDirty = () => settingsBaseline !== null && JSON.stringify(collectSettings()) !== settingsBaseline
const settingsUnsavedEl = document.getElementById('settings-unsaved')!
const markSettingsDirty = () => requestAnimationFrame(() => {
  const dirty = settingsDirty()
  settingsCancelBtn.hidden = !dirty
  // Which sections: a dot in the rail, and named in the save bar.
  const sects = dirty ? changedSections(paneSettings) : []
  settingsSubnav.querySelectorAll<HTMLElement>('[data-sect]').forEach(b => b.classList.toggle('sect-dirty', sects.includes(b.dataset.sect!)))
  settingsUnsavedEl.textContent = dirty ? `Unsaved changes${sects.length ? ' · ' + sects.map(sectionName).join(', ') : ''}` : ''
})
for (const ev of ['input', 'change', 'click']) document.getElementById('pane-settings')!.addEventListener(ev, markSettingsDirty)

/** Close Settings, asking first if there are unsaved changes. False: stay. */
function leaveSettings(): boolean {
  if (!settingsModal.classList.contains('open')) return true
  if (settingsDirty() && !confirm('Discard your unsaved settings?')) return false
  closeSettings()
  return true
}
settingsCancelBtn.addEventListener('click', () => closeSettings())

document.getElementById('settings-save')!.addEventListener('click', async () => {
  const update = collectSettings()
  try {
    const saved = await api.settings.update(update)
    state.musicDirs = [saved.default_music_dir ?? '', ...(saved.music_dirs ?? [])].filter(Boolean)
    state.libraryRoots = saved.effective_library_roots ?? state.libraryRoots
    renameOnSave = saved.rename_on_save
    renameTemplate = saved.rename_template
    stageChanges = saved.stage_changes ?? true
    followOn = !!saved.follow_changes
    if (!followOn) libChangedBtn.hidden = true
    applyRetryDays(saved.lyrics_retry_days)
    setQualityOff(saved.quality_off)
    renderTracks()
    state.qualityIssues = null   // layouts / lyrics groups may have changed the Quality counts
    if (state.sidebarMode === 'quality') renderQualityPanel()
    // Refresh lookup status after saving
    const status = await api.lookup.status()
    lookupBtn.title = status.method === 'acoustid'
      ? 'Identify via AcoustID fingerprint'
      : 'Search MusicBrainz by title/artist/album'
    toast('Settings saved', 'success')
    closeSettings()
    if (state.query) debouncedSearch()   // the search may look in other tags now
  } catch (e) {
    toast(`Failed to save settings: ${errText(e)}`, 'error')
  }
})

// ─── Authentication gate ────────────────────────────────────────────────────────

let authRequired = false
let loginOverlay: HTMLElement | null = null

function showLogin() {
  if (loginOverlay) { loginOverlay.hidden = false; return }
  const overlay = document.createElement('div')
  overlay.className = 'login-overlay'
  overlay.innerHTML = `
    <form class="login-card" id="login-form">
      <div class="login-title">tggr</div>
      <p class="login-hint">This library is password-protected.</p>
      <input id="login-password" type="password" placeholder="Password" autocomplete="current-password" autofocus />
      <div id="login-error" class="login-error"></div>
      <button type="submit" class="btn btn-primary">Log in</button>
    </form>
  `
  document.body.appendChild(overlay)
  loginOverlay = overlay
  const form = overlay.querySelector<HTMLFormElement>('#login-form')!
  const pw = overlay.querySelector<HTMLInputElement>('#login-password')!
  const err = overlay.querySelector<HTMLElement>('#login-error')!
  form.addEventListener('submit', async (e) => {
    e.preventDefault()
    err.textContent = ''
    try {
      await api.auth.login(pw.value)
      overlay.hidden = true
      pw.value = ''
      await startApp()
    } catch {
      err.textContent = 'Incorrect password'
      pw.select()
    }
  })
  pw.focus()
}

// ─── Init ─────────────────────────────────────────────────────────────────────

// ─── Status bar ───────────────────────────────────────────────────────────────

const statusWhere = document.getElementById('status-where')!
const statusSel   = document.getElementById('status-sel')!
const statusCount = document.getElementById('status-count')!
function plural(n: number, w: string) { return `${n.toLocaleString()} ${w}${n === 1 ? '' : 's'}` }   // hoisted: the Quality panel uses it at startup

function updateStatusBar() {
  const where: string[] = []
  if (state.sidebarMode === 'files') {
    where.push('Files', state.selectedDirectory ? shortPath(state.selectedDirectory) : 'All tracks')
  } else if (state.sidebarMode === 'quality') {
    where.push('Quality', QUALITY_ISSUES.find(i => i.key === state.selectedIssue)?.label ?? 'pick an issue')
  } else if (state.sidebarMode === 'groups') {
    where.push('Groups', state.selectedGroup === '-' ? 'In no group' : state.selectedGroup
      ? groupListEl.querySelector(`[data-group="${CSS.escape(state.selectedGroup)}"] .nav-label`)?.textContent ?? state.selectedGroup
      : 'In any group')
  } else if (state.tagPath.length) {
    where.push(fieldLabel(state.tagPath[0].field), ...state.tagPath.map(s => s.value || '(none)'))
  } else {
    where.push('All tracks')
  }
  if (state.query && state.searchRoot) where.splice(0, where.length, 'All tracks')
  if (state.query) where.push(state.queryMode === 'regex' ? `/${state.query}/` : state.queryMode === 'glob' ? `glob “${state.query}”` : `“${state.query}”`)
  statusWhere.textContent = where.join(' › ')
  statusWhere.title = statusWhere.textContent
  statusCount.textContent = state.total ? plural(state.total, 'track') + (filtersActive() ? ' (filtered)' : '') : ''


  // Albums: the picked ones, else the folders of the selected tracks when they're all loaded.
  const n = state.selectedIds.size
  const sel = state.tracks.filter(t => state.selectedIds.has(t.id))
  const albums = albumPicks.size || (sel.length === n ? new Set(sel.map(t => t.path.slice(0, t.path.lastIndexOf('/')))).size : 0)
  statusSel.innerHTML = n
    ? `${plural(n, 'track')}${albums ? ` in ${plural(albums, 'album')}` : ''} selected<button type="button" class="btn btn-link" id="status-clear">Clear</button>`
    : ''
}


statusSel.addEventListener('click', (e) => {
  if (!(e.target as HTMLElement).closest('#status-clear')) return
  state.selectedIds.clear(); albumPicks.clear()
  renderTracks(); renderEditor()
})

// The logo: home (all tracks, nothing selected, no search). From Settings:
// back to the screen you were on.
document.getElementById('logo')!.addEventListener('click', async (e) => {
  e.preventDefault()
  if (settingsModal.classList.contains('open')) { leaveSettings(); return }
  showHome()
})

/** All tracks, nothing narrowing them. */
async function goHome() {
  await restoreView({ mode: 'tags', view: 'list', offset: 0, q: '', qm: '', path: [], dir: null, issue: null })
  recordView()
}

// ─── History ──────────────────────────────────────────────────────────────────
// Each view (tab, selection, search, page, tracks/albums) is a history entry
// in the URL hash: Back returns to the previous view, a reload keeps it.

interface View {
  mode: State['sidebarMode']; view: State['viewMode']; offset: number; q: string; qm: State['queryMode']
  qr?: boolean            // the search looks in the whole library (⌂)
  path: TagStep[]; dir: string | null; issue: string | null
  group?: string | null   // the Groups tab's group
  f?: string              // the filter bar (filterbar.ts filtersKey); none when missing
  sel?: boolean           // only the selection ("N selected" clicked)
  depth?: number          // views back to the first one tggr recorded in this tab
  home?: boolean          // the landing page (#home)
}

let restoring = false

/** The view, with only the selection its tab uses. */
function currentView(): View {
  const m = state.sidebarMode
  return {
    mode: m, view: state.viewMode, offset: state.offset, q: state.query, qm: state.query ? state.queryMode : '',
    ...(state.query && state.searchRoot ? { qr: true } : {}),
    path: m === 'tags' ? state.tagPath : [],
    dir: m === 'files' ? state.selectedDirectory : null, issue: m === 'quality' ? state.selectedIssue : null,
    ...(m === 'groups' && state.selectedGroup ? { group: state.selectedGroup } : {}),
    f: filtersKey(), ...(onHome ? { home: true } : {}), ...(selView ? { sel: true } : {}),
  }
}

// ─── Landing page (#home, home.ts) ───────────────────────────────────────────

const HOME_VIEW: View = { mode: 'tags', view: 'list', offset: 0, q: '', qm: '', path: [], dir: null, issue: null }
let onHome = false
const trackPaneEl = document.querySelector<HTMLElement>('main.track-pane')!
const homePaneEl = document.getElementById('home-pane')!

/** Show the landing page; record=true makes it a history step (the logo). */
function showHome(record = true) {
  onHome = true
  trackPaneEl.classList.add('on-home')
  homePaneEl.hidden = false
  state.selectedIds.clear(); albumPicks.clear()
  renderEditor()
  if (record) {
    const prev = history.state as View | null
    if (location.hash !== '#home') history.pushState({ ...currentView(), depth: (prev?.depth ?? 0) + 1 }, '', '#home')
  }
  renderHome(homePaneEl, homeActions)
}

/** Home again with fresh numbers, where it is (no Loading…, scroll kept). */
async function redrawHome() {
  if (!onHome) return
  const top = homePaneEl.scrollTop
  await renderHome(homePaneEl, homeActions, true)
  homePaneEl.scrollTop = top
}

const homeActions: HomeActions = {
  allTracks: () => { goHome() },
  albums: async () => { await restoreView({ ...HOME_VIEW, view: 'albums' }); recordView() },
  library: async (path) => { await restoreView({ ...HOME_VIEW, mode: 'files', dir: path }); recordView() },
  album: async (dir) => { await restoreView({ ...HOME_VIEW, mode: 'files', dir }); recordView() },
  quality: async (key) => { await restoreView({ ...HOME_VIEW, mode: 'quality', issue: key || null }); recordView() },
  review: () => reviewBtn.click(),
  history: () => openHistory(refreshAfterWrite),
  scanAll: () => scanBtn.click(),
  settings: async (section) => {
    await openSettings()
    if (section === 'background' || section === 'about' || section === 'workflows' || section === 'logs') showSettingsTab(section)
    else { showSettingsTab('settings'); if (section) showSettingsSection(section) }
  },
  about: async () => { await openSettings(); showSettingsTab('about') },
  changed: () => { void redrawHome() },
}

function leaveHome() {
  if (!onHome) return
  onHome = false
  trackPaneEl.classList.remove('on-home')
  homePaneEl.hidden = true
}

function viewHash(v: View): string {
  if (v.home) return '#home'
  const p = new URLSearchParams({ mode: v.mode })
  if (v.view !== 'list') p.set('view', v.view)
  if (v.offset) p.set('row', String(v.offset + 1))
  if (v.q) p.set('q', v.q)
  if (v.q && v.qm) p.set('qm', v.qm)
  if (v.q && v.qr) p.set('qr', '1')
  if (v.path.length) p.set('path', pathKey(v.path))
  if (v.dir) p.set('dir', v.dir)
  if (v.issue) p.set('issue', v.issue)
  if (v.group) p.set('group', v.group)
  if (v.f) p.set('f', v.f)
  if (v.sel) p.set('sel', '1')
  return '#' + p.toString()
}

/** The top row from the hash; old links carry a page number instead. */
function hashOffset(p: URLSearchParams): number {
  if (p.has('row')) return Math.max(0, (parseInt(p.get('row')!, 10) || 1) - 1)
  return Math.max(0, (parseInt(p.get('page') ?? '1', 10) || 1) - 1) * state.pageSize
}

/** The tree node from the hash; older links name an artist/album or a tag instead. */
function hashPath(p: URLSearchParams): TagStep[] {
  try { if (p.has('path')) return parsePath(p.get('path')!) } catch { return [] }
  const path: TagStep[] = []
  if (p.has('tag')) path.push({ field: p.get('tag')!, value: p.get('value') ?? '' })
  if (p.has('artist')) path.push({ field: 'artist', value: p.get('artist')! })
  if (p.has('album')) path.push({ field: 'album', value: p.get('album')! })
  return path
}

function parseHash(): View | null {
  if (location.hash === '#home') return { ...HOME_VIEW, home: true }
  const p = new URLSearchParams(location.hash.slice(1))
  const mode = p.get('mode')
  if (mode !== 'tags' && mode !== 'files' && mode !== 'quality' && mode !== 'groups') return null
  return {
    mode, view: p.get('view') === 'albums' ? 'albums' : 'list',
    offset: hashOffset(p), q: p.get('q') ?? '',
    qm: p.get('qm') === 'glob' || p.get('qm') === 'regex' ? p.get('qm') as State['queryMode'] : '',
    qr: p.get('qr') === '1',
    path: hashPath(p), dir: p.get('dir'), issue: p.get('issue'), group: p.get('group'), f: p.get('f') ?? '',
  }
}

/** A new entry for a new view; typing in the search box only updates the current one. */
function recordView() {
  if (restoring) return
  const v = currentView(), hash = viewHash(v)
  if (hash === location.hash) return
  const prev = history.state as View | null
  const typing = prev && prev.q && viewHash({ ...prev, q: v.q }) === hash
  if (prev && !typing) history.pushState({ ...v, depth: (prev.depth ?? 0) + 1 }, '', hash)
  else history.replaceState({ ...v, depth: prev?.depth ?? 0 }, '', hash)
}

// A narrowed view (an opened album, a filter, a Quality check, a search) that
// an action empties -- its tracks fixed, written, moved, removed or deleted --
// goes back to the view before it. Only when the same view had tracks a
// moment ago: going somewhere that happens to be empty stays put.
let lastLoad = { key: '', total: 0 }
const viewKey = () => viewHash({ ...currentView(), offset: 0 })
const HOME_KEY = () => viewHash({ mode: 'tags', view: state.viewMode, offset: 0, q: '', qm: '', path: [], dir: null, issue: null })

function emptiedInPlace(total: number): boolean {
  const key = viewKey()
  const emptied = total === 0 && lastLoad.key === key && lastLoad.total > 0 && !restoring && key !== HOME_KEY()
  lastLoad = { key, total }
  return emptied
}

function leaveEmptiedView() {
  lastLoad = { key: '', total: 0 }
  toast('Nothing left in this view: back to the one before', 'info')
  const depth = (history.state as View | null)?.depth ?? 0
  if (depth > 0) history.back()
  else goHome()
}

/** Open the Files tree down to `dir`. */
async function revealDir(dir: string) {
  let node = state.rootNode
  while (node?.children) {
    const next: DirNode | undefined = node.children.find(c => dir === c.path || dir.startsWith(c.path + '/'))
    if (!next || next.path === dir) break
    if (!next.expanded) await expandDirNode(next)
    node = next
  }
}

async function restoreView(v: View) {
  if (v.home) { showHome(false); return }
  restoring = true
  try {
    state.sidebarMode = v.mode; state.viewMode = v.view; state.offset = v.offset
    state.query = v.q; searchEl.value = v.q
    if (v.q) { state.queryMode = v.qm; state.searchRoot = !!v.qr; renderSearchMode() }
    state.tagPath = v.path
    state.selectedDirectory = v.dir; state.selectedIssue = v.issue; state.selectedGroup = v.group ?? null
    setFiltersFromKey(v.f ?? '')
    // Back out of "Selected only" keeps the selection; any other view starts afresh.
    const keepSel = selView && !v.sel
    selView = !!v.sel && (selSnapshot.size > 0 || state.selectedIds.size > 0)
    if (selView && !selSnapshot.size) selSnapshot = new Set(state.selectedIds)
    if (!selView) { selToken = ''; selTokenKey = ''; selSnapshot = new Set() }
    renderSelChip()
    if (!keepSel && !selView) { state.selectedIds.clear(); albumPicks.clear() }
    if (v.mode === 'tags') {
      await openPath(v.path)
      await Promise.all([...state.expandedTags].filter(f => !state.tagValues.has(f)).map(loadTagValues))
      renderTagsPanel()
    } else if (v.mode === 'files') {
      if (!state.rootNode || treeStale) await loadTree()
      if (v.dir) await revealDir(v.dir)
      renderFilesPanel()
    } else if (v.mode === 'groups') {
      await renderGroupsPanel()
    } else {
      showIssueToolbar()
      await renderQualityPanel()
    }
    updateScanBtns()
    renderSidebarTabs()
    renderViewMode()
    await loadTracks()
    renderEditor()
  } finally {
    restoring = false
  }
}

window.addEventListener('popstate', () => {
  const v = (history.state as View | null) ?? parseHash()
  if (v) restoreView(v)
})

// ─── Following background changes ────────────────────────────────────────────
// A workflow run, a scan, another tab: the page polls the library's generation
// (every 30 s, every 5 s while a workflow runs, and at once when the window
// comes back) and reloads what it shows, keeping selection, scroll and open
// editors. Mid-edit, only the counts change and a "Library changed" button
// offers the reload. A workflow run that finishes says so (toast + Messages).

const libChangedBtn = document.getElementById('lib-changed-btn') as HTMLButtonElement
const PULSE_IDLE = 30_000, PULSE_RUNNING = 5_000
let genSeen: number | null = null
let sidebarGen: number | null = null            // the generation the sidebar (artists, albums, tree) was loaded at
let runSeen: string | null | undefined           // the newest finished run when the page started following
let libStale = false
let pulsing = false
let pulseTimer: ReturnType<typeof setTimeout> | null = null
let pulseRunning = false

/** Mid-edit or in a dialog: reloading the lists now would get in the way. */
function userBusy(): boolean {
  return editorDirty() || gridActive() || !!document.querySelector('.fix-confirm-overlay, .modal-overlay, .spectro-lightbox-overlay')
}

/** Our own change just landed (and the page reloaded what it changed): that generation is seen. */
function syncGeneration() {
  if (genSeen === null) return
  api.generation().then(g => { if (!libStale) genSeen = g.gen; sidebarGen = g.gen }).catch(() => {})
}

/** Settings → Background changes: reload the lists by themselves (off by default). */
let followOn = false

function schedulePulse(ms = pulseRunning ? PULSE_RUNNING : PULSE_IDLE) {
  if (pulseTimer) clearTimeout(pulseTimer)
  pulseTimer = setTimeout(() => { void pulse() }, ms)
}

/** focused: the window just came back (the Review count is refreshed then, whatever the setting). */
async function pulse(force = false, focused = false) {
  if (pulsing || loginOverlay || (document.hidden && !force)) { schedulePulse(); return }
  pulsing = true
  try {
    if (focused) void refreshReviewButton()
    const g = await api.generation()
    pulseRunning = !!g.running
    if (genSeen === null) { genSeen = sidebarGen = g.gen; runSeen = g.last_run?.id ?? null; return }
    // Back at the window: the sidebar's artists, albums and folders, if anything changed (whatever the setting).
    if (focused && !followOn && g.gen !== sidebarGen) { sidebarGen = g.gen; await refreshSidebar() }
    if (g.last_run && g.last_run.id !== runSeen) {
      runSeen = g.last_run.id
      const r = g.last_run
      toast(runSummary(r), r.status === 'error' || r.status === 'interrupted' ? 'error' : 'success', 15_000,
            { label: 'Report', href: `#run=${r.id}` })
      if (!followOn) void refreshReviewButton()
    }
    if (g.gen !== genSeen) { genSeen = g.gen; libStale = true }
    if (!followOn) { libStale = false; return }
    if (libStale || force) {
      if (onHome) { libStale = false; await redrawHome(); await refreshUndoButton(); refreshRunReport() }
      else if (userBusy()) { libChangedBtn.hidden = false; refreshRunReport() }
      else await followChanges()
      await refreshWorkflowsPane()
    }
  } catch { /* offline or signed out: the next pulse tries again */ }
  finally { pulsing = false; schedulePulse() }
}

/** The sidebar (artists and albums, the Files tree, Quality counts) again, scroll kept. */
async function refreshSidebar() {
  const scrolled = [sidebarEl, artistListEl, dirTreeEl, qualityListEl, groupListEl].map(el => [el, el.scrollTop] as const)
  state.qualityIssues = null
  await loadLibrary()                 // artists/albums: the Tags panel and the album tiles
  if (state.sidebarMode === 'files') await loadTree()
  else if (state.rootNode) treeStale = true
  if (state.sidebarMode === 'quality') await renderQualityPanel()
  if (state.viewMode === 'albums' && albumStyle === 'tiles' && !onHome) renderAlbumGrid()
  for (const [el, top] of scrolled) el.scrollTop = top
}

/** Reload what the page shows, in place: lists, counts, the editor (not when edited). */
async function followChanges() {
  libStale = false
  libChangedBtn.hidden = true
  if (genSeen !== null) sidebarGen = genSeen
  if (onHome) { await redrawHome(); await refreshUndoButton(); return }
  const scrolled = [tableWrapEl, albumListEl, albumGridEl, sidebarEl, artistListEl, dirTreeEl, qualityListEl, groupListEl]
    .map(el => [el, el.scrollTop, el.scrollLeft] as const)
  state.qualityIssues = null
  if (state.sidebarMode === 'tags' || (state.viewMode === 'albums' && albumStyle === 'tiles')) await loadLibrary()
  if (state.sidebarMode === 'files') await loadTree()
  else if (state.rootNode) treeStale = true
  if (state.sidebarMode === 'quality') await renderQualityPanel()
  await reloadTracksInPlace()
  if (state.viewMode === 'albums') {
    if (albumStyle === 'list') await renderAlbumList(true)
    else renderAlbumGrid()
  }
  renderEditor()
  for (const [el, top, left] of scrolled) { el.scrollTop = top; el.scrollLeft = left }
  await refreshUndoButton()
  refreshRunReport()
}

/** The current page of tracks again, drawn over the old rows (no Loading…, scroll kept). */
async function reloadTracksInPlace() {
  if (state.sidebarMode === 'quality' && !state.query && (!state.selectedIssue || state.selectedIssue === 'missing_files')) {
    if (state.selectedIssue) await loadTracks()
    return
  }
  try {
    const res = await api.library.tracks({ ...viewParams(), limit: state.pageSize, offset: state.offset })
    if (!res.tracks.length && state.offset > 0 && res.total > 0) { await loadTracks(); return }   // the view shrank
    if (state.sidebarMode === 'files' && state.selectedDirectory && !state.query && !filtersActive()) {
      try { state.unreadable = await api.library.unreadable(state.selectedDirectory) } catch { /* keep what was shown */ }
    }
    state.tracks = res.tracks.map(overlayStaged)
    state.total = res.total
    void refreshReviewButton()
    renderTracks()
    renderPagination()
  } catch { /* the next pulse tries again */ }
}

libChangedBtn.addEventListener('click', () => { void followChanges() })
let focusTimer: ReturnType<typeof setTimeout> | null = null
const onBack = () => {          // focus and visibilitychange come together: once
  if (focusTimer) clearTimeout(focusTimer)
  focusTimer = setTimeout(() => { focusTimer = null; void pulse(false, true) }, 100)
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) onBack() })
window.addEventListener('focus', onBack)

/** A report link (a toast, Messages, the email's #run=<id>). */
setLinkHandler((href) => {
  const m = /^#run=([\w-]+)$/.exec(href)
  if (m) void openRunReport(m[1])
})

setWorkflowHooks({
  review: (ids, label) => {
    void openReview(async () => {
      if (onHome) { await redrawHome(); await refreshUndoButton() } else await refreshAfterWrite()
      refreshRunReport()
    }, { ids, label })
  },
  open: async (dir) => {
    if (!leaveSettings()) return
    await restoreView({ ...HOME_VIEW, mode: 'files', dir }); recordView()
  },
  history: () => { void openHistory(refreshAfterWrite) },
  started: () => { pulseRunning = true; schedulePulse(PULSE_RUNNING); if (onHome) void redrawHome() },
})

async function init() {
  renderColHeaders()
  renderViewMode()
  setUnauthorizedHandler(showLogin)
  try {
    const st = await api.auth.status()
    authRequired = st.required
    if (st.required && !st.authed) { showLogin(); return }
  } catch { /* status unreachable — fall through and let calls surface errors */ }
  await startApp()
}

async function startApp() {
  api.lookup.status().then(s => {
    lookupBtn.title = s.method === 'acoustid'
      ? 'Identify via AcoustID fingerprint'
      : 'Search MusicBrainz by title/artist/album'
    if (s.acoustid_configured && !s.fpcalc_available) {
      lookupBtn.title += ' (AcoustID key set but fpcalc not found — install libchromaprint-tools)'
    }
  }).catch(() => {})
  refreshFormats()
  refreshGroups()
  handleMbReturn()
  const settingsLoaded = api.settings.get()
  settingsLoaded.then(s => {
    state.libraryRoots = s.effective_library_roots ?? []
    state.musicDirs = [s.default_music_dir ?? '', ...s.music_dirs].filter(Boolean)
    renameOnSave = s.rename_on_save
    renameTemplate = s.rename_template
    stageChanges = s.stage_changes ?? true
    followOn = !!s.follow_changes
    applyRetryDays(s.lyrics_retry_days)
    setQualityOff(s.quality_off)
    if (state.tracks.length) renderTracks()   // the dots skip checks turned off
  }).catch(() => {})
  api.tags.replaygainStatus().then(s => {
    replaygainAvailable = s.available
    updateBulkBar()
  }).catch(() => {})
  api.spectrogram.status().then(s => { spectrogramAvailable = s.available }).catch(() => {})
  // An undo still running from before a reload: hold the page until it's done.
  if (await waitForRunningUndo()) await refreshUndoButton()
  await refreshUndoButton()
  await settingsLoaded.then(s => { if (s.browse_paths) state.browsePaths = s.browse_paths }).catch(() => {})
  await loadLibrary()
  // A run's report (the link in its email): Home, with the report open on it.
  const report = /^#run=([\w-]+)$/.exec(location.hash)?.[1]
  const v = report ? null : parseHash()
  if (v) await restoreView(v)
  else showHome(false)                 // a visit without an address starts on the landing page
  history.replaceState(currentView(), '', viewHash(currentView()))
  if (report) void openRunReport(report)
  void pulse(true)                     // start following background changes
}

init()
