// Typed API client — thin wrappers around fetch

export interface Track {
  id: number
  read_only?: boolean
  missing?: boolean                  // the file isn't at its scanned path any more
  layout_path?: string | null        // where its library's layout puts it, when that's elsewhere
  groups?: string[]                  // the groups it's in (names)
  quality_off?: string[]             // Quality checks its groups turn off
  has_cover?: number | null          // embedded cover art (1/0; null = not scanned since covers were tracked)
  cover_width?: number | null
  cover_height?: number | null
  cover_bytes?: number | null
  lyrics_lookup?: { status: string; at: number } | null   // the last lyrics lookup
  path: string
  filename: string
  directory: string
  format: string
  size: number | null
  mtime: number | null
  duration: number | null
  bitrate: number | null
  sample_rate: number | null
  channels: number | null
  title: string | null
  artist: string | null
  album: string | null
  album_artist: string | null
  year: string | null
  genre: string | null
  track_number: string | null
  disc_number: string | null
  comment: string | null
  composer: string | null
  bpm: string | null
  label: string | null
  lyrics: string | null
  compilation: string | null
  mb_track_id: string | null
  mb_artist_id: string | null
  mb_album_id: string | null
  mb_album_artist_id: string | null
  mb_release_group_id: string | null
  mb_release_track_id: string | null
  mb_disc_id?: string | null        // what a CD rip recorded (tools/cd-ripper)
  cd_toc?: string | null
  barcode?: string | null
  isrc?: string | null
  rip_match?: string | null
  rip_quality?: string | null
  folder_cover?: boolean          // the folder has a cover image
  duplicate?: DuplicateMark | null   // likely duplicates of it (null: none, or the check is off)
  scanned_at: number
  first_scanned_at?: number | null   // when the scanner first saw it (older tracks: the file's creation time)
  tagged_at: number | null
  // Edits held for review (null when none). The UI overlays these on the
  // fields above and keeps the on-file values in _orig.
  staged?: (StagedEntry & { via_folder?: boolean }) | null
  _orig?: Record<string, string | null>
}

export interface StagedEntry {
  tags: Record<string, string | null>
  new_path: string | null
}

export interface FindReplaceRequest {
  track_ids: number[]; field: string; find: string; replace: string
  regex: boolean; case_sensitive: boolean
}

export interface BulkRenameRequest {
  track_ids: number[]
  find: string
  replace: string
  regex: boolean
  case_sensitive: boolean
  match_all: boolean
  apply_to: 'name' | 'ext' | 'both'
  transform: 'none' | 'lower' | 'upper' | 'title' | 'capitalize'
}

export interface RenameItem {
  id: number
  folder: string
  old: string
  new: string
  status: 'rename' | 'same' | 'conflict' | 'error'
  message: string | null
}

export type StagedLine =
  | { kind: 'tag'; id: number; name: string; field: string; old: string | null; new: string | null }
  | { kind: 'path'; id: number; name: string; old: string; new: string }
  | { kind: 'folder'; src: string; old: string | null; new: string | null; tracks: number }
  // a folder's cover image; old/new: "current", "none" or "set:<stored image>"
  | { kind: 'folder_cover'; dir: string; old: string; new: string }

export interface StagedAction {
  id: number
  ts: number
  summary: string
  count: number
  details: boolean
  lines: StagedLine[]
}

export interface StagedDir {
  src: string
  dst: string
  tracks: number
}

export interface StagedTrack {
  id: number
  title: string | null
  filename: string
  path: string
  new_path: string | null
  changes: { field: string; old: string | null; new: string | null }[]
}

/** A source folder's other files (cover, .cue, logs, Scans/…) and where they'd go. */
export interface ExtrasFolder {
  dir: string; whole: boolean; dest: string | null; files: number; refs: boolean; discs: boolean; bring: boolean
  items: { name: string; dir: boolean; files: number; to: string | null; trash: boolean }[]
}
export interface WriteError { id?: number; dir?: string; name?: string; error: string }

/** What an editing call did: held for review, or written straight away. */
/** One album-level tag in one folder that Fill album tags would copy into empty tracks. */
export interface FillRow {
  key: string; directory: string; field: string; value: string
  values: { value: string; count: number; label?: string; thumb?: number }[]
  fill: number; of: number; on: boolean
}

export interface EditResult {
  staged: boolean
  applied?: number
  errors?: WriteError[]
  missing?: number                   // files gone from disk: nothing was written
}

export interface TrackList {
  total: number
  tracks: Track[]
}

export interface Artist {
  artist: string
  track_count: number
}

export interface Album {
  album: string
  artist: string | null
  album_artist: string | null
  track_count: number
  cover_track_id: number
  quality: Record<string, number>      // per dot check: how many of its tracks fail it
  staged: number                       // tracks with staged changes
}

/** A listed track (the list's own shape) plus what the duplicates dialog needs. */
export interface DuplicateTrack extends Track {
  library: string | null              // its library root
  album_key: string                   // its folder + cleaned-up album ('' = none)
  album_mates: number                 // tracks sharing that album_key, itself included
  likelihood: number | null                  // its best pair in the group, %
  evidence: Record<string, number>           // that pair's evidence: tags / musicbrainz / sound -> %
}
export interface DuplicateGroup { tracks: DuplicateTrack[]; likelihood: number }   // keeper first
/** One album in a set of albums sharing duplicate tracks (GET /duplicate-albums). */
export interface DuplicateAlbum {
  key: string; directory: string; album: string | null; album_artist: string | null; library: string | null
  tracks: Track[]                     // the list's shape, by disc + track #
  shared: number[]                    // its tracks with a copy in another album of the set
  highest_track: number | null; discs: number
  mb_album_id: string | null; release_tracks: number | null   // that release's track count, once looked up
  folder_tracks: number[]             // every track in its folder (Replace trashes the folder whole)
}
/** A listed track's duplicates (the ⧉ mark; core/duplicates.py info()). */
export interface DuplicateMark {
  pct: number; kinds: Record<string, number>; keeper: boolean
  others: { id: number; path: string; format: string; bitrate: number | null }[]   // keeper first
}

export interface AlbumRow {
  album: string; directory: string; tracks: number; expected: number | null; discs: number
  album_artist: string | null; artist: string | null; year: string | null; genre: string | null
  format: string | null; bitrate: number | null; cover_track_id: number; mixed: string[]
  values: Record<string, string[]>     // distinct values of each mixed field, most common first
  ids: number[]                        // its tracks (none when read-only)
  quality: Record<string, number>      // per dot check: how many of its tracks fail it
  staged: number                       // tracks with staged changes
  moving: string | null                // where a staged folder move takes it
  // In a Quality-check view: the whole album, not just the tracks listed.
  total?: number; passing?: number
  lookup?: { failing: number; tried: number; last: number | null }   // Missing lyrics: not found so far
  expected_from: 'musicbrainz' | 'tags' | null   // where `expected` came from
  missing: number                               // tracks its MusicBrainz release has and it lacks
  missing_tracks: [number, number, string | null][]   // [disc, position, title], the first 40
}

