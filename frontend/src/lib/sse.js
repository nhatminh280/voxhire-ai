// Backoff for the HR live stream: 1 s, 2 s, 4 s ... capped at 30 s.
export function reconnectDelay(attempt) {
  return Math.min(1000 * 2 ** Math.min(attempt, 10), 30000)
}
