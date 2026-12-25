import type { MissingAlbumResult } from './api'

// Albums the person never wants listed again. Kept in this browser rather than
// on the server, whose disk is wiped by every deploy.
const STORAGE_KEY = 'spotify-album-downloader:hidden-albums'

export type HiddenAlbum = Pick<MissingAlbumResult, 'artist' | 'album'>

/** By name, not Spotify id: one album often has several ids. */
export const hiddenKey = ({ artist, album }: HiddenAlbum) => JSON.stringify([artist.toLowerCase(), album.toLowerCase()])

export function loadHidden(): HiddenAlbum[] {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '[]')
    if (!Array.isArray(stored)) return []
    return stored.filter((entry) => typeof entry?.artist === 'string' && typeof entry?.album === 'string')
  } catch {
    return []
  }
}

export function saveHidden(albums: HiddenAlbum[]) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(albums))
  } catch {
    // Storage is blocked or full: hiding still works until the page is closed.
  }
}