/** A track an album's MusicBrainz release has and no file here does (a placeholder row). */
export interface MissingTrack {
  directory: string; album: string; disc: number; position: number; title: string | null; duration: number | null
}

export interface RescanResult { at: number; ok: boolean; message: string }

/** Characters in names: smart colons, per-character replacements, and the rest. */
export interface Naming { smart_colon: boolean; chars: Record<string, string>; other: string }

export interface LidarrNaming {
  replace_illegal: boolean
  colon: AppSettings['naming_colon']
  artist_folder_format: string
  track_format: string
  multi_disc_track_format: string
}

/** Clean up → MP3 recording IDs: the last check or fix (core/mp3ids.py). */
export interface Mp3Ids {
  status: 'idle' | 'running' | 'done' | 'error'; action: 'check' | 'fix' | null
  done: number; total: number; error: string | null; log: string | null; at: number | null
  fixed: { files: number; failed: { path: string; error: string }[] } | null
  counts: { add_ufid: number; replace_ufid: number; add_txxx: number }
  found: { id: number; path: string; action: 'add_ufid' | 'replace_ufid' | 'add_txxx'; to: string; txxx: string | null; ufid: string | null }[]
  found_total: number
}

/** Aurral tracks tggr unmonitored (or, in a preview, would). */
export interface AurralUnmonitor {
  unmonitored: number; already: number; missing: number; failed: number
  tracks: { album: string; title: string; id: string }[]
  error: string | null
}

/** One Aurral track an unmonitor pass handled; now_path null = the file left tggr's library. */
export interface AurralUnmonitored {
  recording: string; release_group: string | null
  status: 'unmonitored' | 'already' | 'missing' | 'done'
  aurral_id: string | null; title: string | null; artist: string | null; album: string | null
  path: string | null; now_path: string | null; at: number
}

export interface AppSettings {
  notify_urls?: string               // Apprise URLs (a secret: never sent back)
  public_url?: string
  rename_on_save: boolean
  rename_template: string
  acoustid_api_key: string
  discogs_token: string
  scan_tags: string[]
  music_dirs: string[]
  scan_exclude: string[]
  auto_scan_minutes: number
  stage_changes: boolean
  follow_changes?: boolean            // reload the lists on background changes (off by default)
  library_roots: string[]
  layout_libraries: string[]
  library_templates: Record<string, string>
  groups: Group[]
  lrclib_api_key: string
  lrclib_app_id: string
  lyrics_retry_days: number
  trash_max_days: number
  album_search_fetch: number
  album_search_score: number
  history_max_days: number
  lyrics_view_instrumental: boolean
  lyrics_view_not_found: boolean
  lyrics_view_not_found_before: string
  mb_view_not_found: boolean
  mb_view_not_found_before: string
  // Album sources (Settings → Album sources).
  scan_tags_known?: string[]
  source_deezer: boolean
  source_itunes: boolean
  cover_order: CoverSourceKey[]
  source_fields: Partial<Record<SourceKey, SourceField[]>>
  source_search_policy: 'ask' | 'auto'
  source_auto_threshold: number
  sources_view_not_found: boolean
  sources_view_not_found_before: string
  cover_target: 'folder' | 'tracks' | 'both'
  cover_embed_size: number
  search_fields: string[]
  quality_off: string[]
  duplicate_min_likelihood: number   // Duplicate tracks: pairs at least this likely (%) count
  duplicate_keep_libraries: string[] // ... and copies in these libraries are kept first, in order
  duplicate_keep_both: string[][]    // album folders kept as both: not duplicates of each other
  cover_folder_size: number
  browse_paths: Record<string, string[]>
  naming_replace_illegal: boolean
  naming_colon: 'smart' | 'delete' | 'dash' | 'space_dash' | 'space_dash_space' | 'chars'
  naming_chars: Record<string, string> | null    // null: from the two Lidarr settings above
  naming_other: string
  lidarr_url: string
  lidarr_api_key: string
  navidrome_url: string
  navidrome_user: string
  navidrome_password: string
  ma_url: string
  ma_token: string
  aurral_url: string
  aurral_key: string
  aurral_unmonitor?: boolean
  ma_providers: string[]
  navidrome_folders: Record<string, string>
  ma_folders: Record<string, string>
  rescans?: Record<string, RescanResult>
  rescan_mode: 'off' | 'delay' | 'quiet'
  rescan_delay_seconds: number
  rescan_quiet_minutes: number
  rescan_pending?: { since: number; due: number; folders: number } | null
  secrets_set?: Record<string, boolean>   // keys/tokens are never sent back, only whether set
  secrets_encrypted?: boolean
  default_music_dir?: string
  env_library_roots?: string[]
  effective_library_roots?: string[]
}

// ─── Album sources (backend core/sources.py) ─────────────────────────────────
export type SourceKey = 'deezer' | 'itunes'
export type CoverSourceKey = 'caa' | SourceKey | 'discogs'
export type SourceField = 'cover' | 'label' | 'year'
/** A folder's album on one source: linked (confirmed or waiting for you) or looked up and not found. */
export interface SourceLink {
  directory: string; source: SourceKey; status: 'linked' | 'missing'; album_id: string | null
  method: 'barcode' | 'isrc' | 'search' | 'manual' | null; score: number | null; reasons: string | null
  confirmed: boolean; at: number
  title?: string | null; artist?: string | null; date?: string | null; label?: string | null; barcode?: string | null
  link?: string | null; cover?: string | null; cover_size?: number | null; tracks?: number
}
/** A scored album a search (or the evidence) found. */
export interface SourceCandidate {
  source: SourceKey; id: string; title: string | null; artist: string | null; date: string | null; label: string | null
  barcode: string | null; link: string | null; cover: string | null; cover_size: number | null; tracks: number
  score: number; reasons: string
}
export interface SourceMatch {
  directory: string; album?: string | null; artist?: string | null; barcode?: string | null
  links: Partial<Record<SourceKey, SourceLink>>; candidates: Partial<Record<SourceKey, SourceCandidate[]>>
  errors: Record<string, string>
}
export interface SourceCover {
  source: CoverSourceKey; label: string; url: string; size: number | null; confirmed: boolean
  title: string | null; artist: string | null; reasons: string | null; method: string | null
}
export interface SourceFill {
  albums: { directory: string; tracks: number; changes: number; fields: string[]
            values: Partial<Record<'label' | 'year', { value: string; source: string }>> }[]
  changes: number; staged: boolean; applied?: number; errors?: { error: string }[]
}

/** One field (or "path": the move) a written change set on one track. */
export interface HistoryPart { track_id: number; name: string; field: string; old: string | null; new: string | null; undone: boolean; blocked: string | null }

export interface ChangeLogEntry {
  id: number
  ts: number
  kind: string
  summary: string
  undone: number
  count: number | null
}

