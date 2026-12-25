import { useEffect, useState } from 'react'
import type { ChangeEvent, FormEvent } from 'react'
import { resumeScan, startPopular, startScan, submitJobsBatch } from '../api'
import type { MissingAlbumResult } from '../api'
import { albumFolderName } from '../downloadFolder'
import { COUNTRY_CODES } from '../countryCodes'
import { albumKey, useHiddenAlbums } from '../hiddenAlbums'
import { readList, saveList } from '../savedList'
import { useJobStatus } from '../useJobStatus'
import { AlbumRow } from './AlbumRow'
import { JobStatusView } from './JobStatusView'
import type { TrackedJob } from './DownloadsPanel'

type AlbumTab = 'library' | 'artists' | 'popular'
type Tab = AlbumTab | 'hidden'

const TABS: { id: Tab; title: string; hint: string }[] = [
  {
    id: 'library',
    title: 'Your library',
    hint: 'Albums in your saved library and playlists with tracks that are blocked in your market.',
  },
  {
    id: 'artists',
    title: 'More from your artists',
    hint: "Blocked albums by the artists you like most that aren't in your library.",
  },
  {
    id: 'popular',
    title: 'Popular',
    hint: 'Blocked albums that people everywhere listen to most, now and of all time, according to ListenBrainz. Hidden albums and ones in your other lists are left out.',
  },
  { id: 'hidden', title: 'Hidden', hint: "Albums you chose to hide. They don't show up in any list." },
]

const tabOf = (result: MissingAlbumResult): AlbumTab =>
  result.popular ? 'popular' : result.suggested ? 'artists' : 'library'

