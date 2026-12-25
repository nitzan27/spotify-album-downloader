// Remembers the chosen download folder between visits. A folder handle can't go
// in localStorage, only in IndexedDB. The browser still decides whether the
// site may use it again: straight away, or after asking.
const DB_NAME = 'spotify-album-downloader'
const STORE = 'folders'
const KEY = 'download-folder'

function run<T>(mode: IDBTransactionMode, action: (store: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open(DB_NAME, 1)
    open.onupgradeneeded = () => open.result.createObjectStore(STORE)
    open.onerror = () => reject(open.error)
    open.onsuccess = () => {
      const db = open.result
      const transaction = db.transaction(STORE, mode)
      const request = action(transaction.objectStore(STORE))
      transaction.oncomplete = () => {
        db.close()
        resolve(request.result)
      }
      transaction.onabort = () => {
        db.close()
        reject(transaction.error)
      }
    }
  })
}

/** Failing only means the folder has to be chosen again next time. */
export async function rememberFolder(folder: FileSystemDirectoryHandle): Promise<void> {
  await run('readwrite', (store) => store.put(folder, KEY)).catch(() => undefined)
}

export async function recallFolder(): Promise<FileSystemDirectoryHandle | null> {
  return ((await run('readonly', (store) => store.get(KEY)).catch(() => null)) as FileSystemDirectoryHandle) ?? null
}