export interface ScanJob {
  id: string
  status: 'pending' | 'running' | 'done' | 'error' | 'cancelled' | 'interrupted' | 'paused'
  started_at: number | null
  finished_at: number | null
  total: number
  scanned: number
  error: string | null
  directory?: string | null          // null = whole library
  phase?: string | null              // listing | reading | pruning
  changed?: number | null
  kind?: 'scan' | 'lyrics' | 'fingerprint' | 'convert' | 'mb_releases'
}

export interface About {
  version: string; image: string | null; commit: string | null; built: string | null; started: number
  python: string; mutagen: string; tools: Record<string, boolean>; tracks: number; staged: number
  scan_dirs: string[]; source: string
  license: string; upstream: string; config_dir: string; db_bytes: number; trash_bytes: number
}

export interface TagUpdate {
  title?: string | null
  artist?: string | null
  album?: string | null
  album_artist?: string | null
  year?: string | null
  genre?: string | null
  track_number?: string | null
  disc_number?: string | null
  comment?: string | null
  composer?: string | null
  bpm?: string | null
  lyrics?: string | null
  compilation?: string | null
  mb_track_id?: string | null
  mb_artist_id?: string | null
  mb_album_id?: string | null
  mb_album_artist_id?: string | null
  mb_release_group_id?: string | null
  mb_release_track_id?: string | null
}

export interface LookupResult {
  title: string | null
  artist: string | null
  album: string | null
  album_artist: string | null
  year: string | null
  track_number: string | null
  disc_number: string | null
  mb_track_id: string | null
  mb_artist_id: string | null
  mb_album_id: string | null
  mb_album_artist_id: string | null
  score: number
  source: string
  tagged?: boolean                  // the recording the track is already tagged with
}

export interface MbRelease {
  mb_album_id: string | null
  album: string | null
  year: string | null
  country: string | null
  format: string | null
  track_count: number | null
}

/** One disc from "Disc IDs from track lengths". */
export interface DiscIdResult { album: string; status: 'staged' | 'skipped' | 'has one'; why?: string; disc_id?: string; toc?: string
  on_musicbrainz?: string[]; matches_album?: boolean }
/** What a CD rip recorded, with the MusicBrainz links that use it. */
export interface DiscInfo {
  discs: { disc: string; disc_id: string | null; toc: string | null; attach_url: string | null }[]
  barcode: string | null; isrcs: number; isrc_url: string | null; rip_match: string[]
  trouble: { title: string; quality: string }[]; ripped: boolean; mb_album_id: string | null
}

export type IssueKey =
  'missing_title' | 'missing_artist' | 'missing_album' | 'missing_year' | 'missing_genre' | 'missing_track_number' | 'missing_album_artist' | 'duplicate_tracks' | 'duplicate_albums' | 'missing_files' | 'not_in_layout' | 'missing_lyrics' | 'covers_none' | 'covers_no_folder' | 'covers_no_tracks' | 'covers_both' | 'covers_oversized' | 'mb_no_album' | 'mb_no_release_group' | 'mb_track_ids' | 'mb_mixed_album' | 'rip_near' | 'rip_trouble' | 'group_layout_conflict' | 'src_unconfirmed' | 'covers_no_source' | 'missing_tracks'
/** One Quality check: its last count (null: never run), when, and whether it's turned off. */
export interface IssueEntry { tracks: number | null; albums: number | null; at: number | null; off: boolean }
export type IssueCount = Record<IssueKey, IssueEntry>

export type CoverAction = 'copy_to_folder' | 'move_to_folder' | 'copy_to_tracks' | 'move_to_tracks' | 'delete_folder' | 'delete_tracks' | 'shrink'
export interface CoverAlbum {
  directory: string; track_ids: number[]; embedded: number; folder: boolean
  album: string; artist: string; mb_album_id: string | null   // what to search its cover by
}
export interface CoverResult { directory: string; folder: number; tracks: number; note: string | null; errors: { id: number | null; error: string }[] }

export interface TreeEntry {
  name: string
  path: string
  has_dirs?: boolean
  tracks?: number       // at or below it (folders only)
  unreadable?: number   // audio files tggr can't read, at or below it
}

/** An audio file tggr can't read (WAV, WMA, m4p...), with why and what to do. */
export interface UnreadableFile { path: string; name: string; directory: string; ext: string; size: number; why: string; fix: string }

export interface MbCandidate {
  mb_album_id: string; album: string; artist: string | null; date: string | null; country: string | null
  formats: string[]; discs: number | null; tracks: number | null; type: string | null; score: number; tagged?: boolean
  added?: boolean; by_disc_id?: boolean; by_mbid?: boolean   // named by the MusicBrainz ID typed into the search
  rg_id?: string | null; same_group?: boolean   // an edition of the release group the tracks are tagged with
}

export interface MbReleaseTrack {
  key: string; disc: number; position: number; number: string | null; title: string; artist: string | null
  mb_artist_id: string | null; mb_track_id: string | null; duration: number | null; composer?: string | null
  mb_release_track_id?: string | null
}

export type MbIdField = 'mb_track_id' | 'mb_artist_id' | 'mb_album_id' | 'mb_album_artist_id' | 'mb_release_group_id' | 'mb_release_track_id'

export interface MbDup {
  pct: number; new: boolean   // new: not a duplicate before the match
  with: { id: number; path: string; title: string | null; album: string | null; pct: number; new: boolean; in_selection: boolean }[]
}

export interface MbMatch {
  release: { mb_album_id: string; album: string; album_artist: string | null; date: string | null
             year: string | null; original_year: string | null; country: string | null; discs: number; genre?: string | null; rg_id?: string | null
             mb_album_artist_id?: string | null }
  release_tracks: MbReleaseTrack[]
  items: { id: number; filename: string; title: string | null; artist: string | null; track_number: string | null
           disc_number: string | null; duration: number | null; key: string | null; score: number
           title_similarity: number | null; genre?: string | null; composer?: string | null
           by_id?: 'mb_release_track_id' | 'mb_track_id' | null   // paired by a MusicBrainz ID it already had
           mb?: Partial<Record<MbIdField, string>>              // its MusicBrainz IDs now (set ones only)
           dup?: MbDup }[]                                     // would be a duplicate once matched (core/duplicates.py preview)
  unmatched: string[]
  current?: { album: string | null; album_artist: string | null; year: string | null; genre: string | null
              mb_album_id?: string | null; mb_release_group_id?: string | null; mb_album_artist_id?: string | null }
}

export interface LyricsItem {
  id: number; title: string; artist: string | null; status: string; lyrics: string | null; error?: string
  group?: string; query?: LyricsQuery | null
}

export interface LyricsQuery { title: string; artist: string; album: string }
/** A group you made (core/groups.py): optional layout, and Quality checks that don't apply to its tracks. */
export interface Group { id: string; name: string; layout: string; quality_off: string[] }
export interface LyricsHit {
  id: number; title: string; artist: string; album: string | null; duration: number | null
  synced: string | null; plain: string | null; instrumental: boolean
}
export interface LyricsPlan {
  track: { id: number; title: string | null; artist: string | null; album: string | null; album_artist: string | null
           duration: number | null; lyrics: string | null }
  group: { id: string; name: string; skip: boolean }
  queries: LyricsQuery[]
  last: { status: string; at: number } | null
}

