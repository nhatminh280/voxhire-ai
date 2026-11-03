import { useState } from 'react'
import { Icon } from './icons.jsx'
import { fmtScheduled } from '../utils/interviews.js'

// A freshly scheduled meeting link: copy row + slot-live status. Extracted
// from the create page (P9) so the plan-review page's approve result shares
// the exact same reveal. `record` = { candidateName, meetingLink,
// scheduledAt (ISO string or Date) | null, scheduledLabel, role, seniority }.
function isNowSlot(value) {
  const diff = new Date(value) - Date.now()
  // Live only after the scheduled time has arrived (plus 18 min window).
  // A 2-min lead gives the browser time to render before the clock ticks over.
  return diff >= -18 * 60 * 1000 && diff <= 2 * 60 * 1000
}

export default function LinkBox({ record }) {
  const [copied, setCopied] = useState(false)

  function copyLink() {
    if (!record?.meetingLink) return
    navigator.clipboard?.writeText(record.meetingLink)
    setCopied(true)
  }

  const slot = record.scheduledAt || record.scheduledLabel
  const linkIsLive = slot && isNowSlot(slot)

  return (
    <div className="link-box">
      <div className="link-box__top">
        <Icon name="check" size={16} /> Interview ready for{' '}
        {record.candidateName}
      </div>

      <div className="link-row">
        <input className="input" readOnly value={record.meetingLink} />
        <button
          type="button"
          className="btn btn--ghost btn--sm"
          onClick={copyLink}
        >
          <Icon name={copied ? 'check' : 'copy'} size={15} />
          {copied ? 'Copied' : 'Copy'}
        </button>
      </div>

      {/* Slot status */}
      {record.scheduledAt ? (
        <div style={{ marginTop: 12 }}>
          {linkIsLive ? (
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, color: 'var(--on-tint)', fontWeight: 600, fontSize: 13 }}>
              <span className="dot" />
              Link is live — candidate can join now
            </div>
          ) : (
            <div style={{ fontSize: 13, color: 'var(--muted)' }}>
              <Icon name="clock" size={13} style={{ verticalAlign: 'middle', marginRight: 5 }} />
              Link opens{' '}
              <b style={{ color: 'var(--ink)' }}>
                {fmtScheduled(record.scheduledAt)}
              </b>
              <div style={{ marginTop: 4, fontSize: 12, color: 'var(--muted)' }}>
                Expires 15 min after start. Share with the candidate — it unlocks at the scheduled time.
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="meta-row">
          <span>
            <Icon name="clock" size={13} /> Scheduled
          </span>
          <b>{record.scheduledLabel}</b>
        </div>
      )}

      <div className="meta-row" style={{ marginTop: 8 }}>
        <span>Role</span>
        <b>
          {record.role}
          {record.seniority ? ` · ${record.seniority}` : ''}
        </b>
      </div>
    </div>
  )
}
