import { useEffect, useState } from 'react'
import type { ChangeEvent } from 'react'
import { resumeScan, startChart, startPopular, startScan, submitJobsBatch } from '../api'
import type { MissingAlbumResult } from '../api'
import { albumFolderName } from '../downloadFolder'
import { COUNTRY_CODES } from '../countryCodes'
import { takeSentChart } from '../chartBookmarklet'
import { albumKey, useHiddenAlbums } from '../hiddenAlbums'
import { readList, saveList } from '../savedList'
import { useJobStatus } from '../useJobStatus'
import { AlbumRow } from './AlbumRow'
import { ChartControls } from './ChartControls'
import { JobStatusView } from './JobStatusView'
import type { TrackedJob } from './DownloadsPanel'

type AlbumTab = 'library' | 'artists' | 'popular' | 'chart'
type Tab = AlbumTab | 'hidden'

const TABS: { id: Tab; title: string; hint: string }[] = [
  {
    id: 'library',
    title: 'Your library',
    hint: 'Albums in your saved library and playlists with tracks that are blocked in your market.',
  },
  {
    id: 'artists',
    title: 'Your artists',
    hint: "Blocked albums by the artists you like most that aren't in your library.",
  },
  {
    id: 'popular',
    title: 'Popular',
    hint: 'Blocked albums that people everywhere listen to most: this year, last year and of all time, according to ListenBrainz.',
  },
  {
    id: 'chart',
    title: 'Top rated',
    hint: "Blocked albums from the users' rating charts of Album of the Year and Rate Your Music, best rated first.",
  },
  { id: 'hidden', title: 'Hidden', hint: "Albums you chose to hide. They don't show up in any list." },
]

