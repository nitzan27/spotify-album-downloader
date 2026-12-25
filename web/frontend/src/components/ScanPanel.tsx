import { useEffect, useState } from 'react'
import type { ChangeEvent, FormEvent } from 'react'
import {
  getJobStatus,
  isNetworkError,
  resumeScan,
  startScan,
  submitJobsBatch,
} from '../api'
import type { JobStatusResponse, MissingAlbumResult } from '../api'
import { albumFolderName } from '../downloadFolder'
import { COUNTRY_CODES } from '../countryCodes'
import { hiddenKey, loadHidden, saveHidden } from '../hiddenAlbums'
import type { HiddenAlbum } from '../hiddenAlbums'
import { readList, saveList } from '../savedList'
import { JobStatusView } from './JobStatusView'
import type { TrackedJob } from './DownloadsPanel'

const POLL_INTERVAL_MS = 2000
const MAX_POLL_RETRIES = 5
const MAX_POLL_RETRY_DELAY_MS = 15000

// Mirrors ConnectAccount's Avatar component: falls back to a plain
// initial-letter tile if coverUrl is null (an older cached scan entry, or a
// genuinely missing Spotify image) or the image 404s.
function AlbumCover({ coverUrl, artist }: { coverUrl: string | null; artist: string }) {
  const [imageFailed, setImageFailed] = useState(false)

  if (coverUrl && !imageFailed) {
    return <img className="album-cover" src={coverUrl} alt="" onError={() => setImageFailed(true)} />
  }

  return (
    <span className="album-cover album-cover-placeholder" aria-hidden="true">
      {artist.charAt(0).toUpperCase()}
    </span>
  )
}

interface Props {
  loggedIn: boolean
  hosted: boolean
  onJobsCreated: (jobs: TrackedJob[]) => void
  existingAlbumFolders: Set<string> | null
  downloadedAlbums: Set<string>
  downloadingAlbums: Set<string>
  canDownload: boolean
  onBlockedDownload: () => void
}

