# Frontend

React + TypeScript + Vite single-page app for the web version of the album downloader. FastAPI (`web/app.py`) serves the built `dist/` in production.

```
npm install
npm run dev      # dev server on http://127.0.0.1:5173, proxies API routes to :8000
npm run build    # type-check (tsc -b) and bundle into dist/
npm run lint     # oxlint
```

- Run `npm run build` once before starting the backend: it won't start without `dist/assets`.
- `npm run dev` needs the backend on port 8000: `uvicorn web.app:app --reload --port 8000`, from the repo root.
- Open `http://127.0.0.1:5173`, not `localhost`, or Spotify login won't complete.
- `dist/` isn't committed; the Dockerfile builds it on every deploy.

Architecture and component notes are in [`web/CLAUDE.md`](../CLAUDE.md).
