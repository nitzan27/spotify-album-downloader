import { useState } from 'react'
import type { ClipboardEvent } from 'react'
import { startChart } from '../api'
import { chartBookmarklet } from '../chartBookmarklet'
import type { ChartSource } from '../api'
import type { useJobStatus } from '../useJobStatus'
import { JobStatusView } from './JobStatusView'

const SOURCES: Record<ChartSource, { name: string; url: (year: number) => string }> = {
  aoty: { name: 'Album of the Year', url: (year) => `https://www.albumoftheyear.org/ratings/user-highest-rated/${year}/` },
  rym: { name: 'Rate Your Music', url: (year) => `https://rateyourmusic.com/charts/top/album/${year}/` },
}

const THIS_YEAR = new Date().getFullYear()
const YEARS = Array.from({ length: THIS_YEAR - 1959 }, (_, i) => THIS_YEAR - i)

interface Props {
  market: string
  job: ReturnType<typeof useJobStatus>
}

/** Choosing a ratings chart to search, or pasting one. */
export function ChartControls({ market, job }: Props) {
  const [source, setSource] = useState<ChartSource>('aoty')
  const [year, setYear] = useState(THIS_YEAR)
  const [text, setText] = useState('')
  // What the clipboard had besides the text: a copied page's links say which
  // words are the artist and which the album.
  const [html, setHtml] = useState('')

  const handlePaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    const pasted = event.clipboardData.getData('text/html')
    // Only a paste that fills the box: anything else is editing.
    const replacesAll = event.currentTarget.selectionEnd - event.currentTarget.selectionStart === text.length
    setHtml(replacesAll ? pasted : '')
  }

  return (
    <>
      <div className="chart-picker">
        <select aria-label="Chart" value={source} onChange={(event) => setSource(event.target.value as ChartSource)}>
          {Object.entries(SOURCES).map(([id, { name }]) => (
            <option key={id} value={id}>
              {name}
            </option>
          ))}
        </select>
        <select aria-label="Year" value={year} onChange={(event) => setYear(Number(event.target.value))}>
          {YEARS.map((y) => (
            <option key={y} value={y}>
              {y}
            </option>
          ))}
        </select>
        <button type="button" disabled={job.inFlight} onClick={() => job.start(() => startChart({ market, source, year }))}>
          Find blocked albums
        </button>
      </div>

      <p className="muted">
        Both sites block the automatic search. One click works instead: drag this button to your bookmarks bar once
        (Ctrl+Shift+B shows the bar),{' '}
        {/* Set through the DOM: React refuses javascript: links. */}
        <a
          className="bookmarklet"
          ref={(link) => link?.setAttribute('href', chartBookmarklet(window.location.origin))}
          onClick={(event) => event.preventDefault()}
        >
          Send chart to Fuck Clairo
        </a>
        . Then open{' '}
        <a href={SOURCES[source].url(year)} target="_blank" rel="noreferrer">
          the {year} chart on {SOURCES[source].name}
        </a>{' '}
        and click it there.
      </p>

      <details className="chart-paste">
        <summary>Paste a chart instead</summary>
        <p className="muted">
          Open{' '}
          <a href={SOURCES[source].url(year)} target="_blank" rel="noreferrer">
            the {year} chart on {SOURCES[source].name}
          </a>
          , press Ctrl+A and Ctrl+C there, and paste here. Lines like "Artist - Album" work too.
        </p>
        <textarea
          aria-label="Pasted chart"
          rows={4}
          value={text}
          onPaste={handlePaste}
          onChange={(event) => {
            setText(event.target.value)
            // A paste fires first, so only typing clears what it captured.
            if (!(event.nativeEvent as InputEvent).inputType?.startsWith('insertFromPaste')) setHtml('')
          }}
        />
        <button
          type="button"
          className="secondary"
          disabled={job.inFlight || !text.trim()}
          onClick={() => job.start(() => startChart({ market, text, html }))}
        >
          Search this list
        </button>
      </details>

      {job.error && (
        <div className="status error">
          <div className="status-text">{job.error}</div>
        </div>
      )}
      {job.status && job.status.status !== 'done' && (
        <JobStatusView status={job.status.status} progress={job.status.progress} error={job.status.error} />
      )}
      {job.status?.status === 'done' && (
        <p className="muted">
          {job.status.progress}
          {job.savedAt && ` Searched ${new Date(job.savedAt).toLocaleDateString()}.`}
        </p>
      )}
    </>
  )
}
