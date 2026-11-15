import { useParams } from 'react-router-dom'

// Placeholder from the SOW-13 foundation; the hr-ui slice replaces it with
// the final report over all three phases (B10).
export default function FinalReport() {
  const { id } = useParams()
  return (
    <div className="card" style={{ margin: 48, padding: 24 }} data-id={id}>
      The final report is not available yet.
    </div>
  )
}
