import { useEffect, useRef, useState } from 'react'
import { Icon, Spinner } from '../components/icons.jsx'
import { ReasoningStream } from '../components/ReasoningStream.jsx'
import AssignmentEditor from '../components/AssignmentEditor.jsx'
import AssignmentReview from '../components/AssignmentReview.jsx'
import BriefsEditor from '../components/BriefsEditor.jsx'
import LinkBox from '../components/LinkBox.jsx'
import Markdown from '../components/Markdown.jsx'
import PlanQuestionEditor from '../components/PlanQuestionEditor.jsx'
import { KIND_META } from '../constants/phases.js'
import { ASSIGNMENT_NOTE, PLAN_POLL_MS } from '../constants/interview.js'
import { STATUS_MAP } from '../constants/result.js'
import { getToken } from '../utils/auth.js'
import { summarizeConfig } from '../utils/interviewConfig.js'
import {
  approveInterview,
  editAssignment,
  editPlanBriefs,
  editPlanQuestions,
  fetchInterview,
  fmtScheduled,
  refinePlan,
  regenerateAssignment,
  subscribeToEvents,
} from '../utils/interviews.js'

// Phase-kind chip colors live in constants/phases.js (shared with the
// candidate room's PhaseSidebar).

function StatusBadge({ status }) {
  const label = STATUS_MAP[status] ?? status
  const cls = label.toLowerCase().replace(' ', '-')
  return (
    <span className={`badge badge--${cls}`}>
      <span className="dot" />
      {label}
    </span>
  )
}

function KindBadge({ kind }) {
  const meta = KIND_META[kind] || { label: kind, color: '#9ca3af' }
  return (
    <span
      className="phase-kind"
      style={{ color: meta.color, borderColor: meta.color }}
    >
      {meta.label}
    </span>
  )
}

// One collapsible phase of the question set. Open by default — the questions
// are exactly what HR is reviewing here.
function PhaseBlock({ phase }) {
  const [open, setOpen] = useState(true)
  const questions = phase.questions || []
  return (
    <div className="phase">
      <button
        type="button"
        className="phase__head"
        onClick={() => setOpen((o) => !o)}
      >
        <KindBadge kind={phase.kind} />
        <span className="phase__title">{phase.title}</span>
        <span className="phase__count">{questions.length} questions</span>
        <Icon name={open ? 'chevron' : 'arrow'} size={13} />
      </button>
      {open && (
        <div className="phase__body">
          {questions.map((q, i) => (
            <div className="phase-q" key={q.id || i}>
              <div className="phase-q__text">
                {i + 1}. {q.text}
              </div>
              {(q.competency || q.probe || q.required) && (
                <div className="phase-q__meta">
                  {q.required && (
                    <span
                      className="phase-q__chip phase-q__chip--must"
                      title="Set by HR on the create form — asked word for word"
                    >
                      Must-ask
                    </span>
                  )}
                  {q.competency && (
                    <span className="phase-q__chip">{q.competency}</span>
                  )}
                  {q.probe && (
                    <span className="phase-q__probe">Probe: {q.probe}</span>
                  )}
                </div>
              )}
            </div>
          ))}
          {!questions.length && (
            <div className="phase-q__meta">
              No scripted questions — this phase is conversational.
            </div>
          )}
        </div>
      )}
    </div>
  )
}

// One of the three "golden brief" markdown docs. Collapsed by default (the
// question set is the primary review target); opened by default when the plan
// has no question set yet (v1 rows — the briefs are all there is to review).
function BriefSection({ title, markdown, defaultOpen = false }) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <div className="brief">
      <button
        type="button"
        className="brief__head"
        onClick={() => setOpen((o) => !o)}
      >
        <Icon name="doc" size={14} />
        <span className="phase__title">{title}</span>
        <Icon name={open ? 'chevron' : 'arrow'} size={13} />
      </button>
      {open && (
        <div className="brief__body">
          <Markdown>{markdown}</Markdown>
        </div>
      )}
    </div>
  )
}

function ChatMessage({ msg }) {
  const cls = `chat-msg chat-msg--${msg.role}${msg.error ? ' chat-msg--error' : ''}`
  return <div className={cls}>{msg.content}</div>
}

// What HR must confirm having read before approving: every AI-drafted part
// the candidate meets. A box un-ticks itself when that part changes.
const REVIEW_ITEMS = [
  ['questions', 'I reviewed the question set'],
  ['assignment', 'I reviewed the test (every problem / question)'],
  ['script', 'I reviewed the interview script (briefs)'],
]

