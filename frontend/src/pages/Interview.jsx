import { useRef, useState } from 'react'
import { Icon, Spinner } from '../components/icons.jsx'
import { ReasoningStream } from '../components/ReasoningStream.jsx'
import SchedulerModal from '../components/SchedulerModal.jsx'
import LinkBox from '../components/LinkBox.jsx'
import InterviewChecklist from '../components/InterviewChecklist.jsx'
import { EMPTY } from '../constants/interview.js'
import { createDraft } from '../utils/interviews.js'

export default function Interview({ onCreate }) {
  const [form, setForm] = useState(EMPTY)
  const [created, setCreated] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)
  const [showScheduler, setShowScheduler] = useState(false)
  const fileRef = useRef(null)
  // The link is revealed only once BOTH the API result is in AND the mock
  // reasoning flow has finished narrating (the API call is usually faster than
  // the animation). Whichever finishes last triggers the reveal. Refs, not
  // state, so the two async completion points coordinate without an effect.
  const recordRef = useRef(null)
  const reasoningDoneRef = useRef(false)

  const set = (key) => (e) => setForm((f) => ({ ...f, [key]: e.target.value }))
  const valid = form.candidateName.trim() && form.email.trim() && form.role.trim() && form.jd.trim() && form.cvFile

  function reveal(record) {
    setCreated(record)
    setForm(EMPTY)
    if (fileRef.current) fileRef.current.value = ''
    setLoading(false)
    recordRef.current = null
    reasoningDoneRef.current = false
  }

  function handleReasoningComplete() {
    reasoningDoneRef.current = true
    if (recordRef.current) reveal(recordRef.current)
  }

  async function submitWithSlot(scheduledAt) {
    setShowScheduler(false)
    setError(null)
    recordRef.current = null
    reasoningDoneRef.current = false
    setLoading(true)
    try {
      if (scheduledAt === 'instant') {
        // Instant path: the deprecated /generate-link alias runs the whole
        // pipeline (draft → plan → auto-approve) in one request, so the link
        // it returns is already approved — reveal it here as before.
        const resolvedAt = new Date().toISOString()
        const record = await onCreate({ ...form, scheduledAt: resolvedAt })
        // Park the result; reveal only after the reasoning flow finishes too.
        recordRef.current = record
        if (reasoningDoneRef.current) reveal(record)
      } else {
        // Scheduled path (P9): create a DRAFT and hand off to the review
        // page — the link + invite email exist only after HR approves there.
        const draft = await createDraft({ ...form, scheduledAt })
        window.location.assign(`/plan/${draft.interview_id}`)
      }
    } catch (err) {
      // On failure there's nothing to narrate toward — stop immediately.
      setError(err.message)
      setLoading(false)
    }
  }

  function handleSubmit(e) {
    e.preventDefault()
    if (!valid || loading) return
    setShowScheduler(true)
  }

  return (
    <div className="page container">
      {showScheduler && (
        <SchedulerModal
          onConfirm={submitWithSlot}
          onCancel={() => setShowScheduler(false)}
        />
      )}

      <div className="section-head">
        <span className="eyebrow">
          <Icon name="video" size={14} /> New interview
        </span>
        <h1>Create a virtual interview</h1>
        <p>
          Provide the candidate details and the job description, then customize
          the interview if you need to. VoxHire will plan the session and
          generate a meeting link with a scheduled time.
        </p>
      </div>

      <div className="layout-2">
        {/* Form */}
        <form className="card form-card" onSubmit={handleSubmit}>
          <div className="grid-2">
            <div className="field">
              <label>
                Candidate name <span className="req">*</span>
              </label>
              <input
                className="input"
                placeholder="e.g. Tran Minh Anh"
                value={form.candidateName}
                onChange={set('candidateName')}
              />
            </div>
            <div className="field">
              <label>Candidate email <span className="req">*</span></label>
              <input
                className="input"
                type="email"
                placeholder="candidate@email.com"
                value={form.email}
                onChange={set('email')}
              />
            </div>
          </div>

          <div className="grid-2">
            <div className="field">
              <label>
                Role / Position <span className="req">*</span>
              </label>
              <input
                className="input"
                placeholder="e.g. Backend Engineer"
                value={form.role}
                onChange={set('role')}
              />
            </div>
            <div className="field">
              <label>Seniority</label>
              <select
                className="select"
                value={form.seniority}
                onChange={set('seniority')}
              >
                <option>Intern</option>
                <option>Junior</option>
                <option>Mid</option>
                <option>Senior</option>
              </select>
              <span className="hint">
                Intern / Junior: two coding problems. Mid / Senior: one.
              </span>
            </div>
          </div>

          <div className="grid-2">
            <div className="field">
              <label>Coding task type</label>
              <select
                className="select"
                value={form.codingMode}
                onChange={set('codingMode')}
              >
                <option value="auto">Automatic (by level and role)</option>
                <option value="dsa">Algorithms (DSA)</option>
                <option value="project">Project (React)</option>
              </select>
              <span className="hint">
                Automatic: front-end / full-stack roles at mid or senior get a
                project, everything else algorithms.
              </span>
            </div>
            <div className="field">
              <label>Interview language</label>
              <select
                className="select"
                value={form.language}
                onChange={set('language')}
              >
                <option value="en">English</option>
                <option value="vi">Vietnamese</option>
              </select>
              <span className="hint">
                The interview is conducted in this language.
              </span>
            </div>
          </div>

          <div className="field">
            <label>Candidate CV <span className="req">*</span></label>
            <input
              ref={fileRef}
              className="input"
              type="file"
              accept=".pdf,.docx,.txt"
              onChange={(e) =>
                setForm((f) => ({ ...f, cvFile: e.target.files?.[0] ?? null }))
              }
            />
            <span className="hint">PDF, DOCX or TXT</span>
          </div>

          <div className="field">
            <label>
              Job description (JD) <span className="req">*</span>
            </label>
            <textarea
              className="textarea"
              placeholder="Paste the job description here…"
              value={form.jd}
              onChange={set('jd')}
            />
          </div>

          <InterviewChecklist
            value={form.config}
            onChange={(config) => setForm((f) => ({ ...f, config }))}
          />

          <div className="field">
            <label>Special requests</label>
            <textarea
              className="textarea"
              style={{ minHeight: 90 }}
              placeholder="Optional free-text notes for the planner — anything the checklist above does not cover…"
              value={form.requests}
              onChange={set('requests')}
            />
          </div>

          {error && (
            <div
              style={{
                padding: '10px 14px',
                borderRadius: 8,
                background: 'rgba(255,80,80,0.08)',
                border: '1px solid rgba(255,80,80,0.3)',
                color: '#ff6b6b',
                fontSize: 13,
              }}
            >
              {error}
            </div>
          )}

          <div className="form-actions">
            <button
              className="btn btn--primary"
              type="submit"
              disabled={!valid || loading}
            >
              {loading ? (
                <>
                  <Spinner size={18} /> Generating…
                </>
              ) : (
                <>
                  <Icon name="calendar" size={18} /> Pick a slot &amp; generate
                </>
              )}
            </button>
            <span className="hint">
              {valid
                ? 'Choose a time slot, then VoxHire builds the plan.'
                : 'All fields marked * are required.'}
            </span>
          </div>
        </form>

        {/* Aside: created link */}
        <aside className="card aside-card">
          <h3>Generated session</h3>
          <p>The candidate-facing meeting link appears here.</p>

          {loading ? (
            <ReasoningStream
              role={form.role}
              seniority={form.seniority}
              candidateName={form.candidateName}
              onComplete={handleReasoningComplete}
            />
          ) : !created ? (
            <div className="empty">
              <div className="empty__icon">
                <Icon name="link" size={30} />
              </div>
              No interview created yet. Fill in the form and generate a link.
            </div>
          ) : (
            <LinkBox record={created} />
          )}
        </aside>
      </div>
    </div>
  )
}
