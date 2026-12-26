import { useState } from 'react'
import type { MissingAlbumResult } from '../api'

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

function CheckIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" xmlns="http://www.w3.org/2000/svg">
      <circle cx="8" cy="8" r="8" fill="#1DB954" />
      <path d="M4.5 8.3L6.8 10.6L11.5 5.6" stroke="#000000" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

function AddIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" xmlns="http://www.w3.org/2000/svg">
      <circle cx="8" cy="8" r="7.25" stroke="#B3B3B3" strokeWidth="1.5" />
      <path d="M8 4.75V11.25" stroke="#B3B3B3" strokeWidth="1.5" strokeLinecap="round" />
      <path d="M4.75 8H11.25" stroke="#B3B3B3" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  )
}

// The same shape as AddIcon, in red.
function RemoveIcon() {
  return (
    <svg viewBox="0 0 16 16" fill="none" xmlns="http://www.w3.org/2000/svg">
      <circle cx="8" cy="8" r="7.25" strokeWidth="1.5" />
      <path d="M4.75 8H11.25" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  )
}

interface Props {
  result: MissingAlbumResult
  state: 'available' | 'downloading' | 'downloaded' | 'already downloaded'
  selected: boolean
  onToggle: () => void
  onHide: () => void
}

export function AlbumRow({ result, state, selected, onToggle, onHide }: Props) {
  const locked = state !== 'available'
  return (
    <div className={`result-item${locked ? ' already-downloaded' : ''}`} onClick={locked ? undefined : onToggle}>
      {state === 'downloading' ? (
        <span className="result-check" role="img" aria-label="Downloading">
          <span className="spinner" />
        </span>
      ) : locked ? (
        <span className="result-check" role="img" aria-label="Already downloaded">
          <CheckIcon />
        </span>
      ) : (
        <span
          className={`result-check album-toggle${selected ? ' checked' : ''}`}
          role="checkbox"
          aria-checked={selected}
          aria-label={`${result.artist} - ${result.album}`}
          tabIndex={0}
          onKeyDown={(event) => {
            if (event.key === ' ' || event.key === 'Enter') {
              event.preventDefault()
              onToggle()
            }
          }}
        >
          {selected ? <CheckIcon /> : <AddIcon />}
        </span>
      )}
      <AlbumCover coverUrl={result.cover_url} artist={result.artist} />
      <span className="result-text">
        <div className="result-title">
          {result.album}
          {locked && <span className="muted"> ({state === 'downloading' ? 'downloading...' : state})</span>}
        </div>
        <div className="titles" title={result.missing_titles.join(', ')}>
          {[result.artist, result.year, `${result.missing_titles.length} missing`].filter(Boolean).join(' · ')}
        </div>
      </span>
      <button
        type="button"
        className="remove-album"
        title="Never show this album again"
        aria-label={`Never show ${result.artist} - ${result.album} again`}
        onClick={(event) => {
          event.stopPropagation()
          onHide()
        }}
      >
        <RemoveIcon />
      </button>
    </div>
  )
}
