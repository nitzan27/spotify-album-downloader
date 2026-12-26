"""FastAPI web frontend for album_downloader.download_album().

Run locally with: uvicorn web.app:app --reload --port 8000
Run in production with a single worker (job state is in-process memory):
    uvicorn web.app:app --host 0.0.0.0 --port $PORT --workers 1

Access to the whole site is behind one shared password - see
web/site_access.py.
"""

import asyncio
import mimetypes
import os
from contextlib import asynccontextmanager
from datetime import date
from typing import Optional

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from spotipy.oauth2 import SpotifyOauthError

from web import charts, jobs, sessions
from web.downloader_adapter import process_job, remove_job_files
from web.popular_albums import process_chart_job, process_popular_job
from web.scan_adapter import process_scan_job, resume_scan_job
from web.site_access import IS_DEPLOYED, is_https, require_site_password
from web.spotify_auth import finish_login, get_authenticated_client, start_login

# The React/TS SPA build (web/frontend/, built via `npm run build`) - built
# by hand for local dev, built inside the Dockerfile's Node stage in
# production (Node is also kept in the final runtime image - see the
# Dockerfile - to run the bgutil PO-token sidecar; see /debug/pot-status below).
FRONTEND_DIST = os.path.join(os.path.dirname(__file__), "frontend", "dist")

SESSION_COOKIE_NAME = "sid"

_background_tasks: list[asyncio.Task] = []


def _run_scan_queue_job(job: jobs.Job) -> None:
    workers = {"popular": process_popular_job, "chart": process_chart_job}
    workers.get(job.job_type, process_scan_job)(job)


@asynccontextmanager
async def lifespan(app: FastAPI):
    jobs.set_download_worker(process_job)
    for _ in range(jobs.DOWNLOAD_WORKER_COUNT):
        _background_tasks.append(asyncio.create_task(jobs.download_worker_loop()))
    jobs.set_scan_worker(_run_scan_queue_job)
    for _ in range(jobs.SCAN_WORKER_COUNT):
        _background_tasks.append(asyncio.create_task(jobs.scan_worker_loop()))
    _background_tasks.append(asyncio.create_task(jobs.cleanup_loop(remove_job_files)))
    _background_tasks.append(asyncio.create_task(sessions.cleanup_loop()))

    yield

    for task in _background_tasks:
        task.cancel()


