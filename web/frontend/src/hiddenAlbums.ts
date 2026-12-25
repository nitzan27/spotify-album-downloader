import { useCallback, useEffect, useRef, useState } from 'react'
import type { MissingAlbumResult } from './api'

// Albums the person never wants listed again. Kept in two places:
//   - this browser, so they apply right away, before any folder is chosen;
//   - a small file in their download folder, which is what the hosted site and
//     the copy on their own computer have in common.
// Never on the server: its disk is wiped by every deploy, and the list is
// nobody else's business.
const STORAGE_KEY = 'spotify-album-downloader:hidden-albums'
const FILE_NAME = 'hidden-albums.json'

export type HiddenAlbum = Pick<MissingAlbumResult, 'artist' | 'album'>

// Un-hiding is recorded too (`hidden: false`), otherwise merging with the other
// place would bring the album straight back.
interface Entry extends HiddenAlbum {
  hidden: boolean
  changedAt: number
}

/** By name, not Spotify id: one album often has several ids. */
export const albumKey = ({ artist, album }: HiddenAlbum) => JSON.stringify([artist.toLowerCase(), album.toLowerCase()])

/** Throws if `text` isn't a list of albums. */
function parse(text: string): Entry[] {
  const stored: unknown = JSON.parse(text)
  if (!Array.isArray(stored)) throw new Error('Not a list')
  return stored
    .filter((entry) => typeof entry?.artist === 'string' && typeof entry?.album === 'string')
    .map(({ artist, album, hidden, changedAt }) => ({
      artist,
      album,
      // Lists saved before these two existed only held hidden albums.
      hidden: hidden !== false,
      changedAt: typeof changedAt === 'number' ? changedAt : 0,
    }))
}

/** The latest change to each album wins. */
function merge(...lists: Entry[][]): Entry[] {
  const merged = new Map<string, Entry>()
  for (const entry of lists.flat()) {
    const existing = merged.get(albumKey(entry))
    if (!existing || entry.changedAt > existing.changedAt) merged.set(albumKey(entry), entry)
  }
  return [...merged.values()].sort((a, b) => a.artist.localeCompare(b.artist) || a.album.localeCompare(b.album))
}

function loadFromBrowser(): Entry[] {
  try {
    return parse(localStorage.getItem(STORAGE_KEY) ?? '[]')
  } catch {
    return []
  }
}

function saveToBrowser(entries: Entry[]) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(entries))
  } catch {
    // Storage is blocked or full: hiding still works until the page is closed.
  }
}

/** Merge `entries` with the folder's file and update the file if it's behind. */
async function syncWithFolder(folder: FileSystemDirectoryHandle, entries: Entry[]): Promise<Entry[]> {
  let text = ''
  try {
    text = await (await (await folder.getFileHandle(FILE_NAME)).getFile()).text()
  } catch (err) {
    if ((err as Error).name !== 'NotFoundError') throw err
  }
  // A damaged file throws here, before it could be overwritten.
  const merged = merge(text ? parse(text) : [], entries)
  const updated = JSON.stringify(merged, null, 2)
  if (updated !== text && (text || merged.length > 0)) {
    const writable = await (await folder.getFileHandle(FILE_NAME, { create: true })).createWritable()
    await writable.write(updated)
    await writable.close()
  }
  return merged
}

export function useHiddenAlbums(folder: FileSystemDirectoryHandle | null) {
  const [entries, setEntries] = useState<Entry[]>(loadFromBrowser)
  const [syncError, setSyncError] = useState<string | null>(null)
  // One sync at a time, so two quick changes can't overwrite each other's file.
  const queue = useRef(Promise.resolve())

  const sync = useCallback(() => {
    if (!folder) return
    queue.current = queue.current.then(async () => {
      try {
        const synced = await syncWithFolder(folder, loadFromBrowser())
        // Merged again: something may have been hidden while the file was read.
        const latest = merge(loadFromBrowser(), synced)
        saveToBrowser(latest)
        setEntries((current) => merge(current, latest))
        setSyncError(null)
      } catch {
        setSyncError(`Couldn't update ${FILE_NAME} in your download folder, so this list is only saved in this browser.`)
      }
    })
  }, [folder])

  // On choosing a folder, and on coming back to this tab: the other copy may
  // have changed the file meanwhile.
  useEffect(() => {
    sync()
    window.addEventListener('focus', sync)
    return () => window.removeEventListener('focus', sync)
  }, [sync])

  const setHidden = ({ artist, album }: HiddenAlbum, hidden: boolean) => {
    // Starts from what's stored, so a change made in another tab isn't lost.
    const updated = merge(loadFromBrowser(), entries, [{ artist, album, hidden, changedAt: Date.now() }])
    saveToBrowser(updated)
    setEntries(updated)
    sync()
  }

  return { hidden: entries.filter((entry) => entry.hidden), setHidden, syncError }
}
