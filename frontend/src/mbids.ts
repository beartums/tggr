// MusicBrainz IDs a match would REPLACE (a track already has one and the
// match gives another): shown as a warning wherever a match is staged, since
// players and Aurral identify albums and tracks by these IDs.
import type { MbDup, MbIdField, MbMatch, MbReleaseTrack } from './api'
import { esc } from './util'

export const MB_ID_LABEL: Record<MbIdField, string> = {
  mb_release_group_id: 'release group', mb_album_id: 'release', mb_album_artist_id: 'album artist',
  mb_track_id: 'recording', mb_release_track_id: 'release track', mb_artist_id: 'artist',
}

export interface IdChange { field: MbIdField; from: string; to: string }

function nextIds(m: MbMatch, t: MbReleaseTrack | null | undefined): [MbIdField, string | null | undefined][] {
  const rel = m.release
  const next: Partial<Record<MbIdField, string | null | undefined>> = {
    mb_album_id: rel.mb_album_id, mb_release_group_id: rel.rg_id, mb_album_artist_id: rel.mb_album_artist_id,
    ...(t ? { mb_track_id: t.mb_track_id, mb_release_track_id: t.mb_release_track_id, mb_artist_id: t.mb_artist_id } : {}),
  }
  return Object.entries(next) as [MbIdField, string | null | undefined][]
}

/** What release track `t` of match `m` would replace in track `it`'s IDs (set ones that differ). */
export function idChanges(m: MbMatch, it: MbMatch['items'][number], t: MbReleaseTrack | null | undefined): IdChange[] {
  const out: IdChange[] = []
  for (const [f, to] of nextIds(m, t)) {
    const from = it.mb?.[f]
    if (from && to && from !== to) out.push({ field: f, from, to })
  }
  return out
}

/** The IDs track `it` has none of that the match would fill in. */
export function idAdds(m: MbMatch, it: MbMatch['items'][number], t: MbReleaseTrack | null | undefined): MbIdField[] {
  return nextIds(m, t).filter(([f, to]) => to && !it.mb?.[f]).map(([f]) => f)
}

/** The release-level warning: the tracks are tagged with another release (or another album entirely). */
export function releaseWarning(m: MbMatch): string {
  const cur = m.current, rel = m.release
  if (!cur) return ''
  if (cur.mb_release_group_id && rel.rg_id && cur.mb_release_group_id !== rel.rg_id)
    return `<div class="mbid-warn" title="Release group now ${esc(cur.mb_release_group_id)} → ${esc(rel.rg_id)}">⚠ A different album: your tracks are tagged with another MusicBrainz release group. Staging replaces their IDs.</div>`
  if (cur.mb_album_id && cur.mb_album_id !== rel.mb_album_id)
    return `<div class="mbid-warn mbid-warn-soft" title="Release now ${esc(cur.mb_album_id)} → ${esc(rel.mb_album_id)}">⚠ Another edition: your tracks are tagged with a different release of this album. Staging replaces their release IDs.</div>`
  return ''
}

/** Hover text for a list of changes. */
export const changesTip = (cs: IdChange[]) => cs.map(c => `${MB_ID_LABEL[c.field]}: ${c.from} → ${c.to}`).join('\n')

/** Hover text for a track that would be a duplicate once matched. */
export function dupTip(d: MbDup): string {
  const head = d.new ? 'Matching makes this a duplicate of:' : 'Already a duplicate (and still would be) of:'
  return head + '\n' + d.with.map(w => `${w.pct}% ${w.in_selection ? '(also in this album) ' : ''}${w.path}${w.new ? '' : ' (already)'}`).join('\n')
}

/** The ⧉ mark on a track's row. */
export const dupChip = (d: MbDup | undefined) => d
  ? `<span class="dupl-chip${d.new ? ' dupl-new' : ''}" title="${esc(dupTip(d))}">⧉ ${d.pct}%</span>` : ''