app = FastAPI(lifespan=lifespan)
app.middleware("http")(require_site_password)
# Some Windows registries map .js to text/plain, and browsers refuse to run a
# module script served that way, which leaves a blank page.
mimetypes.add_type("text/javascript", ".js")
app.mount("/assets", StaticFiles(directory=os.path.join(FRONTEND_DIST, "assets")), name="assets")


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/debug/pot-status")
def pot_status():
    """Diagnostic only - reports whether the bgutil PO-token sidecar
    (docker/start.sh, see the Dockerfile's bgutil-build stage) is actually
    reachable. Added because yt-dlp's own logs run with quiet=True/
    no_warnings=True (see album_downloader.py's ydl_opts), which suppresses
    the info/warning lines that would otherwise reveal whether the sidecar
    was even consulted - so a YouTube "Sign in to confirm you're not a bot"
    failure in the logs alone can't distinguish "sidecar down" from "sidecar
    up but YouTube rejected the token anyway." No shell/SSH access to the
    Render container otherwise exists on the free tier to check this directly.
    """
    import json
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen("http://127.0.0.1:4416/ping", timeout=3) as resp:
            ping_result = {"reachable": True, "body": resp.read().decode()}
    except (urllib.error.URLError, OSError) as exc:
        return {"reachable": False, "error": str(exc)}

    # /ping only proves the sidecar process is alive - it says nothing about
    # whether it can actually mint a usable token (that requires its own
    # outbound call to Google's botguard endpoint, which could itself be
    # blocked/failing from Render's network even though the sidecar itself
    # is up). Request one for a real, known-public video id the same way
    # yt-dlp's plugin would, to check that specifically.
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:4416/get_pot",
            data=json.dumps({"content_binding": "dQw4w9WgXcQ"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = json.loads(resp.read().decode())
            token = body.get("poToken")
            return {
                **ping_result,
                "token_generation": "ok" if token else "no token in response",
                "token_preview": (token[:20] + "...") if token else None,
            }
    except urllib.error.HTTPError as exc:
        return {**ping_result, "token_generation": "failed", "error": f"HTTP {exc.code}: {exc.read().decode(errors='replace')}"}
    except (urllib.error.URLError, OSError) as exc:
        return {**ping_result, "token_generation": "failed", "error": str(exc)}


@app.get("/debug/youtube-test")
def youtube_test(video_id: str = "dQw4w9WgXcQ"):
    """Diagnostic only - runs a real extraction attempt (no download, just
    metadata/format resolution) against a given video (default: a famous,
    known-public one) using the exact extractor_args album_downloader.py's
    YouTube source uses, with full verbose logging captured and returned.
    Added because production ydl_opts runs quiet=True/no_warnings=True (so
    real failures never show *why* beyond the final error), and
    /debug/pot-status alone proved the sidecar can mint a token while
    YouTube downloads kept failing anyway - this is for seeing exactly which
    step fails and what yt-dlp says about it, without SSH access to the
    Render container. Pass ?video_id=... to test one of the specific ids
    that actually failed in a real album job's failed_tracks reasons -
    default dQw4w9WgXcQ succeeding doesn't prove every video does; some
    failures turned out to be per-video, not systemic. Applies the same
    cookiefile a real download would (if YOUTUBE_COOKIES_PATH is configured
    and valid) - a prior version of this route omitted it, which meant a
    "still bot-checked" result here couldn't distinguish "PO token alone
    isn't enough" from "cookies would have fixed this but weren't tried."
    """
    import album_downloader as ad
    import yt_dlp

    youtube_source = next(s for s in ad._AUDIO_SOURCES if s["label"] == "YouTube")
    log_lines: list[str] = []

    class _CaptureLogger:
        def debug(self, msg):
            log_lines.append(f"DEBUG: {msg}")

        def info(self, msg):
            log_lines.append(f"INFO: {msg}")

        def warning(self, msg):
            log_lines.append(f"WARNING: {msg}")

        def error(self, msg):
            log_lines.append(f"ERROR: {msg}")

    ydl_opts = {
        "format": "bestaudio/best",
        "simulate": True,
        "quiet": True,
        "no_warnings": False,
        "logger": _CaptureLogger(),
        "extractor_args": youtube_source["extractor_args"],
        "js_runtimes": ad.JS_RUNTIMES,
        **ad.youtube_cookie_opts(),
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
        result = "success"
    except Exception as exc:
        result = f"failed: {exc}"

    return {"video_id": video_id, "result": result, "log": log_lines}


router = APIRouter()


def _get_session(request: Request) -> Optional[sessions.Session]:
    return sessions.get_session(request.cookies.get(SESSION_COOKIE_NAME))


def _set_session_cookie(response: Response, request: Request, session_id: str) -> None:
    response.set_cookie(
        SESSION_COOKIE_NAME,
        session_id,
        httponly=True,
        samesite="lax",
        # Only assert `secure` when actually served over HTTPS (Render's
        # deployed URL) - otherwise local http://127.0.0.1 dev breaks, since
        # browsers won't send a `secure` cookie back over plain HTTP.
        secure=is_https(request),
        max_age=sessions.SESSION_TTL_SECONDS,
    )


class NewJobRequest(BaseModel):
    artist: str
    album: str
    # From a scan result; absent for a manually typed album. See
    # album_downloader.download_album() for what each one does.
    album_ids: Optional[list[str]] = None
    only_titles: Optional[list[str]] = None


@router.get("/")
def index():
    # No caching for the SPA shell itself - every `npm run build` replaces
    # the hashed JS/CSS filenames it references, so a browser-cached copy of
    # an older index.html can point at asset files that no longer exist on
    # disk (a silent 404 on a `type="module"` script = a blank page, since
    # the browser refuses to execute it and nothing else runs). The hashed
    # asset files themselves are safe to cache aggressively - only this
    # shell document needs to always be fetched fresh.
    return FileResponse(os.path.join(FRONTEND_DIST, "index.html"), headers={"Cache-Control": "no-store"})


@router.get("/favicon.png")
def favicon():
    return FileResponse(os.path.join(FRONTEND_DIST, "favicon.png"))


@router.get("/privacy")
def privacy():
    # A static page, not part of the React build - exists mainly to have a
    # URL ready for Spotify's Extension Request form (see web/CLAUDE.md).
    return FileResponse(os.path.join(os.path.dirname(__file__), "privacy.html"))


@router.get("/login")
def login(request: Request):
    session = _get_session(request) or sessions.create_session()
    authorize_url = start_login(session)
    response = RedirectResponse(authorize_url)
    _set_session_cookie(response, request, session.id)
    return response


@router.get("/callback")
def callback(request: Request, code: str = "", state: str = "", error: str = ""):
    session = _get_session(request)
    if session is None:
        raise HTTPException(status_code=400, detail="No active login session; start again at /login.")
    if error:
        raise HTTPException(status_code=400, detail=f"Spotify login was not completed: {error}")
    try:
        finish_login(session, code, state)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SpotifyOauthError as exc:
        # The code<->token exchange itself failed (expired/reused code, a
        # redirect_uri mismatch between /login and this request, bad
        # client secret, etc.) - surface Spotify's actual reason instead of
        # a bare 500, since that's almost always what's actionable here.
        raise HTTPException(status_code=400, detail=f"Spotify token exchange failed: {exc}") from exc
    return RedirectResponse("/")


@router.post("/logout")
def logout(request: Request):
    session = _get_session(request)
    if session is not None:
        session.token_info = None
        session.oauth_state = None
        session.display_name = None
        session.spotify_user_id = None
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE_NAME)
    return response


@router.get("/me")
def me(request: Request):
    session = _get_session(request)
    if session is None or not session.token_info:
        return {"logged_in": False, "display_name": None, "avatar_url": None, "hosted": IS_DEPLOYED}

    if session.display_name is None:
        sp = get_authenticated_client(session)
        try:
            profile = sp.current_user()
            session.display_name = profile.get("display_name") or profile.get("id")
            session.spotify_user_id = profile.get("id")
            images = profile.get("images") or []
            session.avatar_url = images[0]["url"] if images else None
        except Exception:
            pass  # token may be invalid/revoked; still report logged_in based on stored token_info

    return {
        "logged_in": True, "display_name": session.display_name, "avatar_url": session.avatar_url,
        "hosted": IS_DEPLOYED,
    }


class ScanRequest(BaseModel):
    market: str


def _parse_market(payload: ScanRequest) -> str:
    market = payload.market.strip().upper()
    if len(market) != 2 or not market.isalpha():
        raise HTTPException(status_code=400, detail="Market must be a 2-letter country code (e.g. US, IL).")
    return market


@router.post("/scan")
def start_scan(request: Request, payload: ScanRequest):
    session = _get_session(request)
    if session is None or not session.token_info:
        raise HTTPException(status_code=401, detail="Log in with Spotify first.")
    market = _parse_market(payload)
    # Reuse an already in-flight scan for this session+market rather than
    # queuing a duplicate that would just sit blocked behind it (see
    # find_active_scan's docstring) - a page reload during a slow scan
    # reattaches to the same job instead of starting a new one from scratch.
    existing = jobs.find_active_scan(session.id, market)
    if existing is not None:
        return {"job_id": existing.id}
    job = jobs.create_scan_job(session.id, market)
    return {"job_id": job.id}


@router.post("/popular")
def start_popular(payload: ScanRequest):
    market = _parse_market(payload)
    job = jobs.find_active_popular(market) or jobs.create_popular_job(market)
    return {"job_id": job.id}


class ChartRequest(ScanRequest):
    source: str = ""
    year: int = 0
    # A pasted chart: its plain text, and the HTML the clipboard had with it.
    text: str = Field("", max_length=500_000)
    html: str = Field("", max_length=4_000_000)


@router.post("/charts")
def start_chart(payload: ChartRequest):
    market = _parse_market(payload)
    if payload.text.strip() or payload.html:
        albums = charts.parse_chart(payload.text, payload.html)
        if not albums:
            raise HTTPException(
                status_code=400,
                detail='No albums found in that. Copy the whole chart page, or write one "Artist - Album" per line.',
            )
        return {"job_id": jobs.create_chart_job(market, albums=albums).id}
    if payload.source not in charts.SOURCES or not 1900 <= payload.year <= date.today().year:
        raise HTTPException(status_code=400, detail="Choose a chart and a year.")
    return {"job_id": jobs.create_chart_job(market, payload.source, payload.year).id}


@router.post("/scan/{job_id}/resume")
def resume_scan(request: Request, job_id: str):
    session = _get_session(request)
    old_job = jobs.get_job(job_id)
    if old_job is None or old_job.job_type != "scan" or session is None or old_job.session_id != session.id:
        raise HTTPException(status_code=404, detail="Scan job not found.")
    if old_job.status != "rate_limited":
        raise HTTPException(status_code=400, detail="Only a rate-limited scan can be resumed.")
    new_job = resume_scan_job(old_job)
    return {"job_id": new_job.id}


@router.post("/jobs")
def submit_job(payload: NewJobRequest):
    artist = payload.artist.strip()
    album = payload.album.strip()
    if not artist or not album:
        raise HTTPException(status_code=400, detail="Artist and album are required.")
    job = jobs.create_download_job(artist, album, payload.album_ids, payload.only_titles)
    return {"job_id": job.id}


class BatchJobRequest(BaseModel):
    albums: list[NewJobRequest]


@router.post("/jobs/batch")
def submit_jobs_batch(payload: BatchJobRequest):
    if not payload.albums:
        raise HTTPException(status_code=400, detail="No albums provided.")
    # No cap on batch size: jobs.DOWNLOAD_WORKER_COUNT already bounds how many
    # of these actually download concurrently - queuing 300 jobs here just
    # means 299 of them sit in the queue behind the first, not that 300
    # downloads happen at once. A request-size cap here would only reject a
    # big "download selected" from a scan for no real protective reason.
    job_ids = []
    for entry in payload.albums:
        artist = entry.artist.strip()
        album = entry.album.strip()
        if not artist or not album:
            raise HTTPException(status_code=400, detail="Artist and album are required for every entry.")
        job_ids.append(jobs.create_download_job(artist, album, entry.album_ids, entry.only_titles).id)
    return {"job_ids": job_ids}


@router.get("/status/{job_id}")
def job_status(request: Request, job_id: str):
    job = jobs.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    # Lets the frontend know whether a rate_limited job may still auto-requeue
    # itself (keep polling) - see jobs.MAX_AUTO_RETRIES. For a scan, "false"
    # additionally means a manual "Resume scan" click is needed; a download
    # has no such button - once exhausted it self-resolves to "error" instead
    # (see jobs._schedule_auto_retry), so this is informational only there.
    will_auto_retry = job.status == "rate_limited" and job.retry_count < jobs.MAX_AUTO_RETRIES
    if job.job_type == "scan":
        # Scan results are someone's private library contents - unlike anonymous
        # download jobs, only the session that started this scan may read it.
        session = _get_session(request)
        if session is None or job.session_id != session.id:
            raise HTTPException(status_code=404, detail="Job not found.")
        return {
            "status": job.status,
            "progress": job.progress,
            "error": job.error,
            "results": job.results,
            "will_auto_retry": will_auto_retry,
            "succeeded_tracks": job.succeeded_tracks,
            "failed_tracks": job.failed_tracks,
            "total_tracks": job.total_tracks,
            "cookies_stale": job.cookies_stale,
        }
    return {
        "status": job.status,
        "progress": job.progress,
        "error": job.error,
        "results": job.results,  # a popular or chart job's; None for a download
        "will_auto_retry": will_auto_retry,
        "succeeded_tracks": job.succeeded_tracks,
        "failed_tracks": job.failed_tracks,
        "total_tracks": job.total_tracks,
        "cookies_stale": job.cookies_stale,
    }


@router.get("/download/{job_id}")
def download(job_id: str):
    job = jobs.get_job(job_id)
    if job is None or job.status != "done" or not job.zip_path:
        raise HTTPException(status_code=404, detail="No completed download for this job.")
    return FileResponse(
        job.zip_path, filename=os.path.basename(job.zip_path), media_type="application/zip"
    )


app.include_router(router)
