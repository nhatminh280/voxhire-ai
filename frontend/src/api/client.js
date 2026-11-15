// fetch() with retry + backoff for calls that are safe to repeat (SOW-08, F1.2).
//
// Same signature as fetch(url, init). Retried on a network error or a
// transient status (408/425/429/5xx), with backoff:
//   - GET / HEAD / PUT / DELETE (idempotent by HTTP), or
//   - any call given `eventId`: it is sent as `X-Event-Id` so the server
//     can drop a repeat (the backend dedupes from task 3.13).
// Other POSTs are sent once, as before. `retry: false` turns it off.

export const RETRY_DELAYS_MS = [500, 1000, 2000]
const RETRYABLE_STATUS = new Set([408, 425, 429, 500, 502, 503, 504])
const IDEMPOTENT_METHODS = new Set(['GET', 'HEAD', 'PUT', 'DELETE'])

export function newEventId() {
  return globalThis.crypto.randomUUID()
}

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

export async function apiFetch(url, init = {}) {
  const {
    eventId,
    retry,
    delays = RETRY_DELAYS_MS,
    fetchImpl = globalThis.fetch,
    sleep = wait,
    ...request
  } = init
  const method = (request.method || 'GET').toUpperCase()
  const shouldRetry = retry ?? (IDEMPOTENT_METHODS.has(method) || Boolean(eventId))
  if (eventId) request.headers = { ...(request.headers || {}), 'X-Event-Id': eventId }

  for (let attempt = 0; ; attempt += 1) {
    const last = !shouldRetry || attempt >= delays.length
    try {
      const res = await fetchImpl(url, request)
      if (last || !RETRYABLE_STATUS.has(res.status)) return res
    } catch (err) {
      if (last) throw err
    }
    await sleep(delays[attempt])
  }
}
