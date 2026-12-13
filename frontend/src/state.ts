import { Track, Artist, Album, ScanJob, LookupResult, IssueCount, TagValue } from './api'

export const PAGE_SIZES = [50, 100, 250, 500, 1000]
const PAGE_SIZE_KEY = 'tggr.pageSize'

function loadPageSize(): number {
  try {
    const n = Number(localStorage.getItem(PAGE_SIZE_KEY))
    if (PAGE_SIZES.includes(n)) return n
  } catch { /* ignore */ }
  return 100
}

export function savePageSize(n: number) {
  try { localStorage.setItem(PAGE_SIZE_KEY, String(n)) } catch { /* ignore */ }
}
export const DEFAULT_COLS = ['quality', 'title', 'artist', 'album', 'year', 'track_number', 'format', 'duration']
const COLS_KEY = 'tggr_visible_cols'

export function loadColPrefs(): Set<string> {
  try {
    const saved = localStorage.getItem(COLS_KEY)
    if (saved) return new Set(JSON.parse(saved))
  } catch { /* ignore */ }
  return new Set(DEFAULT_COLS)
}

const ORDER_KEY = 'tggr_col_order'

export function loadColOrder(): string[] {
  try { return JSON.parse(localStorage.getItem(ORDER_KEY) || '[]') } catch { return [] }
}

export function saveColOrder(keys: string[]): void {
  try { localStorage.setItem(ORDER_KEY, JSON.stringify(keys)) } catch { /* storage blocked */ }
}

const WIDTHS_KEY = 'tggr_col_widths'

/** Column widths (px) the user dragged; empty = the stylesheet's defaults. */
export function loadColWidths(): Record<string, number> {
  try { return JSON.parse(localStorage.getItem(WIDTHS_KEY) || '{}') } catch { return {} }
}

export function saveColWidths(w: Record<string, number>): void {
  try {
    if (Object.keys(w).length) localStorage.setItem(WIDTHS_KEY, JSON.stringify(w))
    else localStorage.removeItem(WIDTHS_KEY)
  } catch { /* storage blocked */ }
}

export function saveColPrefs(cols: Set<string>): void {
  localStorage.setItem(COLS_KEY, JSON.stringify([...cols]))
}

// The album list has its own columns, so its own choices and widths: the
// track view's keys (title, track #...) mean nothing there.
export const ALBUM_COLS = [
  { key: 'album',  label: 'Album' },
  { key: 'artist', label: 'Artist' },
  { key: 'tracks', label: 'Tracks' },
  { key: 'discs',  label: 'Discs' },
  { key: 'year',   label: 'Year' },
  { key: 'genre',  label: 'Genre' },
  { key: 'format', label: 'Format' },
  { key: 'folder', label: 'Folder' },
] as const
const ALBUM_COLS_KEY = 'tggr_album_visible_cols'
const ALBUM_WIDTHS_KEY = 'tggr_album_col_widths'

export function loadAlbumCols(): Set<string> {
  try {
    const saved = localStorage.getItem(ALBUM_COLS_KEY)
    if (saved) return new Set(JSON.parse(saved))
  } catch { /* storage blocked */ }
  return new Set(ALBUM_COLS.map(c => c.key))
}

export function saveAlbumCols(cols: Set<string>): void {
  try { localStorage.setItem(ALBUM_COLS_KEY, JSON.stringify([...cols])) } catch { /* storage blocked */ }
}

export function loadAlbumColWidths(): Record<string, number> {
  try { return JSON.parse(localStorage.getItem(ALBUM_WIDTHS_KEY) || '{}') } catch { return {} }
}

export function saveAlbumColWidths(w: Record<string, number>): void {
  try {
    if (Object.keys(w).length) localStorage.setItem(ALBUM_WIDTHS_KEY, JSON.stringify(w))
    else localStorage.removeItem(ALBUM_WIDTHS_KEY)
  } catch { /* storage blocked */ }
}

export type TagField = 'title' | 'artist' | 'album' | 'album_artist' | 'year' | 'track_number' | 'disc_number' | 'genre' | 'comment' | 'composer' | 'bpm' | 'label' | 'lyrics'

// Text/textarea fields driven by the generic form loop. `compilation` is a
// boolean checkbox handled separately in populateForm/saveTags.
export const TAG_FIELDS: TagField[] = [
  'title', 'artist', 'album', 'album_artist', 'year',
  'track_number', 'disc_number', 'genre', 'comment', 'composer', 'bpm', 'label', 'lyrics',
]