const tabOf = (result: MissingAlbumResult): AlbumTab =>
  result.chart ? 'chart' : result.popular ? 'popular' : result.suggested ? 'artists' : 'library'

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
  const scan = useJobStatus('scan')
  const popular = useJobStatus('popular')
  const chart = useJobStatus('chart')
  const [query, setQuery] = useState('')
  const [year, setYear] = useState('all')
  const [scanJobId, setScanJobId] = useState<string | null>(null)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [queuing, setQueuing] = useState(false)
  const [queueError, setQueueError] = useState<string | null>(null)
  const [wholeAlbums, setWholeAlbums] = useState(false)
  const { hidden, setHidden, syncError } = useHiddenAlbums(downloadFolder)
  const hiddenKeys = new Set(hidden.map(albumKey))

  // Every list together, each album once, so an album that appears in two tabs
  // is selected, hidden and downloaded as one.
  const albums = new Map<string, MissingAlbumResult>()
  // These two are whole lists of their own, listed in their own order.
  const ranked = { popular: popular.status?.results, chart: chart.status?.results }
  for (const result of [...(scan.status?.results ?? []), ...(ranked.popular ?? []), ...(ranked.chart ?? [])]) {
    const key = albumKey(result)
    if (hiddenKeys.has(key)) continue
    // Results saved by an earlier version have no year: take it from a list that does.
    const first = albums.get(key)
    if (!first) albums.set(key, result)
    else if (!first.year && result.year) albums.set(key, { ...first, year: result.year })
  }

  const inTab = (id: AlbumTab) => {
    const own = [...albums.values()].filter((result) => tabOf(result) === id)
    // Popular and Top rated list everything in them, including what a scan also
    // found, and keep the order the results arrive in: best first.
    if (id === 'popular' || id === 'chart') {
      const keys = new Set([...(ranked[id] ?? []), ...own].map(albumKey))
      return [...keys].flatMap((key) => albums.get(key) ?? [])
    }
    return own.sort((a, b) => a.artist.localeCompare(b.artist) || a.album.localeCompare(b.album))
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

  // Albums already in the download folder are only counted, not listed.
  const visibleIn = (id: AlbumTab) => inTab(id).filter((result) => stateOf(result) !== 'already downloaded')

  const thisYear = new Date().getFullYear()
  const yearFilters = [
    { id: 'all', title: 'Any year', matches: () => true },
    { id: 'new', title: `${thisYear}`, matches: (y: number) => y === thisYear },
    { id: 'last', title: `${thisYear - 1}`, matches: (y: number) => y === thisYear - 1 },
    { id: 'older', title: 'Older', matches: (y: number) => y < thisYear - 1 },
  ]
  const matchesFilters = (result: MissingAlbumResult, byYear: boolean) =>
    `${result.artist} ${result.album}`.toLowerCase().includes(query.trim().toLowerCase()) &&
    (!byYear || year === 'all' || yearFilters.find(({ id }) => id === year)!.matches(Number(result.year) || NaN))

  const select = (results: MissingAlbumResult[]) =>
    setSelected((prev) => new Set([...prev, ...results.filter((r) => stateOf(r) === 'available').map(albumKey)]))

  const deselect = (results: MissingAlbumResult[]) => {
    const keys = new Set(results.map(albumKey))
    setSelected((prev) => new Set([...prev].filter((key) => !keys.has(key))))
  }

  // A chart sent by the bookmarks-bar button, on arrival or while the page is open.
  useEffect(() => {
    const searchSentChart = () => {
      const html = takeSentChart()
      if (!html) return
      setTab('chart')
      chart.start(() => startChart({ market, html }))
    }
    searchSentChart()
    window.addEventListener('hashchange', searchSentChart)
    return () => window.removeEventListener('hashchange', searchSentChart)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [market])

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

  const albumList = (id: AlbumTab) => {
    const all = visibleIn(id)
    const owned = inTab(id).length - all.length
    const hasYears = all.some((result) => result.year)
    const results = all.filter((result) => matchesFilters(result, hasYears))
    return (
      <>
        {all.length > 0 && (
          <>
            <input
              type="search"
              aria-label="Search this list"
              placeholder="Search by artist or album"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
            {hasYears && (
              <div className="tabs years" role="group" aria-label="Release year">
                {yearFilters.map((filter) => (
                  <button key={filter.id} type="button" aria-pressed={year === filter.id} onClick={() => setYear(filter.id)}>
                    {filter.title}
                  </button>
                ))}
              </div>
            )}
          </>
        )}
        {results.length === 0 ? (
          <p className="muted">Nothing to show here.</p>
        ) : (
          <>
            <div className="row">
              <span className="result-count">{results.length} album(s)</span>
              <span>
                <button type="button" className="link-button" onClick={() => select(results)}>
                  Select all
                </button>
                <button type="button" className="link-button" onClick={() => deselect(results)}>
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
        )}
        {owned > 0 && <p className="muted">{owned} album(s) already in your folder are left out.</p>}
      </>
    )
  }

  /** The button that fills a tab, and how its search is going. */
  const controls = (job: typeof scan, label: string, onStart: () => void, canStart: boolean) => (
    <>
      {job.error && (
        <div className="status error">
          <div className="status-text">{job.error}</div>
        </div>
      )}
      {job.status && job.status.status !== 'done' && (
        <JobStatusView status={job.status.status} progress={job.status.progress} error={job.status.error} />
      )}
      {!job.inFlight && canStart && !job.status?.results && (
        <button type="button" onClick={onStart}>
          {label}
        </button>
      )}
      {job.status?.status === 'done' && (
        <p className="muted">
          {job.status.progress}
          {job.savedAt && ` Searched ${new Date(job.savedAt).toLocaleDateString()}.`}{' '}
          {!job.inFlight && canStart && job.status.results && (
            <button type="button" className="link-button" onClick={onStart}>
              Search again
            </button>
          )}
        </p>
      )}
    </>
  )

  const scanControls = (
    <>
      {controls(scan, 'Find my blocked albums', () => followScan(() => startScan({ market })), loggedIn)}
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
      {!loggedIn && !scan.status?.results && (
        <p className="muted">Connect Spotify above to search your library. Popular albums work without it.</p>
      )}
    </>
  )

  const popularControls = controls(popular, 'Find popular blocked albums', () => popular.start(() => startPopular({ market })), true)

  /** Whether there is a list to show in a tab yet. */
  const isLoaded = (id: AlbumTab) =>
    // A scan's albums can also be popular, but that isn't the popular search.
    id === 'popular' || id === 'chart' ? Boolean(ranked[id]) || inTab(id).length > 0 : Boolean(scan.status?.results)

  const countOf = (id: Tab) => {
    if (id === 'hidden') return hidden.length
    return isLoaded(id) ? visibleIn(id).length : null
  }

  return (
    <div className="card">
      <div className="row panel-head">
        <h2>Blocked albums</h2>
        <label className="market">
          Blocked in
          <select value={market} onChange={(event) => setMarket(event.target.value)}>
            {COUNTRY_CODES.map(({ code, name }) => (
              <option key={code} value={code}>
                {name}
              </option>
            ))}
          </select>
        </label>
      </div>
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
            {tab === 'popular' ? (
              popularControls
            ) : tab === 'chart' ? (
              <ChartControls market={market} job={chart} />
            ) : (
              scanControls
            )}
            {isLoaded(tab) && albumList(tab)}
          </>
        )}
      </div>

      {tab !== 'hidden' && selectedAlbums.length > 0 && (
        <div className="download-bar">
          {queueError && (
            <div className="status error">
              <div className="status-text">{queueError}</div>
            </div>
          )}
          <label className="whole-albums">
            <input type="checkbox" checked={wholeAlbums} onChange={(event) => setWholeAlbums(event.target.checked)} />
            Whole albums, not just the missing tracks
          </label>
          <div className="download-actions">
            <button
              type="button"
              className={!canDownload ? 'button-disabled-look' : undefined}
              disabled={queuing}
              onClick={handleDownloadSelected}
            >
              {queuing ? 'Queuing...' : `Download ${selectedAlbums.length} album(s)`}
            </button>
            <button type="button" className="secondary" onClick={() => saveList(selectedAlbums)}>
              Save as a list
            </button>
          </div>
          {hosted && (
            <p className="muted">
              To download on your own computer, save a list here and open it in the version you run there.
            </p>
          )}
        </div>
      )}

      {!scan.inFlight && tab !== 'hidden' && (
        <label className="open-list">
          Open a saved list
          <input type="file" accept=".json,application/json" onChange={handleOpenList} />
        </label>
      )}
    </div>
  )
}
