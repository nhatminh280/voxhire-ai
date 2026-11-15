import { useEffect, useState } from 'react'
import { lookupCandidate } from '@/api/people.js'
import { lookupKey, queryOfKey } from '@/utils/candidateLookup.js'

export const LOOKUP_DELAY_MS = 500

// Earlier cases of the person with this email / phone (SOW-13 B1), looked
// up `delay` ms after the last change. Empty or half-typed input is never
// sent. Returns {key, result, error, loading}: `key` names the normalised
// pair the answer belongs to (null when there is nothing to look up), so a
// caller can act once per distinct email / phone.
export function useCandidateLookup(email, phone, { exclude = null, delay = LOOKUP_DELAY_MS } = {}) {
  const key = lookupKey(email, phone)
  const asked = key ? JSON.stringify([key, exclude]) : null
  const [answer, setAnswer] = useState({ asked: null, result: null, error: null })

  useEffect(() => {
    if (!asked) return undefined
    let alive = true
    const timer = setTimeout(() => {
      const [pair, leaveOut] = JSON.parse(asked)
      lookupCandidate({ ...queryOfKey(pair), exclude: leaveOut })
        .then((result) => { if (alive) setAnswer({ asked, result, error: null }) })
        .catch((err) => { if (alive) setAnswer({ asked, result: null, error: err.message }) })
    }, delay)
    return () => {
      alive = false
      clearTimeout(timer)
    }
  }, [asked, delay])

  // A stale answer (another pair, or none yet) is never shown.
  const fresh = asked !== null && answer.asked === asked
  return {
    key,
    result: fresh ? answer.result : null,
    error: fresh ? answer.error : null,
    loading: asked !== null && !fresh,
  }
}
