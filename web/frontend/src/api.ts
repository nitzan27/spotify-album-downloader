export interface MeResponse {
  logged_in: boolean;
  display_name: string | null;
  avatar_url: string | null;
  // True on the deployed site, false when run on the friend's own computer.
  hosted?: boolean;
}

export interface ScanRequest {
  market: string;
}

export interface ScanJobResponse {
  job_id: string;
}

export interface NewJobRequest {
  artist: string;
  album: string;
  // From a scan result: exactly which album(s) to fetch, and which of their
  // tracks. Without only_titles the whole album is downloaded.
  album_ids?: string[];
  only_titles?: string[];
}

export interface BatchJobRequest {
  albums: NewJobRequest[];
}

export interface BatchJobResponse {
  job_ids: string[];
}

export interface MissingAlbumResult {
  artist: string;
  album: string;
  missing_titles: string[];
  album_ids: string[];
  // Spotify's own cover art URL, straight from the album's `images[0]`.
  // Null for albums whose scan-cache entry predates this field (cache
  // entries aren't retroactively backfilled - see sync_missing.py's
  // _album_meta()) or for a genuinely missing/empty `images` array.
  cover_url: string | null;
  // Release year, when Spotify gave one.
  year?: string | null;
  // True for an album that isn't in the library: one by an artist the friend
  // likes a lot, blocked in their market (see web/artist_suggestions.py).
  suggested?: boolean;
  // True for one that is popular in general (see web/popular_albums.py).
  popular?: boolean;
  // True for one from a ratings chart (see web/charts.py).
  chart?: boolean;
}

export interface SucceededTrack {
  title: string;
  source: string; // e.g. "SoundCloud", "YouTube", "Mail.ru Music"
}

export interface FailedTrack {
  title: string;
  reason: string;
}

export interface JobStatusResponse {
  status: "queued" | "running" | "done" | "error" | "rate_limited";
  progress: string;
  error: string | null;
  results?: MissingAlbumResult[] | null; // Only for completed scan, popular and chart jobs
  // True while the backend may still auto-requeue this same job id (see
  // jobs.MAX_AUTO_RETRIES) - for a scan, false means a rate_limited job
  // needs an explicit "Resume scan" click; a download has no such button and
  // self-resolves to "error" once retries are exhausted, so this is
  // informational only there (the frontend just keeps polling regardless).
  will_auto_retry?: boolean;
  // Download jobs only: populated once status is "done", one entry per
  // track that succeeded, naming which source it came from. Always [] for
  // scan jobs.
  succeeded_tracks?: SucceededTrack[];
  // Download jobs only: tracks that couldn't be found on any source, and why.
  // A "done" job still delivers a zip of whatever succeeded; an "error" job
  // lists every track here if they all failed. Always [] for scan jobs.
  failed_tracks?: FailedTrack[];
  // Download jobs only: total tracks attempted; null for scan jobs.
  total_tracks?: number | null;
  // Download jobs only: true when a YouTube cookies.txt is configured
  // server-side but still hit the bot-check anyway - a signal the exported
  // session has gone stale and needs re-exporting, not just an ordinary
  // per-track failure. Always false for scan jobs.
  cookies_stale?: boolean;
}

/**
 * True for a raw browser fetch failure (DNS blip, dropped connection, dev
 * server restart mid-request) - fetch() rejects with a TypeError in that
 * case, distinct from the plain Error thrown below for a real HTTP error
 * response (e.g. 404 job-not-found). Callers use this to decide whether a
 * failed poll is worth retrying or is a genuine terminal state.
 */
export function isNetworkError(err: unknown): boolean {
  return err instanceof TypeError
}

/**
 * Helper to ensure we process API errors uniformly
 */
async function handleResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      errorData.detail || `Request failed with status ${response.status}`,
    );
  }
  return response.json() as Promise<T>;
}

/**
 * GET /me - Check current Spotify login status
 */
export async function getMe(): Promise<MeResponse> {
  const res = await fetch("/me");
  return handleResponse<MeResponse>(res);
}

/**
 * POST /logout - Clear session and Spotify tokens
 */
export async function logout(): Promise<void> {
  const res = await fetch("/logout", {
    method: "POST",
  });
  if (!res.ok) {
    throw new Error("Logout failed");
  }
}

/**
 * POST /scan - Trigger a library region-lock scan for a given country market
 */
export async function startScan(
  payload: ScanRequest,
): Promise<ScanJobResponse> {
  const res = await fetch("/scan", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return handleResponse<ScanJobResponse>(res);
}

/**
 * POST /popular - Look for popular albums blocked in a market. Needs no Spotify login.
 */
export async function startPopular(
  payload: ScanRequest,
): Promise<ScanJobResponse> {
  const res = await fetch("/popular", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return handleResponse<ScanJobResponse>(res);
}

export type ChartSource = "aoty" | "rym";

/**
 * POST /charts - Look for blocked albums in a ratings chart, either fetched
 * (source and year) or pasted (text and html). Needs no Spotify login.
 */
export async function startChart(payload: {
  market: string;
  source?: ChartSource;
  year?: number;
  text?: string;
  html?: string;
}): Promise<ScanJobResponse> {
  const res = await fetch("/charts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return handleResponse<ScanJobResponse>(res);
}

/**
 * POST /scan/{job_id}/resume - Resume a rate-limited scan job
 */
export async function resumeScan(jobId: string): Promise<ScanJobResponse> {
  const res = await fetch(`/scan/${jobId}/resume`, {
    method: "POST",
  });
  return handleResponse<ScanJobResponse>(res);
}

/**
 * POST /jobs - Submit a single manual download request
 */
export async function submitJob(
  payload: NewJobRequest,
): Promise<ScanJobResponse> {
  const res = await fetch("/jobs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return handleResponse<ScanJobResponse>(res);
}

/**
 * POST /jobs/batch - Submit multiple download jobs at once (e.g. from scan results)
 */
export async function submitJobsBatch(
  payload: BatchJobRequest,
): Promise<BatchJobResponse> {
  const res = await fetch("/jobs/batch", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return handleResponse<BatchJobResponse>(res);
}

/**
 * GET /status/{job_id} - Track progress/results of a download or scan job
 */
export async function getJobStatus(jobId: string): Promise<JobStatusResponse> {
  const res = await fetch(`/status/${jobId}`);
  // The host or its proxy briefly refusing is worth another try, like a
  // dropped connection (see isNetworkError).
  if ([429, 502, 503, 504].includes(res.status)) {
    throw new TypeError("The site is busy. Try again in a minute.");
  }
  return handleResponse<JobStatusResponse>(res);
}

/**
 * Returns the download URL for a completed download job.
 * The UI can simply assign this to a window.location or an <a> download link.
 */
export function getDownloadUrl(jobId: string): string {
  return `/download/${jobId}`;
}