// Tags the Tags panel browses by, in order. Each one's values open to the
// tags in its browse path (Settings: browse_paths), one level per tag.
export const BROWSE_TAGS: { field: string; label: string }[] = [
  { field: 'artist',       label: 'Artist' },
  { field: 'album_artist', label: 'Album Artist' },
  { field: 'album',        label: 'Album' },
  { field: 'genre',        label: 'Genre' },
  { field: 'year',         label: 'Year' },
  { field: 'composer',     label: 'Composer' },
]

export interface TagStep { field: string; value: string }
export const pathKey = (path: TagStep[]) => JSON.stringify(path.map(s => [s.field, s.value]))

export interface DirNode {
  name:     string
  path:     string
  hasDirs?: boolean   // false = known to have no subfolders (no arrow)
  tracks?: number     // tracks at or below it
  unreadable?: number // audio files at or below it that tggr can't read
  children: DirNode[] | null
  loading:  boolean
  expanded: boolean
}

export interface State {
  // sidebar
  sidebarMode:       'tags' | 'files' | 'quality' | 'groups'
  // tags panel
  artists:           Artist[]
  albumsByArtist:    Map<string, Album[]>
  // tag tree: which tags are open and their values (loaded on open); the
  // selected node as its path from the top tag (empty = all tracks); open
  // nodes and their children's values, keyed by pathKey()
  expandedTags:      Set<string>
  tagValues:         Map<string, TagValue[]>
  tagPath:           TagStep[]
  expandedNodes:     Set<string>
  nodeValues:        Map<string, TagValue[]>
  browsePaths:       Record<string, string[]>
  // files panel
  rootNode:          DirNode | null
  selectedDirectory: string | null
  // track list
  tracks:            Track[]
  // Files view of a folder: its audio files tggr can't read, shown greyed after the tracks.
  unreadable:        { total: number; files: import('./api').UnreadableFile[] }
  total:             number
  selectedIds:       Set<number>
  query:             string
  queryMode:         '' | 'glob' | 'regex'   // '' = plain word search
  searchRoot:        boolean                 // search the whole library, not just the view
  // scan
  scanJob:           ScanJob | null
  scanPollTimer:     ReturnType<typeof setInterval> | null
  // columns
  visibleCols:       Set<string>
  colPickerOpen:     boolean
  // view
  viewMode:          'list' | 'albums'
  // quality panel
  qualityIssues:     IssueCount | null
  selectedIssue:     string | null
  selectedGroup:     string | null   // the Groups tab: a group id, '-' = in none, null = in any
  // pending cover from lookup
  pendingCoverAlbumId: string | null
  // pending MB IDs from lookup result (written on save)
  pendingLookupResult: LookupResult | null
  // incremented after every cover write to bust browser cache
  coverBust: number
  // sorting
  sortKey:           string | null
  sortDir:           'asc' | 'desc'
  // filters
  // The filter bar (filterbar.ts): checks and has-filters AND, formats and qualities OR.
  filters:           { issues: string[]; formats: string[]; qualities: string[]; has: string[]; groups: string[] }
  // configured music dirs (for source column) and library roots (folder moves)
  musicDirs:         string[]
  libraryRoots:      string[]
  // pagination: the top row shown (0-based) and rows per page
  offset:            number
  pageSize:          number
}

export const state: State = {
  sidebarMode:       'tags',
  artists:           [],
  albumsByArtist:    new Map(),
  expandedTags:      new Set(['artist']),
  tagValues:         new Map(),
  tagPath:           [],
  expandedNodes:     new Set(),
  nodeValues:        new Map(),
  browsePaths:       { artist: ['album'], album_artist: ['album'] },
  rootNode:          null,
  selectedDirectory: null,
  tracks:            [],
  unreadable:        { total: 0, files: [] },
  total:             0,
  selectedIds:       new Set(),
  query:             '',
  queryMode:         '',
  searchRoot:        false,
  scanJob:           null,
  scanPollTimer:     null,
  visibleCols:       loadColPrefs(),
  colPickerOpen:     false,
  viewMode:          'list',
  qualityIssues:     null,
  selectedIssue:     null,
  selectedGroup:     null,
  pendingCoverAlbumId: null,
  pendingLookupResult: null,
  coverBust: 0,
  sortKey:           null,
  sortDir:           'asc',
  filters:           { issues: [], formats: [], qualities: [], has: [], groups: [] },
  musicDirs:         [],
  libraryRoots:      [],
  offset:            0,
  pageSize:          loadPageSize(),
}
