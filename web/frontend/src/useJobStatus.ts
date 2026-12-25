import { useEffect, useState } from 'react'
import { getJobStatus, isNetworkError } from './api'
import type { JobStatusResponse } from './api'

const POLL_INTERVAL_MS = 2000
const MAX_POLL_RETRIES = 5
const MAX_POLL_RETRY_DELAY_MS = 15000

const STORAGE_PREFIX = 'spotify-album-downloader:results:'

function loadResults(key: string): { status: JobStatusResponse; savedAt: number } | null {
  try {
    const stored = JSON.parse(localStorage.getItem(STORAGE_PREFIX + key) ?? 'null')
    return Array.isArray(stored?.status?.results) ? stored : null
  } catch {
    return null
  }
}

export function forgetResults(key: string) {
  localStorage.removeItem(STORAGE_PREFIX + key)
}

/** Follows a scan or popular-albums job until it finishes, and remembers the
 * results in this browser, so the next visit doesn't have to search again. */
export function useJobStatus(storageKey: string) {
  const [jobId, setJobId] = useState<string | null>(null)
  const [stored] = useState(() => loadResults(storageKey))
  const [status, setStatus] = useState<JobStatusResponse | null>(stored?.status ?? null)
  const [savedAt, setSavedAt] = useState<number | null>(stored?.savedAt ?? null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!jobId) return
    let cancelled = false
    let timer: number | undefined

    const poll = async (retriesLeft = MAX_POLL_RETRIES) => {
      try {
        const result = await getJobStatus(jobId)
        if (cancelled) return
        setStatus(result)
        if (result.status === 'done' && result.results) {
          const now = Date.now()
          setSavedAt(now)
          try {
            localStorage.setItem(STORAGE_PREFIX + storageKey, JSON.stringify({ status: result, savedAt: now }))
          } catch {
            // Storage is blocked or full: the results just aren't remembered.
          }
        }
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
  }, [jobId, storageKey])

  /** Start a job and follow it; `request` is the API call that creates it. */
  const start = async (request: () => Promise<{ job_id: string }>) => {
    // Cleared first, so being handed the same job again still restarts polling.
    setJobId(null)
    setError(null)
    setStatus(null)
    setSavedAt(null)
    try {
      setJobId((await request()).job_id)
    } catch (err) {
      setError((err as Error).message)
    }
  }

  /** Show results that didn't come from a job, such as an opened list. */
  const show = (result: JobStatusResponse) => {
    setJobId(null)
    setError(null)
    setSavedAt(null)
    setStatus(result)
  }

  const inFlight = jobId !== null && !error && (!status || !['done', 'error'].includes(status.status))

  return { status, savedAt, error, setError, inFlight, start, show }
}
