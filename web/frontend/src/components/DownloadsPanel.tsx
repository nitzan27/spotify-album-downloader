import { useEffect, useState } from 'react'
import { getDownloadUrl, getJobStatus, isNetworkError } from '../api'
import type { JobStatusResponse } from '../api'
import { saveZipToFolder } from '../downloadFolder'

export interface TrackedJob {
  id: string
  label: string
  artist: string
  album: string
  // Kept so Retry repeats the same request - see NewJobRequest in api.ts.
  albumIds?: string[]
  onlyTitles?: string[]
  createdAt: number
  // When the server was first seen to be done with it, one way or the other.
  finishedAt?: number
}

type SaveState = 'idle' | 'saving' | 'saved' | 'error'

const POLL_INTERVAL_MS = 2000
// A job waiting its turn has nothing new to say. With hundreds of rows, asking
// about each every 2 seconds is enough to get the browser rate limited.
const QUEUED_POLL_INTERVAL_MS = 20000
// A DNS/network blip (e.g. the machine's connection dropping mid-batch) or a
// dev server restart mid-poll used to surface as an instant, permanent
// "Error: Failed to fetch" on the job row even though the job itself was
// still fine server-side. Retry a few times with backoff before giving up -
// only for a raw fetch()-level failure (isNetworkError), never for a real
// HTTP error response like a 404 (job genuinely gone), which fails as before.
const MAX_POLL_RETRIES = 5
const MAX_POLL_RETRY_DELAY_MS = 15000

// The server's reason is one long line naming every source it tried. Split it
// per source and drop the parts that only repeat the song or name internal ids.
function readableReasons(reason: string): string[] {
  return reason
    .replace(/^Failed to download '.*?': (?=Could not find )/, '')
    .replace(/^Could not find '.*?' on any source - /, '')
    .split(/; (?=(?:SoundCloud|Mail\.ru Music): )/)
    .map((part) => part.replace(/ERROR: \[[^\]]+\] (?:[^\s:]+: )?/, '').replace(/ \(caused by .*$/, ''))
}

