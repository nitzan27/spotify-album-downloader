import { useEffect, useRef, useState } from 'react'
import {
  isDirectoryPickerSupported,
  listExistingAlbumFolders,
  pickDownloadFolder,
} from '../downloadFolder'
import { recallFolder, rememberFolder } from '../rememberedFolder'

interface Props {
  onFolderChosen: (folders: Set<string>, folderName: string, dirHandle: FileSystemDirectoryHandle) => void
}

// Renders nothing on browsers without the File System Access API (Firefox,
// Safari) - this feature is simply unavailable there, not broken, so scans
// and downloads proceed exactly as before (zip download, no duplicate-skipping).
export function DownloadFolderPicker({ onFolderChosen }: Props) {
  const [folderName, setFolderName] = useState<string | null>(null)
  const [remembered, setRemembered] = useState<FileSystemDirectoryHandle | null>(null)
  const [error, setError] = useState<string | null>(null)
  // Set as soon as someone picks a folder, so a slow recall can't replace it.
  const chosen = useRef(false)

  const openFolder = async (dirHandle: FileSystemDirectoryHandle) => {
    const folders = await listExistingAlbumFolders(dirHandle)
    chosen.current = true
    setFolderName(dirHandle.name)
    setRemembered(null)
    onFolderChosen(folders, dirHandle.name, dirHandle)
  }

  useEffect(() => {
    if (!isDirectoryPickerSupported()) return
    const recall = async () => {
      const dirHandle = await recallFolder()
      if (!dirHandle || chosen.current) return
      const permission = await dirHandle.queryPermission({ mode: 'readwrite' })
      if (chosen.current) return
      if (permission === 'granted') await openFolder(dirHandle)
      else setRemembered(dirHandle)
    }
    // The folder may be gone or on an unplugged drive: choose one as usual.
    recall().catch(() => undefined)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  if (!isDirectoryPickerSupported()) return null

  const attempt = async (action: () => Promise<void>) => {
    setError(null)
    try {
      await action()
    } catch (err) {
      // The user closing the picker without choosing anything is not an error.
      if ((err as Error).name !== 'AbortError') {
        setError((err as Error).message)
      }
    }
  }

  const handlePick = () =>
    attempt(async () => {
      const dirHandle = await pickDownloadFolder()
      await openFolder(dirHandle)
      await rememberFolder(dirHandle)
    })

  const handleReuse = (dirHandle: FileSystemDirectoryHandle) =>
    attempt(async () => {
      if ((await dirHandle.requestPermission({ mode: 'readwrite' })) === 'granted') await openFolder(dirHandle)
    })

  return (
    <div className="card">
      <h2>Download folder</h2>
      <p className="muted">
        Skips albums you already have, saves downloads straight to disk, and keeps your list of hidden albums.
      </p>
      {remembered && (
        <button type="button" className="secondary-inverted" onClick={() => handleReuse(remembered)}>
          Use "{remembered.name}" again
        </button>
      )}
      <button type="button" className={remembered ? 'secondary' : 'secondary-inverted'} onClick={handlePick}>
        {folderName ? `Change folder (${folderName})` : remembered ? 'Choose another folder' : 'Choose download folder'}
      </button>
      {error && (
        <div className="status error" style={{ marginTop: '0.75rem' }}>
          <div className="status-text">{error}</div>
        </div>
      )}
    </div>
  )
}