export interface MergeGroup {
  key: string; directory: string; album: string; album_artist: string; tracks: number
  artists: string[]; year: string; discs: number[]; new_discs: string[]
}

export interface MergeAlbumsRequest {
  track_ids: number[]; target: string | null; order: string[]; preview: boolean
  album: string; album_artist: string; year: string; discs: 'keep' | 'per_album'; move: boolean
}

/** A workflow (core/workflows.py): an ingest, run on a schedule or by hand. */
export interface WfStep { type: string; [k: string]: unknown }
/** One field of a workflow action (core/workflows.py ACTIONS): the editor draws it by kind. */
export interface WfField {
  key: string; label: string; default: unknown; hint?: string; tip?: string; unit?: string; min?: number; max?: number
  kind: 'folder' | 'library' | 'int' | 'percent' | 'bool' | 'choice' | 'multi' | 'tagset' | 'urls'
  choices?: unknown[]
}
/** An action a workflow step can be. phase: 0 source, 1 tag changes, 2 move, 3 after writing, 4 report. */
export interface WfAction { type: string; label: string; desc: string; phase: number; max: number | null; group?: string; fields: WfField[] }
export interface WfSchedule { time: string; days: number[] }   // days: 0 = Monday
export interface Workflow {
  id: number; name: string; enabled: boolean; schedule: WfSchedule | null; steps: WfStep[]
  next_run: number | null
  last_run: { id: string; status: string; started_at: number; finished_at: number | null; counts: Record<string, number>; dry_run: number; trigger: string } | null
}
export interface WfAlbum {
  directory: string; album: string; artist: string | null; tracks: number
  outcome: 'filed' | 'tagged' | 'unchanged' | 'review' | 'skipped' | 'no_match' | 'held' | 'error' | 'waiting'
  quality?: number; reasons?: string[]; error?: string; dest?: string | null; lyrics?: number; changes?: number
  replaygain?: boolean; cover?: string
  ids?: number[]                     // its tracks (Review filters to them)
  release?: { id: string; album: string; artist: string; date: string | null; country: string | null; tracks: number; by_disc_id: boolean }
}
/** GET /api/home/generation: what an open page polls to follow background changes. */
export interface Generation {
  gen: number; staged: number; running: string | null
  last_run: { id: string; workflow_id: number; name: string; status: string; dry_run: boolean; finished_at: number; counts: Record<string, number> } | null
}
export interface WfRun {
  id: string; workflow_id: number; name: string; trigger: string; dry_run: boolean; status: string
  phase: string | null; done: number; total: number; started_at: number; finished_at: number | null
  counts: Record<string, number>; albums: WfAlbum[]; notes: string[]; change_id: number | null; error: string | null
}

/** One record of tggr's own log (core/logbuffer.py). */
export interface LogRecord { seq: number; ts: number; level: string; name: string; msg: string; access: boolean }

export interface LibraryInfo {
  path: string; name: string; parent: string; active: boolean; writable: boolean; tracks: number
  layout: boolean                    // checked against a layout (Quality → Not in layout)
  template: string                   // its own layout ('' = the standard one)
}

export interface TagValue {
  value: string
  track_count: number
  album_count?: number   // its albums (folder + album), shown in the album view
  child_count?: number   // values of the tree's next tag among these tracks, when asked for
}

export interface StagedCount {
  count: number
  steps: number
  last_step: { id: number; ts: number; summary: string; count: number } | null
}

export interface TreeResult {
  path: string
  dirs: TreeEntry[]
  files: TreeEntry[]
}

let unauthorizedHandler: (() => void) | null = null

/** Register a callback invoked whenever an API call returns 401. */
export function setUnauthorizedHandler(fn: () => void): void {
  unauthorizedHandler = fn
}

/**
 * Behind an auth proxy (Pomerium), an expired session answers every API call
 * with a redirect to the sign-in page. fetch can't follow that cross-origin,
 * so without this each call -- and every 1-2 s poll -- fails as "Failed to
 * fetch". `redirect: 'manual'` turns it into a detectable opaqueredirect: we
 * stop calling the API and show one "sign in again" banner instead.
 */
export class SessionExpired extends Error {
  constructor() { super('Your sign-in has expired') }
}
export let sessionExpired = false
let sessionExpiredHandler: (() => void) | null = null
export function onSessionExpired(fn: () => void) { sessionExpiredHandler = fn }

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  if (sessionExpired) throw new SessionExpired()
  const res = await fetch(url, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
    redirect: 'manual',
  })
  if (res.type === 'opaqueredirect') {
    if (!sessionExpired) { sessionExpired = true; sessionExpiredHandler?.() }
    throw new SessionExpired()
  }
  if (!res.ok) {
    // A 401 on anything other than the login attempt means the session lapsed.
    if (res.status === 401 && !url.startsWith('/api/auth/login')) unauthorizedHandler?.()
    const text = await res.text()
    throw new Error(`${method} ${url} → ${res.status}: ${text}`)
  }
  return res.json() as Promise<T>
}

// Library
export type BoxAlbum = {
  directory: string; album: string; release: string
  tracks: { id: number; filename: string; disc_number: string; track_number: string; new_disc: string; new_track: string }[]
}

