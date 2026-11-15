import { useEffect, useState } from 'react'
import { Spinner } from '@/components/icons.jsx'
import { fetchCandidateView } from '@/utils/interviews.js'
import { roomFor } from '@/utils/candidateRoom.js'
import InterviewRoom from './InterviewRoom.jsx'
import OATest from './OATest.jsx'
import CallRoom from './CallRoom.jsx'

// The candidate link /interview/:id?t= (SOW-13 §3): load the session's
// candidate view once and open the room that fits it. A failed load falls
// back to InterviewRoom, which shows the invalid / expired link screens.
export default function CandidateEntry({ interviewId }) {
  const [room, setRoom] = useState(null)

  useEffect(() => {
    let alive = true
    fetchCandidateView(interviewId)
      .then((view) => alive && setRoom(roomFor(view)))
      .catch(() => alive && setRoom('ai'))
    return () => { alive = false }
  }, [interviewId])

  if (room === null) {
    return (
      <div style={{ display: 'grid', placeItems: 'center', minHeight: '100vh' }}>
        <Spinner size={28} />
      </div>
    )
  }
  if (room === 'oa') return <OATest sessionId={interviewId} />
  if (room === 'call') return <CallRoom sessionId={interviewId} />
  return <InterviewRoom interviewId={interviewId} />
}