// HR plan review (route /plan/:id) — the review-before-link flow (P9).
// Refresh-safe: every view derives from GET /interviews/{id} plus the
// post-approve link response. DRAFT + no plan → wait (poll + SSE plan_ready);
// DRAFT + plan → question set, briefs, assignment, refine-by-chat, approve.
// Approve (or arriving at an already-scheduled row) → the shared LinkBox.
export default function PlanReview({ interviewId }) {
  const [data, setData] = useState(null)
  const [loadError, setLoadError] = useState(null)
  const [chat, setChat] = useState([])
  const [message, setMessage] = useState('')
  const [refining, setRefining] = useState(false)
  const [approving, setApproving] = useState(false)
  const [approveError, setApproveError] = useState(null)
  const [regenerating, setRegenerating] = useState(false)
  // Hand edit of the question set (issue 4B) — the editor owns its state.
  const [editing, setEditing] = useState(false)
  // Hand edit of the test and of the script (review before approval).
  const [editingTest, setEditingTest] = useState(false)
  const [editingScript, setEditingScript] = useState(false)
  // HR's review confirmation: { questions, assignment, script } → bool.
  const [reviewed, setReviewed] = useState({})
  const unreview = (...items) => setReviewed((r) => {
    const next = { ...r }
    items.forEach((item) => { delete next[item] })
    return next
  })
  // "Instant link" from the create page: the slot is "now" at approval.
  const instant = typeof window !== 'undefined'
    && new URLSearchParams(window.location.search).get('instant') === '1'
  // The approve response — present only in the session that approved.
  const [link, setLink] = useState(null)
  const chatRef = useRef(null)

  // Load the interview on mount (public GET — no auth needed to review).
  useEffect(() => {
    let cancelled = false
    fetchInterview(interviewId)
      .then((d) => {
        if (!cancelled) setData(d)
      })
      .catch((e) => {
        if (!cancelled) setLoadError(e.message || 'Failed to load interview')
      })
    return () => {
      cancelled = true
    }
  }, [interviewId])

  const status = data ? data.status : null
  const draft = status === 'draft'
  const waiting = draft && !data?.plan
  const approved = Boolean(link) || (status === 'scheduled' && Boolean(data?.meeting_url))

  // While the draft's background planning runs, watch for it to land: the SSE
  // plan_ready event triggers an immediate refetch; the interval is the
  // fallback for a dropped stream. Re-arms after a refine that restarted
  // planning (plan cleared → waiting flips back true).
  useEffect(() => {
    if (!waiting) return
    let cancelled = false
    const refetch = () => {
      fetchInterview(interviewId)
        .then((d) => {
          if (!cancelled) setData(d)
        })
        .catch(() => {
          /* transient — the next interval retries */
        })
    }
    const stopEvents = subscribeToEvents(interviewId, (msg) => {
      if (msg.event === 'plan_ready') refetch()
    })
    const timer = setInterval(refetch, PLAN_POLL_MS)
    return () => {
      cancelled = true
      stopEvents()
      clearInterval(timer)
    }
  }, [interviewId, waiting])

  // Keep the chat pinned to the latest message.
  useEffect(() => {
    const el = chatRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [chat.length, refining])

  function pushChat(entry) {
    setChat((c) => [...c, entry])
  }

  async function handleRefine(e) {
    e.preventDefault()
    const text = message.trim()
    if (!text || refining || approving || anyEditor) return
    pushChat({ role: 'hr', content: text })
    setMessage('')
    setRefining(true)
    try {
      const res = await refinePlan(interviewId, text)
      if (res.restarted) {
        // The draft had lost its background planning and it was re-kicked —
        // clear the tree and go back to waiting for the plan.
        pushChat({
          role: 'agent',
          content:
            'Background planning was restarted — the plan will appear here again in a moment.',
        })
        setData((d) => (d ? { ...d, plan: null } : d))
      } else if (res.error) {
        // Failure keeps the PREVIOUS plan — the tree below stays valid.
        pushChat({
          role: 'agent',
          content: `Refine failed — the plan is unchanged. ${res.error}`,
          error: true,
        })
      } else if (res.plan) {
        setData((d) => ({ ...d, plan: res.plan }))
        unreview('questions', 'script')
        pushChat({
          role: 'agent',
          content: 'Plan updated — the question set below reflects your request.',
        })
      } else {
        pushChat({
          role: 'agent',
          content: 'Refine returned no plan — the previous plan is unchanged.',
          error: true,
        })
      }
    } catch (err) {
      pushChat({ role: 'agent', content: err.message, error: true })
    } finally {
      setRefining(false)
    }
  }

  async function handleSaveQuestions(body) {
    const res = await editPlanQuestions(interviewId, body)
    setData((d) => ({ ...d, plan: res.plan }))
    setEditing(false)
    unreview('questions')
    pushChat({
      role: 'agent',
      content: 'Your question edits are saved — the question set below is what the interviewer will use.',
    })
  }

  async function handleSaveTest(body) {
    const res = await editAssignment(interviewId, body)
    setData((d) => ({ ...d, assignment: res.assignment }))
    setEditingTest(false)
    unreview('assignment')
    pushChat({ role: 'agent', content: 'Your test edits are saved — the test below is exactly what the candidate gets.' })
  }

  async function handleSaveScript(briefs) {
    const res = await editPlanBriefs(interviewId, briefs)
    setData((d) => ({ ...d, plan: res.plan }))
    setEditingScript(false)
    unreview('script')
    pushChat({ role: 'agent', content: 'Your script edits are saved — the interviewer and the Inspector use these briefs.' })
  }

  const anyEditor = editing || editingTest || editingScript
  // A test switched off on the create form: nothing to review or approve for it.
  const hasTest = data?.config?.sections?.assignment?.enabled !== false
  const reviewItems = REVIEW_ITEMS.filter(([key]) => hasTest || key !== 'assignment')
  const allReviewed = reviewItems.every(([key]) => reviewed[key])

  async function handleApprove() {
    if (approving || regenerating || anyEditor || !allReviewed) return
    setApproving(true)
    setApproveError(null)
    try {
      const res = await approveInterview(
        interviewId,
        instant ? new Date().toISOString() : null,
        reviewItems.map(([key]) => key),
      )
      setLink(res)
      // Keep the header in sync (status badge) without a refetch.
      setData((d) =>
        d
          ? {
              ...d,
              status: 'scheduled',
              scheduled_at: res.scheduled_at,
              meeting_url: res.meeting_url,
            }
          : d,
      )
    } catch (err) {
      setApproveError(err.message)
    } finally {
      setApproving(false)
    }
  }

  async function handleRegenerate() {
    if (regenerating || approving || anyEditor) return
    setRegenerating(true)
    try {
      await regenerateAssignment(interviewId)
      const d = await fetchInterview(interviewId)
      setData(d)
      unreview('assignment')
      pushChat({
        role: 'agent',
        content: 'Assignment regenerated — read the new test below before approving.',
      })
    } catch (err) {
      pushChat({ role: 'agent', content: err.message, error: true })
    } finally {
      setRegenerating(false)
    }
  }

  if (loadError) {
    return (
      <div className="page container">
        <div className="section-head">
          <span className="eyebrow">
            <Icon name="route" size={14} /> Plan review
          </span>
        </div>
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
          {loadError}
        </div>
        <div className="review-actions" style={{ marginTop: 14 }}>
          <a className="btn btn--ghost" href="/?tab=result">
            Back to interviews
          </a>
        </div>
      </div>
    )
  }

  if (!data) {
    return (
      <div className="page container">
        <div
          className="card aside-card"
          style={{ display: 'flex', alignItems: 'center', gap: 10, maxWidth: 420 }}
        >
          <Spinner size={18} /> Loading interview…
        </div>
      </div>
    )
  }

  const plan = data.plan
  const phases = plan?.phases || []
  const checklist = summarizeConfig(data.config)
  const loggedIn = Boolean(getToken())

  const approvedRecord = link
    ? {
        candidateName: link.candidate_name,
        meetingLink: link.meeting_url,
        scheduledAt: link.scheduled_at,
        scheduledLabel: link.scheduled_at ? fmtScheduled(link.scheduled_at) : '—',
        role: link.position,
        seniority: '',
      }
    : approved
      ? {
          candidateName: data.candidate_name || 'Unknown',
          meetingLink: data.meeting_url,
          scheduledAt: data.scheduled_at,
          scheduledLabel: data.scheduled_at ? fmtScheduled(data.scheduled_at) : '—',
          role: data.position || '—',
          seniority: '',
        }
      : null

  return (
    <div className="page container">
      <div className="section-head">
        <span className="eyebrow">
          <Icon name="route" size={14} /> Plan review
        </span>
        <h1>{data.candidate_name || 'Unknown candidate'}</h1>
        <p>
          {data.position || '—'}
          {data.scheduled_at
            ? ` · slot ${fmtScheduled(data.scheduled_at)}${draft ? ' (re-validated at approval)' : ''}`
            : ' · no slot yet'}
        </p>
      </div>

      {waiting ? (
        <div className="card aside-card plan-waiting">
          <ReasoningStream
            role={data.position}
            seniority=""
            candidateName={data.candidate_name}
          />
          <p className="hint" style={{ marginTop: 14 }}>
            The Planning and Assignment agents are building this interview in
            the background — usually a couple of minutes. The plan appears here
            the moment it lands, and this page survives a refresh.
          </p>
        </div>
      ) : approvedRecord ? (
        <>
          <div style={{ maxWidth: 560 }}>
            <LinkBox record={approvedRecord} />
          </div>
          {link && link.invite_email_sent === false && (
            <p className="hint" style={{ marginTop: 12 }}>
              The invite email was not sent — no candidate email on file or SMTP
              is not configured. Copy the link and share it manually.
            </p>
          )}
          <div className="review-actions" style={{ marginTop: 16 }}>
            <a className="btn btn--ghost" href={`/?tab=result`}>
              Back to interviews
            </a>
          </div>
        </>
      ) : !draft ? (
        <div className="card aside-card" style={{ maxWidth: 560 }}>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 10,
              marginBottom: 10,
            }}
          >
            <StatusBadge status={data.status} />
            <span className="hint">
              This interview is past the review stage.
            </span>
          </div>
          <p className="hint">
            The review flow only applies to drafts. Open the dossier for the
            full history, transcript and evaluation report.
          </p>
          <div className="review-actions" style={{ marginTop: 14 }}>
            <a className="btn btn--ghost" href={`/candidate/${data.id}`}>
              Open dossier
            </a>
            <a className="btn btn--ghost" href="/?tab=result">
              Back to interviews
            </a>
          </div>
        </div>
      ) : (
        <>
          {!loggedIn && (
            <div
              style={{
                padding: '10px 14px',
                borderRadius: 8,
                background: 'rgba(251,191,36,0.08)',
                border: '1px solid rgba(251,191,36,0.35)',
                color: '#fbbf24',
                fontSize: 13,
                marginBottom: 16,
              }}
            >
              You are not logged in — the plan below is read-only. Log in from
              the app to refine or approve this draft.
            </div>
          )}

          <div className="card plan-card">
            <div className="plan-card__head">
              <h3>
                <Icon name="spark" size={15} /> Question set
              </h3>
              <span className="hint">
                {phases.length} phases · ~{plan?.duration_minutes ?? 45} min ·{' '}
                {plan?.source === 'mock' ? 'mock plan' : 'planning agent'}
              </span>
              {loggedIn && phases.length > 0 && !editing && (
                <button
                  type="button"
                  className="btn btn--ghost btn--sm"
                  onClick={() => setEditing(true)}
                  disabled={refining || approving || regenerating || editingTest || editingScript}
                >
                  Edit questions
                </button>
              )}
            </div>
            {checklist.length > 0 && (
              <dl className="plan-checklist" aria-label="HR checklist">
                {checklist.map((row) => (
                  <div key={row.label}>
                    <dt>{row.label}</dt>
                    <dd>{row.value}</dd>
                  </div>
                ))}
              </dl>
            )}
            {editing ? (
              <PlanQuestionEditor
                plan={plan}
                language={data.language}
                onSave={handleSaveQuestions}
                onCancel={() => setEditing(false)}
              />
            ) : phases.length ? (
              <div className="phases">
                {phases.map((p) => (
                  <PhaseBlock key={p.id} phase={p} />
                ))}
              </div>
            ) : (
              <p className="hint">
                This plan predates the structured question set — review the
                briefs below instead.
              </p>
            )}
            <div className="plan-card__head" style={{ marginTop: 14 }}>
              <h3>
                <Icon name="doc" size={15} /> Interview script
              </h3>
              {loggedIn && !editingScript && (
                <button
                  type="button"
                  className="btn btn--ghost btn--sm"
                  onClick={() => setEditingScript(true)}
                  disabled={refining || approving || regenerating || editing || editingTest}
                >
                  Edit script
                </button>
              )}
            </div>
            {editingScript ? (
              <BriefsEditor
                plan={plan}
                onSave={handleSaveScript}
                onCancel={() => setEditingScript(false)}
              />
            ) : (
              <div className="briefs">
                <BriefSection
                  title="Interview brief"
                  markdown={plan.interview_brief}
                  defaultOpen={!phases.length}
                />
                <BriefSection
                  title="Evaluation brief"
                  markdown={plan.evaluation_brief}
                />
                <BriefSection
                  title="Assignment brief"
                  markdown={plan.assignment_brief}
                  defaultOpen={!phases.length}
                />
              </div>
            )}
          </div>

          <div className="card plan-card">
            <div className="plan-card__head">
              <h3>
                <Icon name="code" size={15} /> Test
              </h3>
              <span className="hint">Exactly what the candidate gets — read every part.</span>
              {loggedIn && data.assignment && !editingTest && (
                <button
                  type="button"
                  className="btn btn--ghost btn--sm"
                  onClick={() => setEditingTest(true)}
                  disabled={refining || approving || regenerating || editing || editingScript}
                >
                  Edit test
                </button>
              )}
            </div>
            {!hasTest ? (
              <p className="hint">No test in this interview — it was switched off on the create form.</p>
            ) : editingTest ? (
              <AssignmentEditor
                assignment={data.assignment}
                onSave={handleSaveTest}
                onCancel={() => setEditingTest(false)}
              />
            ) : (
              <AssignmentReview assignment={data.assignment} />
            )}
            <p className="assign-note">{ASSIGNMENT_NOTE}</p>
          </div>

          <div className="card plan-card">
            <div className="plan-card__head">
              <h3>
                <Icon name="chat" size={15} /> Refine by chat
              </h3>
              <span className="hint">
                Each request rewrites the question set — flat chat, no
                streaming.
              </span>
            </div>
            <div className="review-chat" ref={chatRef}>
              {chat.length === 0 && !refining && (
                <div className="chat-empty">
                  Ask for changes — e.g. “focus more on system design”, “drop
                  the trick questions”, “add a short Vietnamese warm-up”. The
                  chat history is not kept across refreshes; the plan itself
                  always is.
                </div>
              )}
              {chat.map((m, i) => (
                <ChatMessage key={i} msg={m} />
              ))}
              {refining && (
                <div className="chat-msg chat-msg--agent chat-msg--busy">
                  <Spinner size={14} /> Refining the plan…
                </div>
              )}
            </div>
            <form className="review-chat__form" onSubmit={handleRefine}>
              <input
                className="input"
                placeholder="Tell the Planning Agent what to change…"
                value={message}
                onChange={(e) => setMessage(e.target.value)}
                disabled={refining || approving || anyEditor}
              />
              <button
                className="btn btn--primary btn--sm"
                type="submit"
                disabled={!message.trim() || refining || approving || anyEditor}
              >
                {refining ? <Spinner size={15} /> : <Icon name="chat" size={15} />}
                Refine
              </button>
            </form>
          </div>

          {approveError && (
            <div
              style={{
                padding: '10px 14px',
                borderRadius: 8,
                background: 'rgba(255,80,80,0.08)',
                border: '1px solid rgba(255,80,80,0.3)',
                color: '#ff6b6b',
                fontSize: 13,
                marginBottom: 14,
              }}
            >
              {approveError}
            </div>
          )}

          {loggedIn && (
            <div className="card plan-card review-gate" aria-label="Review before approval">
              <div className="plan-card__head">
                <h3>
                  <Icon name="check" size={15} /> Your review
                </h3>
                <span className="hint">
                  Approval sends the link — tick each part once you have read it.
                  {instant ? ' The link opens right after approval.' : ''}
                </span>
              </div>
              {reviewItems.map(([key, label]) => (
                <label key={key} className="review-gate__item">
                  <input
                    type="checkbox"
                    checked={Boolean(reviewed[key])}
                    onChange={(e) => setReviewed((r) => ({ ...r, [key]: e.target.checked }))}
                    disabled={approving || anyEditor || (key === 'assignment' && !data.assignment)}
                  />
                  {label}
                </label>
              ))}
            </div>
          )}

          <div className="review-actions review-actions--bar">
            <button
              type="button"
              className="btn btn--ghost"
              onClick={handleRegenerate}
              disabled={regenerating || approving || anyEditor || !hasTest}
            >
              {regenerating ? (
                <Spinner size={16} />
              ) : (
                <Icon name="refresh" size={16} />
              )}
              Regenerate assignment
            </button>
            <button
              type="button"
              className="btn btn--primary"
              onClick={handleApprove}
              disabled={approving || regenerating || anyEditor || !allReviewed || (hasTest && !data.assignment)}
              title={
                anyEditor
                  ? 'Save or cancel your edits first'
                  : !allReviewed
                    ? 'Tick the three review boxes first'
                    : undefined
              }
            >
              {approving ? (
                <Spinner size={16} />
              ) : (
                <Icon name="check" size={16} />
              )}
              Approve &amp; send invite
            </button>
          </div>
        </>
      )}
    </div>
  )
}
