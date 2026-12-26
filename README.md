# Spotify album downloader

Finds tracks in your Spotify library that are unavailable in your country, and builds per-album folders of tagged mp3 files.

| Part | What it does |
| --- | --- |
| `sync_missing.py` | Scans your saved albums, liked songs and playlists for tracks unavailable in your market, and writes `sync_queue.json` |
| `album_downloader.py` | Takes an artist and album, reads the tracklist and cover from Spotify (or MusicBrainz), finds matching audio, and tags it |
| `web/` | A small web app for a private group of friends, with both features |

## Setup

You need Python 3.12, [ffmpeg](https://ffmpeg.org/) on your PATH, and an app from the [Spotify developer dashboard](https://developer.spotify.com/dashboard) (the app owner needs Spotify Premium).

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

Create a `.env` file:

```
SPOTIFY_CLIENT_ID=...
SPOTIFY_CLIENT_SECRET=...
SPOTIFY_REDIRECT_URI=http://127.0.0.1:8080/callback
SPOTIFY_WEB_REDIRECT_URI=http://127.0.0.1:8000/callback
```

Register both redirect URIs in the Spotify dashboard. The first is for `sync_missing.py`, the second for the web app. To use only the command line, set `BASE_MUSIC_PATH` at the top of `album_downloader.py` to your music folder.

## Use

**In the browser (Windows):** double-click `start-local.bat`. It also needs [Node.js](https://nodejs.org/), and opens the app at `http://127.0.0.1:8000`.

To download what a scan on a hosted copy found, use **Save selected as a list** there and **Open a saved list** in your own copy. No second scan or Spotify login is needed.

Results are in tabs: your library, more from your artists, and popular albums (this year, last year and all time) that are blocked in your country. You can search them and filter by release year, and the last results are remembered in your browser. A **Top rated** tab does the same for a year's users' chart on Album of the Year or Rate Your Music. These sites block the automatic search, so the tab offers a bookmarks-bar button that sends the chart page you have open. You can also open the chart in your browser, copy the whole page and paste it into the tab. **Hide** removes an album from all of them for good. The list is kept in `hidden-albums.json` in your download folder, so choose the same folder in the hosted copy and your own, and undo it in the **Hidden** tab.

**On the command line:**

```
python sync_missing.py                        # scan, and save the list to sync_queue.json
python album_downloader.py sync_queue.json    # download the missing tracks in the list
python album_downloader.py                    # download one album, by prompt
```

If YouTube asks you to sign in, log in to YouTube in Firefox and add `YOUTUBE_COOKIES_FROM_BROWSER=firefox` to `.env`.

The scan's default market is Israel (`DEFAULT_MARKET` in `sync_missing.py`). To host the web app, see [`web/CLAUDE.md`](web/CLAUDE.md); a hosted copy needs `SITE_PASSWORD`.

## Before you use it

Matching is automatic and can pick the wrong recording, so check the results. Downloading from YouTube without permission is against its terms, and a song being blocked in your country doesn't give you the right to copy it. You are responsible for how you use this.

More detail on how it works: [`CLAUDE.md`](CLAUDE.md).
