import { useState } from 'react'
import { updateCandidate } from '@/api/caseSetup.js'
import CandidateDuplicateModal from '@/hr/CandidateDuplicateModal.jsx'
import { useCandidateLookup } from '@/hooks/useCandidateLookup.js'
import { candidateChanges, errorText } from '@/utils/caseSetup.js'
import { hasMatches } from '@/utils/candidateLookup.js'

const LANGUAGES = { en: 'English', vi: 'Vietnamese' }

// The candidate on the setup screen (SOW-13 B11): name, email, phone and
// the interview language; "Edit" changes the first three in place. Earlier
// cases of the same person (B1) show as a banner; typing an email / phone
// that matches one opens the warning once per distinct value.
export default function CandidateCard({ caseInfo, onSaved }) {
  const [form, setForm] = useState(null) // null = not editing
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [dismissed, setDismissed] = useState(() => new Set())
  const [reviewing, setReviewing] = useState(false)
  const editing = form !== null
  const lookup = useCandidateLookup(
    editing ? form.email : (caseInfo.candidate_email ?? ''),
    editing ? form.phone : (caseInfo.candidate_phone ?? ''),
    { exclude: caseInfo.id },
  )
  const seenBefore = hasMatches(lookup.result)
  const showDuplicate = seenBefore && (reviewing || (editing && !dismissed.has(lookup.key)))

  function closeDuplicate() {
    setDismissed((d) => new Set(d).add(lookup.key))
    setReviewing(false)
  }

  function startEdit() {
    setForm({
      name: caseInfo.candidate_name ?? '',
      email: caseInfo.candidate_email ?? '',
      phone: caseInfo.candidate_phone ?? '',
    })
    setError(null)
  }

  async function save(e) {
    e.preventDefault()
    const body = candidateChanges(form, caseInfo)
    if ('name' in body && !body.name) {
      setError('The name cannot be empty.')
      return
    }
    if (!Object.keys(body).length) {
      setForm(null)
      return
    }
    setBusy(true)
    setError(null)
    try {
      await updateCandidate(caseInfo.id, body)
      setForm(null)
      onSaved()
    } catch (err) {
      setError(errorText(err, 'Editing the candidate'))
    } finally {
      setBusy(false)
    }
  }

  const field = (key) => ({
    value: form[key],
    onChange: (e) => setForm((f) => ({ ...f, [key]: e.target.value })),
  })

  return (
    <section className="card cs-card cs-candidate">
      <div className="cs-block__head">
        <h2>Candidate</h2>
        {!form && (
          <button type="button" className="btn btn--ghost btn--xs" onClick={startEdit}>Edit</button>
        )}
      </div>

      {form ? (
        <form className="cs-form" onSubmit={save}>
          <label className="cs-label">Name
            <input className="input" required maxLength={255} {...field('name')} />
          </label>
          <label className="cs-label">Email
            <input className="input" type="email" maxLength={255} {...field('email')} />
          </label>
          <label className="cs-label">Phone
            <input className="input" type="tel" maxLength={32} {...field('phone')} />
          </label>
          <div className="cs-actions">
            <button className="btn btn--primary btn--sm" disabled={busy}>{busy ? 'Saving…' : 'Save'}</button>
            <button type="button" className="btn btn--ghost btn--sm" disabled={busy} onClick={() => setForm(null)}>
              Cancel
            </button>
          </div>
        </form>
      ) : (
        <dl className="cs-kv">
          <dt>Name</dt><dd>{caseInfo.candidate_name || '—'}</dd>
          <dt>Email</dt><dd>{caseInfo.candidate_email || '—'}</dd>
          <dt>Phone</dt><dd>{caseInfo.candidate_phone || '—'}</dd>
          <dt>Language</dt><dd>{LANGUAGES[caseInfo.language] ?? caseInfo.language ?? '—'}</dd>
        </dl>
      )}
      {seenBefore && !showDuplicate && (
        <button
          type="button"
          className="btn btn--ghost btn--sm"
          style={lookup.result.flagged ? { color: '#ff6b6b' } : undefined}
          onClick={() => setReviewing(true)}
        >
          {lookup.result.flagged ? 'Flagged for possible cheating before' : 'Interviewed before'} — review
        </button>
      )}
      {error && <div className="cs-error">{error}</div>}
      {showDuplicate && (
        <CandidateDuplicateModal result={lookup.result} onContinue={closeDuplicate} onCancel={closeDuplicate} />
      )}
    </section>
  )
}
