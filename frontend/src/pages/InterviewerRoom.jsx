// Placeholder from the SOW-13 foundation; the live slice replaces it.
// Contract: InterviewerJoin (people slice) renders <InterviewerRoom sessionId name />
// once the interviewer typed a name; the room joins LiveKit itself with
// api/interviewer.js joinAsInterviewer(sessionId, name).
export default function InterviewerRoom({ sessionId, name }) {
  return (
    <div className="card" style={{ margin: 48, padding: 24 }} data-id={sessionId}>
      Welcome, {name}. The interviewer room is not available yet.
    </div>
  )
}