interface Props {
  loggedIn: boolean
  hosted: boolean
  onJobsCreated: (jobs: TrackedJob[]) => void
  existingAlbumFolders: Set<string> | null
  downloadedAlbums: Set<string>
  downloadingAlbums: Set<string>
  canDownload: boolean
  downloadFolder: FileSystemDirectoryHandle | null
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
  downloadFolder,
  onBlockedDownload,
}: Props) {
  const [tab, setTab] = useState<Tab>('library')
  const [market, setMarket] = useState('IL')
  const scan = useJobStatus()
  const popular = useJobStatus()
  const [scanJobId, setScanJobId] = useState<string | null>(null)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [queuing, setQueuing] = useState(false)
  const [queueError, setQueueError] = useState<string | null>(null)
  const [wholeAlbums, setWholeAlbums] = useState(false)
  const { hidden, setHidden, syncError } = useHiddenAlbums(downloadFolder)
  const hiddenKeys = new Set(hidden.map(albumKey))

  // Every list together, each album once: one that is both in the library and
  // popular stays in the library's list.
  const albums = new Map<string, MissingAlbumResult>()
  for (const result of [...(scan.status?.results ?? []), ...(popular.status?.results ?? [])]) {
    const key = albumKey(result)
    if (!albums.has(key) && !hiddenKeys.has(key)) albums.set(key, result)
  }

  const inTab = (id: AlbumTab) => {
    const results = [...albums.values()].filter((result) => tabOf(result) === id)
    // The popular ones arrive most popular first, which is worth keeping.
    if (id === 'popular') return results
    return results.sort((a, b) => a.artist.localeCompare(b.artist) || a.album.localeCompare(b.album))
  }

  const stateOf = (result: MissingAlbumResult) => {
    const folder = albumFolderName(result.artist, result.album)
    if (downloadingAlbums.has(folder)) return 'downloading'
    if (downloadedAlbums.has(folder)) return 'downloaded'
    if (existingAlbumFolders?.has(folder)) return 'already downloaded'
    return 'available'
  }

  // Worked out on every render, so an album that is hidden, downloaded or no
  // longer listed drops out of the selection by itself.
  const selectedAlbums = [...albums.entries()]
    .filter(([key, result]) => selected.has(key) && stateOf(result) === 'available')
    .map(([, result]) => result)

  const select = (results: MissingAlbumResult[]) =>
    setSelected((prev) => new Set([...prev, ...results.filter((r) => stateOf(r) === 'available').map(albumKey)]))

  const deselect = (results: MissingAlbumResult[]) => {
    const keys = new Set(results.map(albumKey))
    setSelected((prev) => new Set([...prev].filter((key) => !keys.has(key))))
  }

  // Without this, an album that failed to download would come back selected.
  useEffect(() => {
    setSelected((prev) => new Set([...prev].filter((key) => !albums.has(key) || stateOf(albums.get(key)!) === 'available')))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [existingAlbumFolders, downloadedAlbums, downloadingAlbums])

  const followScan = (request: () => Promise<{ job_id: string }>) =>
    scan.start(async () => {
      const job = await request()
      setScanJobId(job.job_id)
      return job
    })

  const handleOpenList = async (event: ChangeEvent<HTMLInputElement>) => {
    const input = event.target
    const file = input.files?.[0]
    if (!file) return
    try {
      const results = await readList(file)
      setSelected(new Set())
      scan.show({ status: 'done', progress: `Opened "${file.name}".`, error: null, results })
      setTab(tabOf(results[0]))
    } catch (err) {
      scan.setError((err as Error).message)
    }
    input.value = '' // so choosing the same file again still fires
  }

  const handleDownloadSelected = async () => {
    if (!canDownload) {
      onBlockedDownload()
      return
    }
    if (selectedAlbums.length === 0) return
    setQueuing(true)
    setQueueError(null)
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
      setQueueError((err as Error).message)
    } finally {
      setQueuing(false)
    }
  }

  const marketForm = (buttonLabel: string, onStart: () => void) => (
    <form
      onSubmit={(event: FormEvent) => {
        event.preventDefault()
        onStart()
      }}
    >
      <label htmlFor="market">Market</label>
      <select id="market" value={market} onChange={(event) => setMarket(event.target.value)} required>
        {COUNTRY_CODES.map(({ code, name }) => (
          <option key={code} value={code}>
            {code} - {name}
          </option>
        ))}
      </select>
      <button type="submit">{buttonLabel}</button>
    </form>
  )

  const albumList = (id: AlbumTab) => {
    const results = inTab(id)
    if (results.length === 0) return <p className="muted">Nothing to show here.</p>
    return (
      <>
        <div className="row">
          <span className="result-count">{results.length} album(s)</span>
          <span>
            <button type="button" className="secondary-inverted" onClick={() => select(results)}>
              Select all
            </button>{' '}
            <button type="button" className="secondary-inverted" onClick={() => deselect(results)}>
              Clear
            </button>
          </span>
        </div>
        <div className="result-list">
          {results.map((result) => (
            <AlbumRow
              key={albumKey(result)}
              result={result}
              state={stateOf(result)}
              selected={selected.has(albumKey(result))}
              onToggle={() => (selected.has(albumKey(result)) ? deselect([result]) : select([result]))}
              onHide={() => {
                deselect([result])
                setHidden(result, true)
              }}
            />
          ))}
        </div>
      </>
    )
  }

  const jobProgress = ({ status, error }: typeof scan) => (
    <>
      {error && (
        <div className="status error">
          <div className="status-text">{error}</div>
        </div>
      )}
      {status && status.status !== 'done' && (
        <JobStatusView status={status.status} progress={status.progress} error={status.error} />
      )}
      {status?.status === 'done' && <p className="muted">{status.progress}</p>}
    </>
  )

  const scanControls = (
    <>
      {jobProgress(scan)}
      {scan.status?.status === 'rate_limited' && scanJobId && (
        <>
          <p className="muted">
            Spotify's rate limit was hit partway through - your progress was saved.
            {scan.status.will_auto_retry && ' Retrying automatically...'}
          </p>
          <button type="button" onClick={() => followScan(() => resumeScan(scanJobId))}>
            Resume scan
          </button>
        </>
      )}
      {!scan.inFlight && !scan.status?.results && (
        <>
          {loggedIn ? (
            marketForm('Scan my library', () => followScan(() => startScan({ market })))
          ) : (
            <p className="muted">Connect Spotify to scan, or open a list you saved from an earlier scan.</p>
          )}
        </>
      )}
    </>
  )

  const popularControls = (
    <>
      {jobProgress(popular)}
      {!popular.inFlight &&
        !popular.status?.results &&
        marketForm('Find popular albums', () => popular.start(() => startPopular({ market })))}
    </>
  )

  const countOf = (id: Tab) => {
    if (id === 'hidden') return hidden.length
    const loaded = id === 'popular' ? scan.status?.results || popular.status?.results : scan.status?.results
    return loaded ? inTab(id).length : null
  }

  const listLoaded = tab === 'popular' ? popular.status?.results || inTab('popular').length > 0 : scan.status?.results

  // Only stretch to match the sidebar's height (see styles.css) once there
  // are results to fill that space with - an empty/pre-scan card staying
  // small looks intentional, whereas stretching it before there's anything
  // to show would just be dead space.
  return (
    <div className={`card${albums.size > 0 ? ' card-filled' : ''}`}>
      <h2>Blocked albums</h2>
      <div className="tabs" role="tablist">
        {TABS.map(({ id, title }) => {
          const count = countOf(id)
          return (
            <button
              key={id}
              type="button"
              role="tab"
              id={`tab-${id}`}
              aria-selected={tab === id}
              aria-controls="tab-content"
              onClick={() => setTab(id)}
            >
              {title}
              {count !== null && ` (${count})`}
            </button>
          )
        })}
      </div>

      <div className="tab-content" role="tabpanel" id="tab-content" aria-labelledby={`tab-${tab}`}>
        <p className="muted">{TABS.find(({ id }) => id === tab)?.hint}</p>
        {tab === 'hidden' ? (
          <>
            {syncError && (
              <div className="status error">
                <div className="status-text">{syncError}</div>
              </div>
            )}
            {hidden.length === 0 && <p className="muted">Nothing is hidden.</p>}
            <ul className="hidden-albums">
              {hidden.map((album) => (
                <li key={albumKey(album)}>
                  <span>
                    {album.artist} - {album.album}
                  </span>
                  <button type="button" className="hide-album" onClick={() => setHidden(album, false)}>
                    Show again
                  </button>
                </li>
              ))}
            </ul>
          </>
        ) : (
          <>
            {tab === 'popular' ? popularControls : scanControls}
            {listLoaded && albumList(tab)}
          </>
        )}
      </div>

      {!scan.inFlight && tab !== 'hidden' && (
        <label className="open-list">
          Open a saved list
          <input type="file" accept=".json,application/json" onChange={handleOpenList} />
        </label>
      )}

      {albums.size > 0 && tab !== 'hidden' && (
        <>
          <label className="whole-albums">
            <input type="checkbox" checked={wholeAlbums} onChange={(event) => setWholeAlbums(event.target.checked)} />
            Download whole albums, not just the missing tracks
          </label>
          {queueError && (
            <div className="status error">
              <div className="status-text">{queueError}</div>
            </div>
          )}
          <button
            type="button"
            className={!canDownload ? 'button-disabled-look' : undefined}
            // When a folder isn't chosen yet, stay clickable regardless
            // of selection so the popup always fires - the "nothing
            // selected" disable only applies once a folder is set and
            // that's the only remaining reason to block the click.
            disabled={queuing || (canDownload && selectedAlbums.length === 0)}
            onClick={handleDownloadSelected}
          >
            {queuing ? 'Queuing...' : `Download selected (${selectedAlbums.length})`}
          </button>
          <button
            type="button"
            className="secondary"
            disabled={selectedAlbums.length === 0}
            onClick={() => saveList(selectedAlbums)}
          >
            Save selected as a list ({selectedAlbums.length})
          </button>
          {hosted && (
            <p className="muted">
              To download on your own computer, save a list here and open it in the version you run there.
            </p>
          )}
        </>
      )}
    </div>
  )
}