function TrackedJobRow({
  job,
  downloadDirHandle,
  onJobDone,
  onJobFinished,
  onJobFailed,
  onRetry,
}: {
  job: TrackedJob
  downloadDirHandle: FileSystemDirectoryHandle | null
  onJobDone: (artist: string, album: string) => void
  onJobFinished: (id: string) => void
  onJobFailed: (artist: string, album: string) => void
  onRetry: (job: TrackedJob) => void
}) {
  const [status, setStatus] = useState<JobStatusResponse | null>(null)
  const [saveState, setSaveState] = useState<SaveState>('idle')
  const [saveError, setSaveError] = useState<string | null>(null)
  const [showSources, setShowSources] = useState(false)
  const [showReasons, setShowReasons] = useState(false)

  // Each row polls itself, keyed only on job.id - appending a new job to the
  // parent's list never disturbs already-running pollers for earlier jobs.
  useEffect(() => {
    let cancelled = false
    let timer: number | undefined

    const poll = async (retriesLeft = MAX_POLL_RETRIES) => {
      try {
        const result = await getJobStatus(job.id)
        if (cancelled) return
        setStatus(result)
        // A rate_limited download auto-requeues itself server-side (see
        // web/jobs.py's MAX_AUTO_RETRIES) and, once exhausted, self-resolves
        // to "error" rather than needing a manual click like a rate_limited
        // scan does - so it's treated the same as queued/running here: just
        // keep polling and showing whatever progress text the backend sends.
        if (result.status === 'queued' || result.status === 'running' || result.status === 'rate_limited') {
          const delay = result.status === 'queued' ? QUEUED_POLL_INTERVAL_MS : POLL_INTERVAL_MS
          timer = window.setTimeout(() => poll(MAX_POLL_RETRIES), delay)
        } else if (result.status === 'done') {
          onJobDone(job.artist, job.album)
          onJobFinished(job.id)
        } else if (result.status === 'error') {
          onJobFailed(job.artist, job.album)
          onJobFinished(job.id)
        }
      } catch (err) {
        if (cancelled) return
        if (isNetworkError(err) && retriesLeft > 0) {
          const attempt = MAX_POLL_RETRIES - retriesLeft
          const delay = Math.min(POLL_INTERVAL_MS * 2 ** attempt, MAX_POLL_RETRY_DELAY_MS)
          timer = window.setTimeout(() => poll(retriesLeft - 1), delay)
          return
        }
        setStatus({ status: 'error', progress: '', error: (err as Error).message })
        onJobFailed(job.artist, job.album)
      }
    }
    poll()

    return () => {
      cancelled = true
      if (timer) window.clearTimeout(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job.id])

  const saveToFolder = async () => {
    if (!downloadDirHandle) return
    setSaveState('saving')
    setSaveError(null)
    try {
      const res = await fetch(getDownloadUrl(job.id))
      if (!res.ok) throw new Error(`Download failed with status ${res.status}`)
      const zipBytes = await res.arrayBuffer()
      await saveZipToFolder(downloadDirHandle, job.artist, job.album, zipBytes)
      setSaveState('saved')
    } catch (err) {
      setSaveState('error')
      setSaveError((err as Error).message)
    }
  }

  // Once a folder is chosen, save automatically as soon as the download
  // finishes - no extra click needed. If the folder is picked *after* the
  // job already finished, this still fires (dependency on downloadDirHandle).
  useEffect(() => {
    if (status?.status === 'done' && downloadDirHandle && saveState === 'idle') {
      saveToFolder()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status?.status, downloadDirHandle])

  const isInFlight =
    !status || status.status === 'queued' || status.status === 'running' || status.status === 'rate_limited'
  // Treat the brief 'idle' render (before the auto-save effect above has had
  // a chance to fire) the same as 'saving' so the row never flashes empty.
  const isSaving = saveState === 'saving' || saveState === 'idle'

  const hasSourceInfo = status?.status === 'done' && !!status.succeeded_tracks && status.succeeded_tracks.length > 0

  const failedTracks = (!isInFlight && status?.failed_tracks) || []

  return (
    <div className="job-block">
      <div className="job-row">
        <span className="job-label">{job.label}</span>
        {status?.status === 'done' && status.cookies_stale && (
          <span className="job-status-error">
            ⚠ YouTube cookies are invalid or expired — re-export needed to keep YouTube downloads working.
          </span>
        )}
        {status?.status === 'done' && status.failed_tracks && status.failed_tracks.length > 0 && (
          <span
            className="job-status-warning"
            title={status.failed_tracks.map((t) => `${t.title}: ${t.reason}`).join('\n')}
          >
            {status.total_tracks
              ? `${status.total_tracks - status.failed_tracks.length}/${status.total_tracks} tracks — missing: `
              : 'Missing: '}
            {status.failed_tracks.map((t) => t.title).join(', ')}
          </span>
        )}
        {isInFlight && (
          <span className="job-status-text muted">
            {status?.progress || 'Queuing...'}
            <span className="spinner" />
          </span>
        )}
        {status?.status === 'error' && (
          <>
            <span className="job-status-error" title={status.error ?? undefined}>
              Error: {status.error}
            </span>
            <button type="button" className="secondary" onClick={() => onRetry(job)}>
              Retry
            </button>
          </>
        )}
        {status?.status === 'done' && !downloadDirHandle && (
          <a className="download" href={getDownloadUrl(job.id)}>
            Download zip
          </a>
        )}
        {status?.status === 'done' && downloadDirHandle && (
          <>
            {isSaving && (
              <span className="job-status-text muted">
                Saving...
                <span className="spinner" />
              </span>
            )}
            {saveState === 'saved' && (
              <span className="result-check" role="img" aria-label="Saved to folder">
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
            )}
            {saveState === 'error' && (
              <>
                <span className="job-status-error" title={saveError ?? undefined}>
                  {saveError}
                </span>
                <button type="button" className="secondary" onClick={saveToFolder}>
                  Retry
                </button>
              </>
            )}
          </>
        )}
        {failedTracks.length > 0 && (
          <button
            type="button"
            className="secondary"
            aria-expanded={showReasons}
            onClick={() => setShowReasons((v) => !v)}
          >
            {showReasons ? 'Hide reasons' : 'Why?'}
          </button>
        )}
        {hasSourceInfo && (
          <button
            type="button"
            className="icon-button"
            aria-label={showSources ? 'Hide download sources' : 'Show download sources'}
            aria-expanded={showSources}
            onClick={() => setShowSources((v) => !v)}
          >
            ⓘ
          </button>
        )}
      </div>
      {showReasons && failedTracks.length > 0 && (
        <ul className="job-sources-panel job-reasons-panel">
          {failedTracks.map((t, i) => (
            <li key={i}>
              <span className="job-sources-title">{t.title}</span>
              {readableReasons(t.reason).map((line) => (
                <span key={line} className="muted">
                  {line}
                </span>
              ))}
            </li>
          ))}
        </ul>
      )}
      {showSources && hasSourceInfo && (
        <ul className="job-sources-panel">
          {status!.succeeded_tracks!.map((t) => (
            <li key={t.title}>
              <span className="job-sources-title">{t.title}</span>
              <span className="job-sources-source">{t.source}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

export function DownloadsPanel({
  jobs,
  downloadDirHandle,
  onJobDone,
  onJobFinished,
  onJobFailed,
  onRetry,
  onClearFinished,
}: {
  onJobFinished: (id: string) => void
  onClearFinished: () => void
  jobs: TrackedJob[]
  downloadDirHandle: FileSystemDirectoryHandle | null
  onJobDone: (artist: string, album: string) => void
  onJobFailed: (artist: string, album: string) => void
  onRetry: (job: TrackedJob) => void
}) {
  if (jobs.length === 0) return null
  return (
    <div className="card">
      <div className="row">
        <h2>Downloads</h2>
        {jobs.some((job) => job.finishedAt) && (
          <button type="button" className="link-button" onClick={onClearFinished}>
            Clear finished
          </button>
        )}
      </div>
      <div className="job-list">
        {jobs.map((job) => (
          <TrackedJobRow
            key={job.id}
            job={job}
            downloadDirHandle={downloadDirHandle}
            onJobDone={onJobDone}
            onJobFinished={onJobFinished}
            onJobFailed={onJobFailed}
            onRetry={onRetry}
          />
        ))}
      </div>
    </div>
  )
}