export function ScanPanel({
  loggedIn,
  hosted,
  onJobsCreated,
  existingAlbumFolders,
  downloadedAlbums,
  downloadingAlbums,
  canDownload,
  onBlockedDownload,
}: Props) {
  const [market, setMarket] = useState('IL')
  const [jobId, setJobId] = useState<string | null>(null)
  const [status, setStatus] = useState<JobStatusResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [selected, setSelected] = useState<Set<number>>(new Set())
  const [queuing, setQueuing] = useState(false)
  const [wholeAlbums, setWholeAlbums] = useState(false)
  const [hidden, setHidden] = useState<HiddenAlbum[]>(loadHidden)
  const hiddenKeys = new Set(hidden.map(hiddenKey))

  const updateHidden = (albums: HiddenAlbum[]) => {
    setHidden(albums)
    saveHidden(albums)
  }

  const hideAlbum = (index: number, { artist, album }: MissingAlbumResult) => {
    // Read again first, so an album hidden in another tab isn't lost.
    updateHidden([...loadHidden(), { artist, album }])
    setSelected((prev) => new Set([...prev].filter((i) => i !== index)))
  }

  const unhideAlbum = (album: HiddenAlbum) =>
    updateHidden(loadHidden().filter((other) => hiddenKey(other) !== hiddenKey(album)))

  const wasJustDownloaded = (result: MissingAlbumResult) =>
    downloadedAlbums.has(albumFolderName(result.artist, result.album))

  const isAlreadyDownloaded = (result: MissingAlbumResult) =>
    (existingAlbumFolders?.has(albumFolderName(result.artist, result.album)) ?? false) ||
    wasJustDownloaded(result)

  const isDownloading = (result: MissingAlbumResult) =>
    downloadingAlbums.has(albumFolderName(result.artist, result.album))

  useEffect(() => {
    if (!jobId) return
    let cancelled = false
    let timer: number | undefined

    const poll = async (retriesLeft = MAX_POLL_RETRIES) => {
      try {
        const result = await getJobStatus(jobId)
        if (cancelled) return
        setStatus(result)
        const stillInFlight =
          result.status === 'queued' ||
          result.status === 'running' ||
          (result.status === 'rate_limited' && result.will_auto_retry)
        if (stillInFlight) {
          timer = window.setTimeout(() => poll(MAX_POLL_RETRIES), POLL_INTERVAL_MS)
        }
      } catch (err) {
        if (cancelled) return
        // A raw network blip (DNS drop, dev server restart) shouldn't throw
        // away a long scan's progress - retry with backoff before surfacing
        // an error, same reasoning as DownloadsPanel's job polling.
        if (isNetworkError(err) && retriesLeft > 0) {
          const attempt = MAX_POLL_RETRIES - retriesLeft
          const delay = Math.min(POLL_INTERVAL_MS * 2 ** attempt, MAX_POLL_RETRY_DELAY_MS)
          timer = window.setTimeout(() => poll(retriesLeft - 1), delay)
          return
        }
        setError((err as Error).message)
      }
    }
    poll()

    return () => {
      cancelled = true
      if (timer) window.clearTimeout(timer)
    }
  }, [jobId])

  const handleStart = async (event: FormEvent) => {
    event.preventDefault()
    setError(null)
    setStatus(null)
    setSelected(new Set())
    try {
      const { job_id } = await startScan({ market: market.trim() })
      setJobId(job_id)
    } catch (err) {
      setError((err as Error).message)
    }
  }

  const handleOpenList = async (event: ChangeEvent<HTMLInputElement>) => {
    const input = event.target
    const file = input.files?.[0]
    if (!file) return
    setError(null)
    try {
      const albums = await readList(file)
      setJobId(null)
      setSelected(new Set())
      setStatus({ status: 'done', progress: `Opened "${file.name}".`, error: null, results: albums })
    } catch (err) {
      setError((err as Error).message)
    }
    input.value = '' // so choosing the same file again still fires
  }

  const handleResume = async () => {
    if (!jobId) return
    try {
      const { job_id } = await resumeScan(jobId)
      setJobId(job_id)
      setStatus(null)
    } catch (err) {
      setError((err as Error).message)
    }
  }

  const toggle = (index: number) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(index)) next.delete(index)
      else next.add(index)
      return next
    })
  }

  const results: MissingAlbumResult[] | null = status?.results ?? null

  // Alphabetical (artist, then album as a tiebreaker) rather than whatever
  // order the scan happened to discover albums in. Sorts a list of original
  // indices rather than `results` itself, since `selected` is a Set of
  // indices into `results` - re-sorting `results` in place would silently
  // scramble which album a given index actually refers to.
  const sortedIndices = results
    ? results
        .map((_, i) => i)
        .filter((i) => !hiddenKeys.has(hiddenKey(results[i])))
        .sort((a, b) => results[a].artist.localeCompare(results[b].artist) || results[a].album.localeCompare(results[b].album))
    : []

  const sections = [
    {
      title: 'In your library, with missing tracks',
      hint: null,
      indices: sortedIndices.filter((i) => !results?.[i].suggested),
    },
    {
      title: 'More from artists you like',
      hint: "Albums blocked in your market that aren't in your library.",
      indices: sortedIndices.filter((i) => results?.[i].suggested),
    },
  ]

  // If a download folder is (re-)chosen, an album finishes downloading, or an
  // album starts downloading (e.g. queued from a previous scan), drop any
  // now-unselectable albums from the selection.
  useEffect(() => {
    if (!results) return
    setSelected((prev) => {
      const next = new Set(prev)
      for (const i of prev) {
        if (isAlreadyDownloaded(results[i]) || isDownloading(results[i])) next.delete(i)
      }
      return next
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [existingAlbumFolders, downloadedAlbums, downloadingAlbums, results])

  const selectAll = (indices: number[]) => {
    if (!results) return
    const available = indices.filter((i) => !isAlreadyDownloaded(results[i]) && !isDownloading(results[i]))
    setSelected((prev) => new Set([...prev, ...available]))
  }

  const clearSelection = (indices: number[]) =>
    setSelected((prev) => new Set([...prev].filter((i) => !indices.includes(i))))

  const handleDownloadSelected = async () => {
    if (!canDownload) {
      onBlockedDownload()
      return
    }
    if (!results) return
    const selectedAlbums = results.filter((_: MissingAlbumResult, i: number) => selected.has(i))
    if (selectedAlbums.length === 0) return
    setQueuing(true)
    setError(null)
    try {
      const { job_ids } = await submitJobsBatch({
        albums: selectedAlbums.map((r) => ({
          artist: r.artist,
          album: r.album,
          album_ids: r.album_ids,
          only_titles: wholeAlbums ? undefined : r.missing_titles,
        })),
      })
      onJobsCreated(
        job_ids.map((id, i) => ({
          id,
          label: `${selectedAlbums[i].artist} - ${selectedAlbums[i].album}`,
          artist: selectedAlbums[i].artist,
          album: selectedAlbums[i].album,
          albumIds: selectedAlbums[i].album_ids,
          onlyTitles: wholeAlbums ? undefined : selectedAlbums[i].missing_titles,
          createdAt: Date.now(),
        })),
      )
      setSelected(new Set())
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setQueuing(false)
    }
  }

  // Only stretch to match the sidebar's height (see styles.css) once there
  // are results to fill that space with - an empty/pre-scan card staying
  // small looks intentional, whereas stretching it before there's anything
  // to show would just be dead space.
  const scanning = jobId !== null && !error && (!status || !['done', 'error'].includes(status.status))
  const hasResults = results !== null && results.length > 0

  return (
    <div className={`card${hasResults ? ' card-filled' : ''}`}>
      <h2>Scan for region-locked tracks</h2>
      <p className="muted">
        Finds albums in your saved library and playlists with tracks unavailable in your market that you don't have
        downloaded yet, plus blocked albums by the artists you like most.
      </p>

      {!loggedIn && <p className="muted">Connect Spotify to scan, or open a list you saved from an earlier scan.</p>}

      {!jobId && loggedIn && (
        <form onSubmit={handleStart}>
          <label htmlFor="market">Market</label>
          <select id="market" value={market} onChange={(event) => setMarket(event.target.value)} required>
            {COUNTRY_CODES.map(({ code, name }) => (
              <option key={code} value={code}>
                {code} - {name}
              </option>
            ))}
          </select>
          <button type="submit">Scan my library</button>
        </form>
      )}

      {!scanning && (
        <label className="open-list">
          Open a saved list
          <input type="file" accept=".json,application/json" onChange={handleOpenList} />
        </label>
      )}

      {error && (
        <div className="status error" style={{ marginTop: '0.75rem' }}>
          <div className="status-text">{error}</div>
        </div>
      )}

      {status && (status.status === 'queued' || status.status === 'running') && (
        <div style={{ marginTop: '1rem' }}>
          <JobStatusView status={status.status} progress={status.progress} error={status.error} />
        </div>
      )}

      {status?.status === 'rate_limited' && (
        <div style={{ marginTop: '1rem' }}>
          <JobStatusView status={status.status} progress={status.progress} error={status.error} />
          <p className="muted" style={{ marginTop: '0.5rem' }}>
            Spotify's rate limit was hit partway through - your progress was saved.
            {status.will_auto_retry && ' Retrying automatically...'}
          </p>
          <button type="button" onClick={handleResume} style={{ marginTop: '0.5rem' }}>
            Resume scan
          </button>
        </div>
      )}

      {status?.status === 'error' && (
        <div style={{ marginTop: '1rem' }}>
          <JobStatusView status={status.status} progress={status.progress} error={status.error} />
        </div>
      )}

      {status?.status === 'done' && results && (
        <>
          <p className="muted" style={{ marginTop: '1rem' }}>
            {status.progress}
          </p>
          {results.length === 0 ? (
            <p className="muted" style={{ marginTop: '1rem' }}>
              Nothing found - every region-locked track already has a home.
            </p>
          ) : (
            <>
              {sections
                .filter(({ indices }) => indices.length > 0)
                .map(({ title, hint, indices }) => (
                  <section key={title}>
                    <div className="row" style={{ marginTop: '1rem' }}>
                      <span className="result-count">
                        {title} ({indices.length})
                      </span>
                      <span>
                        <button type="button" className="secondary-inverted" onClick={() => selectAll(indices)}>
                          Select all
                        </button>{' '}
                        <button type="button" className="secondary-inverted" onClick={() => clearSelection(indices)}>
                          Clear
                        </button>
                      </span>
                    </div>
                    {hint && <p className="muted">{hint}</p>}
                    <div className="result-list">
                      {indices.map((i: number) => {
                        const result = results[i]
                        const already = isAlreadyDownloaded(result)
                        const downloading = isDownloading(result)
                        const locked = already || downloading
                        return (
                          <div
                            key={`${result.artist}-${result.album}-${i}`}
                            className={`result-item${locked ? ' already-downloaded' : ''}`}
                            onClick={() => {
                              if (!locked) toggle(i)
                            }}
                          >
                            {downloading ? (
                              <span className="result-check" role="img" aria-label="Downloading">
                                <span className="spinner" />
                              </span>
                            ) : already ? (
                              <span className="result-check" role="img" aria-label="Already downloaded">
                                <svg viewBox="0 0 16 16" fill="none" xmlns="http://www.w3.org/2000/svg">
                                  <circle cx="8" cy="8" r="8" fill="#1DB954" />
                                  <path
                                    d="M4.5 8.3L6.8 10.6L11.5 5.6"
                                    stroke="#000000"
                                    strokeWidth="1.6"
                                    strokeLinecap="round"
                                    strokeLinejoin="round"
                                  />
                                </svg>
                              </span>
                            ) : (
                              <span
                                className={`result-check album-toggle${selected.has(i) ? ' checked' : ''}`}
                                role="checkbox"
                                aria-checked={selected.has(i)}
                                tabIndex={0}
                                onKeyDown={(event) => {
                                  if (event.key === ' ' || event.key === 'Enter') {
                                    event.preventDefault()
                                    toggle(i)
                                  }
                                }}
                              >
                                {selected.has(i) ? (
                                  <svg viewBox="0 0 16 16" fill="none" xmlns="http://www.w3.org/2000/svg">
                                    <circle cx="8" cy="8" r="8" fill="#1DB954" />
                                    <path
                                      d="M4.5 8.3L6.8 10.6L11.5 5.6"
                                      stroke="#000000"
                                      strokeWidth="1.6"
                                      strokeLinecap="round"
                                      strokeLinejoin="round"
                                    />
                                  </svg>
                                ) : (
                                  <svg viewBox="0 0 16 16" fill="none" xmlns="http://www.w3.org/2000/svg">
                                    <circle cx="8" cy="8" r="7.25" stroke="#B3B3B3" strokeWidth="1.5" />
                                    <path d="M8 4.75V11.25" stroke="#B3B3B3" strokeWidth="1.5" strokeLinecap="round" />
                                    <path d="M4.75 8H11.25" stroke="#B3B3B3" strokeWidth="1.5" strokeLinecap="round" />
                                  </svg>
                                )}
                              </span>
                            )}
                            <AlbumCover coverUrl={result.cover_url} artist={result.artist} />
                            <span className="result-text">
                              <div className="result-title">
                                {result.artist} - {result.album}
                                {downloading && <span className="muted"> (downloading...)</span>}
                                {!downloading && already && (
                                  <span className="muted"> ({wasJustDownloaded(result) ? 'downloaded' : 'already downloaded'})</span>
                                )}
                              </div>
                              <div className="titles">Missing: {result.missing_titles.join(', ')}</div>
                            </span>
                            <button
                              type="button"
                              className="hide-album"
                              title="Never show this album again"
                              aria-label={`Never show ${result.artist} - ${result.album} again`}
                              onClick={(event) => {
                                event.stopPropagation()
                                hideAlbum(i, result)
                              }}
                            >
                              Hide
                            </button>
                          </div>
                        )
                      })}
                    </div>
                  </section>
                ))}
              <label className="whole-albums">
                <input type="checkbox" checked={wholeAlbums} onChange={(event) => setWholeAlbums(event.target.checked)} />
                Download whole albums, not just the missing tracks
              </label>
              <button
                type="button"
                className={!canDownload ? 'button-disabled-look' : undefined}
                // When a folder isn't chosen yet, stay clickable regardless
                // of selection so the popup always fires - the "nothing
                // selected" disable only applies once a folder is set and
                // that's the only remaining reason to block the click.
                disabled={queuing || (canDownload && selected.size === 0)}
                onClick={handleDownloadSelected}
              >
                {queuing ? 'Queuing...' : `Download selected (${selected.size})`}
              </button>
              <button
                type="button"
                className="secondary"
                disabled={selected.size === 0}
                onClick={() => saveList(results.filter((_, i) => selected.has(i)))}
              >
                Save selected as a list ({selected.size})
              </button>
              {hosted && (
                <p className="muted">
                  To download on your own computer, save a list here and open it in the version you run there.
                </p>
              )}
            </>
          )}
        </>
      )}

      {hidden.length > 0 && (
        <details className="hidden-albums">
          <summary>Hidden albums ({hidden.length})</summary>
          <ul>
            {hidden.map((album) => (
              <li key={hiddenKey(album)}>
                <span>
                  {album.artist} - {album.album}
                </span>
                <button type="button" className="hide-album" onClick={() => unhideAlbum(album)}>
                  Show again
                </button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  )
}
