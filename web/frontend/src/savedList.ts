import type { MissingAlbumResult } from './api'

// The same format sync_missing.py writes and album_downloader.py reads, so a
// saved list also works with the command-line tools.
const FILE_NAME = 'sync_queue.json'

export function saveList(albums: MissingAlbumResult[]) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(albums, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = FILE_NAME
  link.click()
  URL.revokeObjectURL(url)
}

const isStringList = (value: unknown): value is string[] =>
  Array.isArray(value) && value.every((item) => typeof item === 'string')

/** Read a saved list back. Throws a message fit to show if it isn't one. */
export async function readList(file: File): Promise<MissingAlbumResult[]> {
  let entries: unknown
  try {
    entries = JSON.parse(await file.text())
  } catch {
    entries = null
  }
  if (!Array.isArray(entries) || entries.length === 0) {
    throw new Error(`"${file.name}" isn't a saved list of albums.`)
  }
  return entries.map((entry) => {
    const { artist, album, missing_titles, album_ids, cover_url, year, suggested, popular, chart } = entry ?? {}
    if (typeof artist !== 'string' || typeof album !== 'string' || !isStringList(missing_titles)) {
      throw new Error(`"${file.name}" isn't a saved list of albums.`)
    }
    return {
      artist,
      album,
      missing_titles,
      album_ids: isStringList(album_ids) ? album_ids : [],
      cover_url: typeof cover_url === 'string' && cover_url.startsWith('https://') ? cover_url : null,
      year: typeof year === 'string' ? year : null,
      suggested: suggested === true,
      popular: popular === true,
      chart: chart === true,
    }
  })
}