export const api = {
  backup: {
    /** The backup zip (with this browser's interface preferences). */
    download: async (prefs: Record<string, string>, parts: string[], secrets: boolean): Promise<{ blob: Blob; name: string }> => {
      const res = await fetch('/api/backup', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ prefs, parts, secrets }) })
      if (!res.ok) throw new Error(`${res.status}: ${await res.text()}`)
      const name = /filename="?([^";]+)"?/.exec(res.headers.get('content-disposition') ?? '')?.[1] ?? 'tggr-backup.zip'
      return { blob: await res.blob(), name }
    },
    restore: async (file: File, parts: string[]) => {
      const fd = new FormData(); fd.append('file', file); fd.append('parts', parts.join(','))
      const res = await fetch('/api/backup/restore', { method: 'POST', body: fd })
      const body = await res.json().catch(() => ({}))
      if (!res.ok) throw new Error(body.detail ?? `${res.status}`)
      return body as { ok: boolean; restored: string[]; tracks: number; created: string | null; version: string | null
        prefs: Record<string, string> | null; environment: string | null }
    },
  },

  auth: {
    status: () => request<{ required: boolean; authed: boolean }>('GET', '/api/auth/status'),
    login: (password: string) => request<{ ok: boolean }>('POST', '/api/auth/login', { password }),
    logout: () => request<{ ok: boolean }>('POST', '/api/auth/logout'),
  },

  library: {
    tracks: (params: Record<string, string | number> = {}) => {
      const qs = new URLSearchParams(params as Record<string, string>).toString()
      return request<TrackList>('GET', `/api/library/tracks${qs ? '?' + qs : ''}`)
    },
    trackIds: (params: Record<string, string | number> = {}) => {
      const qs = new URLSearchParams(params as Record<string, string>).toString()
      return request<{ ids: number[] }>('GET', `/api/library/track-ids${qs ? '?' + qs : ''}`)
    },
    formats: () => request<string[]>('GET', '/api/library/formats'),
    summary: (ids: number[]) =>
      request<{ count: number; values: Record<string, string>; mixed: string[]; read_only: number }>(
        'POST', '/api/library/summary', { track_ids: ids }),
    search: (q: string, limit = 50, offset = 0) =>
      request<TrackList>('GET', `/api/library/search?q=${encodeURIComponent(q)}&limit=${limit}&offset=${offset}`),
    track: (id: number) => request<Track>('GET', `/api/library/track/${id}`),
    /** compute=false: the stored results only (nothing is run). */
    issues: (compute = true) => request<IssueCount>('GET', `/api/library/issues${compute ? '' : '?compute=false'}`),
    checkIssue: (key: IssueKey) => request<IssueEntry>('POST', `/api/library/issues/${key}/check`),
    dead: () => request<TrackList>('GET', '/api/library/dead'),
    removeTracks: (ids: number[]) => request<{ removed: number }>('POST', '/api/library/remove', ids),
    deleteFiles: (ids: number[]) => request<{ deleted: number }>('POST', '/api/library/delete-files', ids),
    convertible: (roots: string[]) => request<{ available: boolean; folders: { dir: string; root: string; files: { path: string; name: string; ext: string; to: string | null; size: number; protected: boolean; taken: boolean }[] }[] }>(
      'POST', '/api/library/convert', { roots }),
    convert: (paths: string[]) => request<{ job_id: string; files: number }>('POST', '/api/library/convert', { paths }),
    mp3Ids: () => request<Mp3Ids>('GET', '/api/library/mp3-ids'),
    mp3IdsStart: (action: 'check' | 'fix') => request<Mp3Ids>('POST', `/api/library/mp3-ids/${action}`),
    emptyFolders: (roots: string[]) => request<{ folders: { dir: string; root: string; count: number; bytes: number; files: string[] }[] }>(
      'POST', '/api/library/empty-folders', { roots }),
    deleteEmptyFolders: (dirs: string[]) => request<{ deleted: number; errors: WriteError[] }>(
      'POST', '/api/library/empty-folders', { delete: dirs }),
    deletePreview: (ids: number[]) => request<{ tracks: number; folders: (ExtrasFolder & { files_on: boolean; folder_on: boolean })[] }>(
      'POST', '/api/library/delete-files', { track_ids: ids, preview: true }),
    deleteWith: (ids: number[], folders: Record<string, { files: boolean; folder: boolean }>) =>
      request<{ deleted: number; other_files: number; folders_removed: number }>('POST', '/api/library/delete-files', { track_ids: ids, folders }),
    artists: () => request<Artist[]>('GET', '/api/library/artists'),
    valueCounts: (ids: number[], field: string) =>
      request<{ count: number; values: { value: string; tracks: number }[] }>(
        'POST', '/api/library/value-counts', { track_ids: ids, field }),
    tagValues: (field: string, path?: string, child?: string) => {
      const qs = new URLSearchParams({ field, ...(path ? { path } : {}), ...(child ? { child } : {}) })
      return request<TagValue[]>('GET', `/api/library/tag-values?${qs}`)
    },
    albumList: (params: Record<string, string | number> = {}) => {
      const qs = new URLSearchParams(params as Record<string, string>).toString()
      return request<AlbumRow[]>('GET', `/api/library/album-list${qs ? '?' + qs : ''}`)
    },
    missingTracks: (directories: string[]) =>
      request<MissingTrack[]>('GET', `/api/library/missing-tracks?${new URLSearchParams({ directories: JSON.stringify(directories) })}`),
    albums: (artist?: string) =>
      request<Album[]>('GET', `/api/library/albums${artist ? '?artist=' + encodeURIComponent(artist) : ''}`),
    selection: (ids: number[]) => request<{ token: string }>('POST', '/api/library/selection', { ids }),
    exportM3u: (ids: number[], params: Record<string, string | number> = {}) => {
      const qs = new URLSearchParams(params as Record<string, string>).toString()
      return request<{ m3u: string }>('POST', `/api/library/export-m3u${qs ? '?' + qs : ''}`, ids).then(r => r.m3u)
    },
    history: (limit = 50) => request<ChangeLogEntry[]>('GET', `/api/library/history?limit=${limit}`),
    undo: (id: number) => request<{ restored: number; kind: string; errors: WriteError[] }>('POST', `/api/library/history/${id}/undo`),
    undoStart: (id: number) => request<{ started: boolean; change_id: number }>('POST', `/api/library/history/${id}/undo?background=1`),
    undoStatus: () => request<{ running: boolean; change_id: number | null; label: string; seconds?: number;
                                result: { restored: number; kind: string; errors: WriteError[] } | null; error: string | null }>(
      'GET', '/api/library/history/undo-status'),
    historyParts: (id: number) => request<{ id: number; summary: string; parts: HistoryPart[] | null }>('GET', `/api/library/history/${id}`),
    undoPart: (id: number, trackId: number, field: string) =>
      request<{ undone: [number, string]; change_undone: boolean }>('POST', `/api/library/history/${id}/undo-part`, { track_id: trackId, field }),
    duplicates: () => request<{ total: number; groups: DuplicateGroup[]; min_likelihood: number; keep_libraries: string[] }>('GET', '/api/library/duplicates'),
    duplicateAlbums: () => request<{ sets: { albums: DuplicateAlbum[] }[]; keep_libraries: string[] }>('GET', '/api/library/duplicate-albums'),
    keepBoth: (directories: string[]) => request<{ keep_both: string[][] }>('POST', '/api/library/duplicate-albums/keep-both', { directories }),
    releaseSizes: (ids: string[]) => request<Record<string, number | null>>('POST', '/api/library/release-sizes', { ids }),
    fingerprints: () => request<{ tracks: number; fingerprinted: number; available: boolean }>('GET', '/api/library/fingerprints'),
    fingerprintAll: () => request<{ job_id: string | null; tracks: number }>('POST', '/api/library/fingerprints'),
    trashInfo: () => request<{ count: number; bytes: number }>('GET', '/api/library/trash'),
    emptyTrash: () => request<{ removed: number; bytes: number }>('POST', '/api/library/trash/empty'),
    trashItems: () => request<{ items: TrashItem[] }>('GET', '/api/library/trash/items'),
    unreadable: (directory: string) => request<{ total: number; files: UnreadableFile[] }>('GET', `/api/library/unreadable?directory=${encodeURIComponent(directory)}`),
    disk: () => request<{ total: number; used: number; free: number; trash_bytes: number; old_trash_bytes?: number; db_bytes: number }>('GET', '/api/library/disk'),
    discardTrash: (names: string[]) => request<{ removed: number; bytes: number; missing: string[] }>('POST', '/api/library/trash/discard', { names }),
  },

  tags: {
    update: (trackId: number, tags: TagUpdate) =>
      request<EditResult>('PATCH', `/api/tags/${trackId}`, tags),
    bulk: (trackIds: number[], tags: TagUpdate) =>
      request<EditResult>('POST', '/api/tags/bulk', { track_ids: trackIds, tags }),
    separators: (field: string, trackIds: number[] | null) =>
      request<{ separators: { sep: string; tracks: number; values: { value: string; tracks: number }[] }[] }>(
        'POST', '/api/tags/separators', { field, track_ids: trackIds }),
    standardize: (body: { field: string; track_ids: number[] | null; separators: string[]; keep: string[]; preview: boolean }) =>
      request<EditResult & { tracks: number; changes: { old: string; new: string; tracks: number }[] }>(
        'POST', '/api/tags/standardize', body),
    boxNumbers: (body: { track_ids: number[] | null; skip: string[][]; preview: boolean }) =>
      request<EditResult & { albums: BoxAlbum[]; tracks: number }>('POST', '/api/tags/box-numbers', body),
    parsePreview: (trackIds: number[], pattern: string) =>
      request<{ total: number; matched: number; changing: number;
                items: { id: number; path: string; matched: boolean; tags: Record<string, string>; changes: Record<string, string> }[] }>(
        'POST', '/api/tags/parse-preview', { track_ids: trackIds, pattern }),
    parseNames: (trackIds: number[], pattern: string, exclude: number[]) =>
      request<EditResult & { changed: number }>('POST', '/api/tags/parse', { track_ids: trackIds, pattern, exclude }),
    mergeAlbums: (body: MergeAlbumsRequest) =>
      request<EditResult & { groups: MergeGroup[]; target: string; tracks: number; moves: number;
                             clashes: { id: number; filename: string; error: string }[] }>(
        'POST', '/api/tags/merge-albums', body),
    fillAlbum: (body: { track_ids: number[]; choices: Record<string, string>; skip: string[]; preview: boolean }) =>
      request<EditResult & { rows: FillRow[]; tracks: number; cover_tracks: number }>('POST', '/api/tags/fill-album', body),
    editValues: (trackIds: number[], field: string, add: string[], remove: string[]) =>
      request<EditResult & { changed: number }>('POST', '/api/tags/values', { track_ids: trackIds, field, add, remove }),
    replaygain: (trackIds: number[]) =>
      request<EditResult & { measured: number; albums: number; errors: { id?: number; name: string; error: string }[] }>(
        'POST', '/api/tags/replaygain', { track_ids: trackIds }),
    replaygainStatus: () =>
      request<{ available: boolean; tool: string | null }>('GET', '/api/tags/replaygain/status'),
    renamePreview: (req: BulkRenameRequest) =>
      request<{ items: RenameItem[]; counts: Record<string, number> }>('POST', '/api/tags/rename-preview', req),
    rename: (req: BulkRenameRequest & { exclude: number[] }) =>
      request<{ planned: number; skipped: number; staged: boolean; moved: number; errors: WriteError[] }>(
        'POST', '/api/tags/rename', req),
    // target: Move to library (a library root, and keep folders or use its layout)
    refilePreview: (trackIds: number[], target?: { library?: string; arrange: 'keep' | 'layout' }) =>
      request<{ moves: { id: number; from: string; to: string }[]; in_place: number; errors: WriteError[]; folders: ExtrasFolder[];
                clashes: { id: number; name: string; from: string; to: string }[] }>(
        'POST', '/api/tags/reorganize', { track_ids: trackIds, preview: true, ...(target ?? {}) }),
    // onClash: a file already at the destination -- leave both, replace it, or remove ours (the left-over)
    refile: (trackIds: number[], extras: Record<string, boolean> = {}, target?: { library?: string; arrange: 'keep' | 'layout' },
             onClash: 'leave' | 'replace' | 'remove' = 'leave') =>
      request<{ planned: number; moved: number; staged: boolean; errors: WriteError[]; missing?: number; trashed?: number }>(
        'POST', '/api/tags/reorganize', { track_ids: trackIds, extras, ...(target ?? {}), on_clash: onClash }),
    moveTo: (trackIds: number[], folder: string) =>
      request<{ planned: number; moved: number; staged: boolean; errors: WriteError[]; missing?: number }>(
        'POST', '/api/tags/move-to', { track_ids: trackIds, folder }),
    autonumber: (trackIds: number[]) =>
      request<EditResult & { numbered: number }>('POST', '/api/tags/autonumber', { track_ids: trackIds }),
    findReplace: (req: FindReplaceRequest) =>
      request<EditResult & { changed: number }>('POST', '/api/tags/find-replace', req),
    findReplacePreview: (req: FindReplaceRequest) =>
      request<{ changed: number; changes: { id: number; name: string; before: string; after: string }[] }>(
        'POST', '/api/tags/find-replace', { ...req, preview: true }),
  },

  staged: {
    list: () => request<{ count: number; tracks: StagedTrack[]; dirs: StagedDir[] }>('GET', '/api/staged'),
    count: () => request<StagedCount>('GET', '/api/staged/count'),
    actions: () => request<{ count: number; steps: StagedAction[]; other: StagedLine[] }>('GET', '/api/staged/actions'),
    undo: () => request<{ summary: string; restored: number }>('POST', '/api/staged/undo'),
    discardPart: (trackId: number, field: string) =>
      request<{ discarded: number }>('POST', '/api/staged/discard-part', { track_id: trackId, field }),
    discardStep: (id: number) => request<{ discarded: number }>('POST', `/api/staged/steps/${id}/discard`),
    discardFolderCover: (directory: string) =>
      request<{ discarded: number }>('POST', '/api/staged/discard-folder-cover', { directory }),
    apply: (trackIds?: number[]) =>
      request<{ applied: number; folders?: number; errors: WriteError[]; missing?: number; change_id: number | null }>(
        'POST', '/api/staged/apply', { track_ids: trackIds ?? null }),
    applyStart: (trackIds?: number[]) =>
      request<{ id: string }>('POST', '/api/staged/apply/start', trackIds ? { track_ids: trackIds, dirs: [] } : {}),
    applyStatus: (id: string) => request<{
      done: number; total: number; current: string; error: string | null
      result: { applied: number; folders?: number; errors: WriteError[]; missing?: number; change_id: number | null } | null
    }>('GET', `/api/staged/apply/${id}`),
    discard: (trackIds?: number[], dirs?: string[]) =>
      request<{ discarded: number }>('POST', '/api/staged/discard',
        { track_ids: trackIds ?? null, dirs: dirs ?? null }),
  },

  jobs: {
    startScan: (directory?: string) =>
      request<{ job_id: string; directory: string | null }>(
        'POST', `/api/jobs/scan${directory ? '?directory=' + encodeURIComponent(directory) : ''}`),
    list: () => request<ScanJob[]>('GET', '/api/jobs'),
    get: (jobId: string) => request<ScanJob>('GET', `/api/jobs/${jobId}`),
    cancel: (jobId: string) => request<{ cancelling: boolean }>('POST', `/api/jobs/${jobId}/cancel`),
  },

  about: () => request<About>('GET', '/api/about'),
  home: () => request<{
    tracks: number; albums: number; staged: number
    libraries: { path: string; name: string; active: boolean; writable: boolean; tracks: number }[]
    quality: { key: string; tracks: number; albums: number; at: number }[]
    recent_albums: { directory: string; album: string | null; artist: string | null; tracks: number; cover_track_id: number }[]
    changes: ChangeLogEntry[]
    jobs: { id: string; kind: string; status: string; scanned: number; total: number }[]
    workflows: Workflow[]; workflow_running: string | null
  }>('GET', '/api/home'),
  /** Polled: `gen` moves whenever tracks, staged changes, History or workflows change. */
  generation: () => request<Generation>('GET', '/api/home/generation'),

  fs: {
    tree: (path?: string) =>
      request<TreeResult>('GET', `/api/fs/tree${path ? '?path=' + encodeURIComponent(path) : ''}`),
    move: (src: string, dst: string) => request<EditResult>('POST', '/api/fs/move', { src, dst }),
    rename: (path: string, name: string) => request<EditResult>('POST', '/api/fs/rename', { path, name }),
  },

  settings: {
    get: () => request<AppSettings>('GET', '/api/config'),
    libraries: () => request<LibraryInfo[]>('GET', '/api/config/libraries'),
    testSource: (source: string, value: string, app_id?: string, extra?: { url?: string; user?: string }) =>
      request<{ ok: boolean; message: string }>('POST', `/api/config/test/${source}`, { value, app_id, ...extra }),
    lidarrNaming: () => request<LidarrNaming>('GET', '/api/config/lidarr-naming'),
    rescan: () => request<Record<string, RescanResult>>('POST', '/api/config/rescan'),
    aurralUnmonitor: (dryRun: boolean) => request<AurralUnmonitor>('POST', `/api/config/aurral/unmonitor?dry_run=${dryRun}`),
    aurralUnmonitored: () => request<AurralUnmonitored[]>('GET', '/api/config/aurral/unmonitored'),
    setLibrary: (path: string, active: boolean) =>
      request<{ active: boolean; removed?: number; job_id?: string | null }>('POST', '/api/config/libraries', { path, active }),
    update: (s: Partial<AppSettings>) => request<AppSettings>('PATCH', '/api/config', s),
    renamePreview: (template: string, tags?: Record<string, string>, ext?: string, trackId?: number,
                    naming?: Naming) =>
      request<{ ok: boolean; preview?: string; path?: string; error?: string }>(
        'POST', '/api/config/rename-preview', { template, tags, ext, track_id: trackId, ...naming }),
  },

  workflows: {
    list: () => request<{ workflows: Workflow[]; running: string | null; defaults: WfStep[]; actions: WfAction[]; server_time: string; server_tz: string }>('GET', '/api/workflows'),
    save: (id: number | null, w: { name: string; enabled: boolean; schedule: WfSchedule | null; steps: WfStep[] }) =>
      request<Workflow>(id === null ? 'POST' : 'PUT', id === null ? '/api/workflows' : `/api/workflows/${id}`, w),
    remove: (id: number) => request<{ deleted: number }>('DELETE', `/api/workflows/${id}`),
    forget: (id: number) => request<{ forgotten: number }>('POST', `/api/workflows/${id}/forget`),
    setEnabled: (id: number, enabled: boolean) => request<Workflow>('PUT', `/api/workflows/${id}/enabled`, { enabled }),
    run: (id: number, dry_run = false, retry_seen = false) =>
      request<{ run_id: string }>('POST', `/api/workflows/${id}/run`, { dry_run, retry_seen }),
    runs: (limit = 20) => request<WfRun[]>('GET', `/api/workflows/runs?limit=${limit}`),
    getRun: (id: string) => request<WfRun>('GET', `/api/workflows/runs/${id}`),
    cancel: (id: string) => request<{ cancelling: boolean }>('POST', `/api/workflows/runs/${id}/cancel`),
    testNotify: (urls?: string) => request<{ sent: number }>('POST', '/api/workflows/notify/test', { urls }),
    testWorkflowNotify: (id: number, urls?: string) => request<{ sent: number }>('POST', `/api/workflows/${id}/notify/test`, { urls }),
  },

  logs: {
    get: (q: { after?: number; level?: string; q?: string; access?: boolean }) =>
      request<{ records: LogRecord[]; last: number; kept: number; capacity: number; since: number }>('GET',
        '/api/logs?' + new URLSearchParams({ after: String(q.after ?? 0), level: q.level ?? 'DEBUG', q: q.q ?? '', access: String(!!q.access) })),
  },

  groups: {
    list: () => request<(Group & { tracks: number })[]>('GET', '/api/groups'),
    summary: () => request<{ any: number; none: number }>('GET', '/api/groups/summary'),
    of: (trackIds: number[]) => request<{ total: number; in: Record<string, number> }>('POST', '/api/groups/of', { track_ids: trackIds }),
    setMembers: (trackIds: number[], groupId: string, add: boolean) =>
      request<{ changed: number }>('POST', '/api/groups/members', { track_ids: trackIds, group_id: groupId, add }),
  },
  lyrics: {
    fetch: (trackIds: number[], prefer: string, overwrite: boolean, query: LyricsQuery | null = null) =>
      request<{ items: LyricsItem[]; common: Record<keyof LyricsQuery, string | null> }>(
        'POST', '/api/lyrics/fetch', { track_ids: trackIds, prefer, overwrite, query }),
    stage: (items: Record<number, string>) =>
      request<EditResult & { changed: number }>('POST', '/api/lyrics/stage', { items }),

    plan: (trackId: number) => request<LyricsPlan>('GET', `/api/lyrics/plan/${trackId}`),
    search: (q: { title?: string; artist?: string; album?: string; q?: string }) =>
      request<{ hits: LyricsHit[] }>('POST', '/api/lyrics/search', q),
    lookup: (opts: { track_ids?: number[] | null; prefer?: string; retry?: boolean; retry_days?: number | null; instrumental_to_none?: boolean }) =>
      request<{ job_id: string | null; tracks: number }>('POST', '/api/lyrics/lookup', opts),
  },

  lookup: {
    albumSearch: (trackIds: number[], album?: string, artist?: string, by: 'album' | 'artist' | 'track' = 'album', track?: string,
                  source: 'auto' | 'names' | 'tags' = 'auto', release?: string, offset = 0, mbid?: string) =>
      request<{ album: string | null; artist: string | null; track?: string; by: string; local_tracks: number; candidates: MbCandidate[];
                fetch?: number; offset?: number; more?: boolean; score_first?: number }>(
        'POST', '/api/lookup/album/search', { track_ids: trackIds, album, artist, by, track, source, release, offset, mbid }),
    discIds: (trackIds: number[]) =>
      request<EditResult & { results: DiscIdResult[]; tracks?: number }>('POST', '/api/lookup/disc-ids', { track_ids: trackIds }),
    mbSeedArtists: (trackIds: number[]) =>
      request<{ lookup: string[]; linked: number }>('POST', '/api/lookup/mb-seed/artists', { track_ids: trackIds }),
    mbArtist: (name: string) =>
      request<{ status: string; mbid: string | null }>('POST', '/api/lookup/mb-artist', { name }),
    mbSeed: (trackIds: number[], redirectUri: string, artists?: Record<string, { status: string; mbid: string | null }>) =>
      request<{ action: string; album: string; fields: [string, string][]; artists: { linked: number; ambiguous: string[]; unknown: string[]; unchecked: string[] } }>('POST', '/api/lookup/mb-seed', { track_ids: trackIds, redirect_uri: redirectUri, artists }),
    discInfo: (trackIds: number[]) =>
      request<DiscInfo>('POST', '/api/lookup/disc-info', { track_ids: trackIds }),
    mbMissing: (trackIds: number[]) =>
      request<{ marked: number }>('POST', '/api/lookup/mb-missing', { track_ids: trackIds }),
    albumScore: (trackIds: number[], mbAlbumId: string) =>
      request<{ mb_album_id: string; quality: number; matched: number; local: number; release_tracks: number }>(
        'POST', '/api/lookup/album/score', { track_ids: trackIds, mb_album_id: mbAlbumId }),
    albumMatch: (trackIds: number[], mbAlbumId: string) =>
      request<MbMatch>('POST', '/api/lookup/album/match', { track_ids: trackIds, mb_album_id: mbAlbumId }),
    albumApply: (body: { mb_album_id: string; pairs: Record<number, string>; fields: string[]; original_year: boolean; cover: boolean
                         keep?: string[]; unpaired?: number[]; genre?: string }) =>
      request<EditResult & { changed: number; covers: number; folder_covers: number }>('POST', '/api/lookup/album/apply', body),
    search: (trackId: number) =>
      request<LookupResult[]>('POST', `/api/lookup/search/${trackId}`),
    releaseTags: (mbAlbumId: string, mbTrackId: string | null) =>
      request<{ album: string | null; album_artist: string | null; mb_album_artist_id: string | null; year: string | null
                genre: string | null; composer: string | null; track_number: string | null; disc_number: string | null
                mb_release_group_id: string | null; mb_release_track_id: string | null }>(
        'GET', `/api/lookup/release-tags/${encodeURIComponent(mbAlbumId)}?mb_track_id=${encodeURIComponent(mbTrackId ?? '')}`),
    infer: (trackId: number) =>
      request<LookupResult | null>('POST', `/api/lookup/infer/${trackId}`),
    releases: (mbTrackId: string) =>
      request<MbRelease[]>('GET', `/api/lookup/releases/${encodeURIComponent(mbTrackId)}`),
    status: () =>
      request<{ fpcalc_installed: boolean; acoustid_configured: boolean; fpcalc_available: boolean; method: string }>(
        'GET', '/api/lookup/status'
      ),
    applyCover: (trackId: number, mbAlbumId: string) =>
      request<{ ok: boolean }>('POST', `/api/lookup/cover/${trackId}?mb_album_id=${encodeURIComponent(mbAlbumId)}`),
  },

  spectrogram: {
    url: (trackId: number) => `/api/spectrogram/${trackId}`,
    status: () => request<{ available: boolean }>('GET', '/api/spectrogram/status'),
  },

  sources: {
    links: (directory: string) =>
      request<Partial<Record<SourceKey, SourceLink>>>('GET', `/api/sources/links?directory=${encodeURIComponent(directory)}`),
    match: (trackIds: number[], refresh = false, sources?: SourceKey[]) =>
      request<SourceMatch>('POST', '/api/sources/match', { track_ids: trackIds, refresh, sources }),
    /** Without albumId: confirm the link there is. With: link to that album (picked by you). */
    link: (directory: string, source: SourceKey, albumId?: string) =>
      request<SourceLink>('POST', '/api/sources/link', { directory, source, album_id: albumId }),
    unlink: (directory: string, source: SourceKey) =>
      request<{ removed: boolean }>('POST', '/api/sources/unlink', { directory, source }),
    covers: (trackIds: number[]) =>
      request<{ directory: string; order: CoverSourceKey[]; covers: SourceCover[]; errors: Record<string, string> }>(
        'POST', '/api/sources/covers', { track_ids: trackIds }),
    fill: (trackIds: number[], preview = true) =>
      request<SourceFill>('POST', '/api/sources/fill', { track_ids: trackIds, preview }),
  },
  covers: {
    url: (trackId: number) => `/api/covers/${trackId}`,
    set: async (trackIds: number[], src: { file?: File; url?: string; mb_album_id?: string }) => {
      const form = new FormData()
      form.append('track_ids', JSON.stringify(trackIds))
      if (src.file) form.append('file', src.file)
      if (src.url) form.append('url', src.url)
      if (src.mb_album_id) form.append('mb_album_id', src.mb_album_id)
      const res = await fetch('/api/covers/set', { method: 'POST', body: form })
      if (!res.ok) {
        let msg = await res.text()
        try { msg = JSON.parse(msg).detail ?? msg } catch { /* plain text */ }
        throw new Error(msg)
      }
      return res.json() as Promise<EditResult & { folders: number; tracks: number; errors: { id: number | null; error: string }[] }>
    },
    search: (album: string, artist: string) =>
      request<{ mb_album_id: string; album: string; artist: string | null; date?: string | null; country?: string | null
                 score?: number; tracks?: number | null; formats?: string[] }[]>(
        'GET', `/api/covers/search?album=${encodeURIComponent(album)}&artist=${encodeURIComponent(artist)}`),
    plan: (trackIds: number[]) =>
      request<{ albums: CoverAlbum[] }>('POST', '/api/covers/albums', { track_ids: trackIds, dry_run: true }),
    albums: (trackIds: number[], action: CoverAction) =>
      request<EditResult & { albums: CoverResult[] }>('POST', '/api/covers/albums', { track_ids: trackIds, action }),
    /** Where Review shows a staged or replaced cover from ("set:<name>" tokens). */
    stored: (token: string) => `/api/covers/stored/${encodeURIComponent(token.slice(4))}`,
    folder: (dir: string) => `/api/covers/folder?directory=${encodeURIComponent(dir)}`,
    update: async (trackId: number, file: File): Promise<EditResult & { ok: boolean }> => {
      const form = new FormData()
      form.append('file', file)
      const res = await fetch(`/api/covers/${trackId}`, { method: 'POST', body: form })
      if (!res.ok) {
        const text = await res.text()
        throw new Error(`POST /api/covers/${trackId} → ${res.status}: ${text}`)
      }
      return res.json()
    },
  },
}

export type TrashItem = { name: string; label?: string; kind: 'file' | 'folder'; files: number; bytes: number; trashed_at: number }
