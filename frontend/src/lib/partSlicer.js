// Cuts the recorder's 10 s Blobs into upload parts of exactly `partBytes` (R2 wants every part of a multipart upload
// but the last one the same size); rest() is whatever is left for the last part.
export function partSlicer(partBytes) {
  let held = []
  let size = 0
  return {
    push(blob) {
      held.push(blob)
      size += blob.size
      const parts = []
      while (size >= partBytes) {
        const all = new Blob(held)
        parts.push(all.slice(0, partBytes))
        const left = all.slice(partBytes)
        held = left.size ? [left] : []
        size = left.size
      }
      return parts
    },
    rest() {
      if (!size) return null
      const b = new Blob(held)
      held = []
      size = 0
      return b
    },
    get size() { return size },
  }
}
