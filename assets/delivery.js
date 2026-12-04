/* The small checkpoint is synchronous so it survives an interrupted request.
   Selected JPEGs are retained separately in the WebView's IndexedDB. */
function deliveryStorage(userId) {
  const key = "wooster-delivery-v2-" + userId;
  let database;

  function openDatabase() {
    if (!database) {
      database = new Promise((resolve, reject) => {
        const request = indexedDB.open("wooster-delivery", 1);
        request.onupgradeneeded = () => request.result.createObjectStore("frames");
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
    }
    return database;
  }

  async function frames(operation, id, value) {
    const db = await openDatabase();
    const transaction = db.transaction("frames", operation === "get" ? "readonly" : "readwrite");
    const store = transaction.objectStore("frames");
    const record = operation === "put" ? store.put(value, id) : store[operation](id);
    return new Promise((resolve, reject) => {
      transaction.oncomplete = () => resolve(record.result);
      transaction.onabort = transaction.onerror = () => reject(transaction.error);
    });
  }

  return {
    load() {
      try {
        const checkpoint = JSON.parse(localStorage.getItem(key));
        if (checkpoint && Date.now() - checkpoint.updated < 24 * 3600000) return checkpoint;
        if (checkpoint) this.remove(checkpoint.id);
      } catch {}
      return undefined;
    },
    save(transfer) {
      try { localStorage.setItem(key, JSON.stringify({...transfer, updated: Date.now()})); } catch {}
    },
    async saveFrames(transfer, blobs) {
      try { await frames("put", transfer.id, blobs); } catch {}
    },
    async loadFrames(id) {
      try { return await frames("get", id); } catch { return undefined; }
    },
    remove(id) {
      try { localStorage.removeItem(key); } catch {}
      frames("delete", id).catch(() => {});
    },
  };
}
