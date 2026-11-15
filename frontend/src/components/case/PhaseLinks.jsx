import { useEffect, useState } from 'react'
import { Icon } from '@/components/icons.jsx'
import { getLinks } from '@/api/caseSetup.js'

// The two links of a phase (SOW-13 B3): the candidate's and, for a phase
// with interviewers, the interviewer link. Loaded from GET /links (fresh
// after an invite or a new time); the overview's copy shows meanwhile.
export default function PhaseLinks({ sessionId, fallback, refreshKey }) {
  const [links, setLinks] = useState(null)

  useEffect(() => {
    let alive = true
    getLinks(sessionId)
      .then((l) => { if (alive) setLinks(l) })
      .catch(() => { /* keep the overview's links */ })
    return () => { alive = false }
  }, [sessionId, refreshKey])

  const shown = links ?? fallback ?? {}
  return (
    <div className="cs-block">
      <h3>Links</h3>
      {!shown.candidate_url && !shown.interviewer_url && (
        <div className="report-muted">The links appear once the invite is sent.</div>
      )}
      {shown.candidate_url && <CopyRow label="Candidate link" url={shown.candidate_url} />}
      {shown.interviewer_url && <CopyRow label="Interviewer link" url={shown.interviewer_url} />}
    </div>
  )
}

function CopyRow({ label, url }) {
  const [copied, setCopied] = useState(false)

  function copy() {
    navigator.clipboard?.writeText(url)
      .then(() => setCopied(true))
      .catch(() => setCopied(false))
  }

  return (
    <div className="cs-link">
      <span className="cs-label">{label}</span>
      <div className="link-row">
        <input className="input" readOnly value={url} aria-label={label} onFocus={(e) => e.target.select()} />
        <button type="button" className="btn btn--ghost btn--sm" onClick={copy}>
          <Icon name={copied ? 'check' : 'copy'} size={15} />
          {copied ? 'Copied' : 'Copy'}
        </button>
        <a className="btn btn--ghost btn--sm" href={url} target="_blank" rel="noreferrer" aria-label={`Open the ${label.toLowerCase()}`}>
          <Icon name="link" size={15} />
        </a>
      </div>
    </div>
  )
}
