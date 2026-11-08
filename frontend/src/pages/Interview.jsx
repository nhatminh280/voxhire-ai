import { useRef, useState } from 'react'
import { Icon, Spinner } from '../components/icons.jsx'
import SchedulerModal from '../components/SchedulerModal.jsx'
import StructureEditor from '../components/StructureEditor.jsx'
import StructureModal from '../components/StructureModal.jsx'
import { EMPTY } from '../constants/interview.js'
import { createDraft } from '../utils/interviews.js'
import { defaultStructure, structureErrors } from '../utils/interviewStructure.js'

export default function Interview() {
  const [form, setForm] = useState(() => ({ ...EMPTY, structure: defaultStructure() }))
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)
  const [showStructure, setShowStructure] = useState(false)
  const [showScheduler, setShowScheduler] = useState(false)
  const fileRef = useRef(null)
  const set = (key) => (e) => setForm((f) => ({ ...f, [key]: e.target.value }))
  const valid = form.candidateName.trim() && form.email.trim() && form.role.trim() && form.jd.trim() && form.cvFile

  async function submitWithSlot(scheduledAt) {
    setShowScheduler(false)
    setError(null)
    setLoading(true)
    try {
      // Every interview goes draft → HR review → approve: the AI-drafted
      // question set, test and script are read (and edited) by HR before any
      // link exists. "Instant" only means the slot is "now" at approval.
      const instant = scheduledAt === 'instant'
      const draft = await createDraft({ ...form, scheduledAt: instant ? null : scheduledAt })
      window.location.assign(`/plan/${draft.interview_id}${instant ? '?instant=1' : ''}`)
    } catch (err) {
      setError(err.message)
      setLoading(false)
    }
  }

  const problems = structureErrors(form.structure)

  // Submit -> the structure modal (what the interview will be) -> the slot
  // picker -> the draft (the AI drafts, HR reviews on /plan/:id).
  function handleSubmit(e) {
    e.preventDefault()
    if (!valid || loading || problems.length) return
    setShowStructure(true)
  }

  return (
    <div className="page container">
      {showStructure && (
        <StructureModal
          structure={form.structure}
          language={form.language}
          onBack={() => setShowStructure(false)}
          onConfirm={() => { setShowStructure(false); setShowScheduler(true) }}
        />
      )}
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
                Sets the default test size and difficulty (you can override them in Test below).
              </span>
            </div>
          </div>

          <div className="grid-2">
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

          <StructureEditor
            value={form.structure}
            onChange={(structure) => setForm((f) => ({ ...f, structure }))}
            focusAreas={form.focusAreas}
            onFocusChange={(focusAreas) => setForm((f) => ({ ...f, focusAreas }))}
          />

          {problems.length > 0 && (
            <ul className="st-errors">
              {problems.map((p) => <li key={p}>{p}</li>)}
            </ul>
          )}

          <div className="field">
            <label>Special requests</label>
            <textarea
              className="textarea"
              style={{ minHeight: 90 }}
              placeholder="Optional free-text notes for the planner — anything the structure above does not cover…"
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
              disabled={!valid || loading || problems.length > 0}
            >
              {loading ? (
                <>
                  <Spinner size={18} /> Generating…
                </>
              ) : (
                <>
                  <Icon name="route" size={18} /> Review the structure
                </>
              )}
            </button>
            <span className="hint">
              {!valid
                ? 'All fields marked * are required.'
                : problems.length
                  ? 'Fix the interview structure above first.'
                  : 'See the interview structure, then pick a slot.'}
            </span>
          </div>
        </form>

        {/* Aside: created link */}
        <aside className="card aside-card">
          <h3>Review before the link</h3>
          <p>Nothing reaches the candidate until you have reviewed and approved it.</p>

          {loading ? (
            <div className="empty">
              <Spinner size={24} />
              Creating the draft — the review page opens next…
            </div>
          ) : (
            <div className="empty">
              <div className="empty__icon">
                <Icon name="link" size={30} />
              </div>
              After you submit, review the question set, the test and the
              interview script (edit anything you like). The link exists only
              once you approve.
            </div>
          )}
        </aside>
      </div>
    </div>
  )
}
