// Final report (SOW-07): AI roll-up over all phases, integrity timeline with ▶ (t − 5 s) + HR review,
// transcript jumps, Phase 3 stations + scorecards, decision history, Complete + outcome mail.
import { useCallback, useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { Link, useLocation, useParams, useSearchParams } from 'react-router-dom'
import remarkGfm from 'remark-gfm'
import { errText, hr } from '../lib/api.js'
import { candidateQuestionsOf } from '../lib/candidateQuestions.js'
import { fmtClock, fmtTime, kindLabel, LANG_LABEL, mmss } from '../lib/format.js'
import { useHrEvents } from '../lib/events.js'
import { coverageText, eventLabel, findingTone, formatServerCheck, infoReason, isServerEvent, isServerRejected, isStale, notCheckedText, openForPrint, pct, pillTone, riskLabel, riskTone, splitEvents } from '../lib/integrity.js'
import { mailStatusKey, notProctored } from '../lib/phase.js'
import { codeReviewFor, criterionLabel, integrityNote, itemComment, modeLabel, ratingLabel } from '../lib/report.js'
import { canResend } from '../lib/mail.js'
import { humanize } from '../lib/i18n.js'
import { useT } from '../i18n/I18nProvider.jsx'
import { Button, Card, Field, Icon, Modal, LoadError, Pill, Score, Segmented, useConfirm, useToast } from '../components/ui.jsx'
import CompleteDialog from './case/CompleteDialog.jsx'

function VideoModal({ jump, title, onClose }) {
  const { t } = useT()
  const ref = useRef(null)
  const [err, setErr] = useState('')
  useEffect(() => {
    const v = ref.current
    if (!v) return undefined
    const seek = () => { v.currentTime = jump.seek_s; v.play().catch(() => {}) }
    v.addEventListener('loadedmetadata', seek, { once: true })
    v.addEventListener('error', () => setErr(jump.status === 'processing' ? t('report.videoProcessing') : t('report.videoUnavailable')), { once: true })
    return () => v.removeEventListener('loadedmetadata', seek)
  }, [jump, t])
  return (
    <Modal caps={t('report.recordingJump', { time: mmss(jump.seek_s) })} title={title} onClose={onClose} wide>
      {err ? <div className="alert warn">{err}</div> : <video ref={ref} src={jump.url} controls style={{ width: '100%', borderRadius: 12, background: '#000' }} />}
    </Modal>
  )
}

const JumpBtn = ({ jump, onJump, label }) => {
  const { t } = useT()
  if (!jump) return <span className="label-mono-sm muted-2" title={t('report.noVideoTitle')}>{t('report.noVideo')}</span>
  if (jump.deleted) return <span className="label-mono-sm muted-2">{t('report.videoDeleted')}</span>
  return <button className="btn sm" onClick={() => onJump(jump, label)}>▶ {mmss(jump.seek_s)}</button>
}

function EventRow({ e, onJump, onReview }) {
  const { t, lang } = useT()
  const [zoom, setZoom] = useState(null)
  const serverCheck = formatServerCheck(e.details, t)
  const reason = infoReason(e, t)
  return (
    <div className="list-row" style={{ opacity: e.counted && !isServerRejected(e) ? (isStale(e) ? 0.8 : 1) : 0.6, gridTemplateColumns: '1.6fr 1fr 1.6fr 1.4fr', padding: '10px 14px' }}>
      <div className="col gap-4">
        <div className="row gap-8 wrap">
          <Pill tone={pillTone(e)} dot>{eventLabel(e, t)}</Pill>
          {isServerEvent(e) && <Pill tone="ai">{t('report.serverPill')}</Pill>}
          {isStale(e) && <span className="label-mono-sm warn-text" title={t('report.outdatedTitle')}>{t('report.outdated')}</span>}
          {!e.counted && <span className="muted-2 small">{reason ? t('report.listedNotCountedWhy', { reason }) : t('report.listedNotCounted')}</span>}
        </div>
        {serverCheck && <div className="label-mono-sm muted-2">{serverCheck}</div>}
      </div>
      <div className="label-mono-sm muted">{fmtClock(e.started_at, lang)}{e.duration_s != null ? ` · ${t('report.seconds', { n: Math.round(e.duration_s) })}` : ''}{e.details?.length ? ` · ${t('report.chars', { n: e.details.length })}` : ''}{e.details?.label ? ` · ${e.details.label}` : ''}{isServerEvent(e) && pct(e.details?.confidence) ? ` · ${t('report.confidence', { pct: pct(e.details.confidence) })}` : ''}</div>
      <div className="row gap-8">
        <JumpBtn jump={e.jump} onJump={onJump} label={t('report.momentAt', { label: eventLabel(e, t), time: fmtClock(e.started_at, lang) })} />
        {e.frame_urls?.length > 0 && <div className="frames">{e.frame_urls.map((u, i) => <img key={u} src={u} alt={t('report.frameAlt', { n: i - 3 })} onClick={() => setZoom(u)} />)}</div>}
      </div>
      <div className="row gap-4" style={{ justifyContent: 'flex-end' }}>
        {e.counted && <>
          <Button size="sm" variant={e.review_status === 'confirmed' ? 'danger' : ''} onClick={() => onReview(e, e.review_status === 'confirmed' ? 'unreviewed' : 'confirmed')}>{e.review_status === 'confirmed' ? t('report.confirmed') : t('report.confirm')}</Button>
          <Button size="sm" variant={e.review_status === 'dismissed' ? 'primary' : 'ghost'} onClick={() => onReview(e, e.review_status === 'dismissed' ? 'unreviewed' : 'dismissed')}>{e.review_status === 'dismissed' ? t('report.dismissed') : t('report.dismiss')}</Button>
        </>}
      </div>
      {zoom && <Modal title={t('report.frame')} onClose={() => setZoom(null)}><img src={zoom} alt="" style={{ width: '100%', borderRadius: 12 }} /></Modal>}
    </div>
  )
}

function Transcript({ lines, onJump }) {
  const { t, lang } = useT()
  const [open, setOpen] = useState(false)
  if (!lines?.length) return null
  return (
    <div className="cradle">
      <button className="btn ghost sm" onClick={() => setOpen(!open)}>{open ? '▾' : '▸'} {t('report.transcript', { n: lines.length })}</button>
      {open && <div className="col gap-4 mt-8" style={{ maxHeight: 360, overflow: 'auto' }}>
        {lines.map((l, i) => (
          <div key={i} className="row top gap-8 small">
            <span className="label-mono-sm muted" style={{ width: 70 }}>{fmtClock(new Date(l.t * 1000).toISOString(), lang)}</span>
            <span className={`label-mono-sm ${l.role === 'candidate' ? 'primary-text' : 'warn-text'}`} style={{ width: 110 }}>{l.speaker}</span>
            <span className="grow">{l.text}</span>
            {l.jump && !l.jump.deleted && <button className="btn ghost sm" onClick={() => onJump(l.jump, `${l.speaker}: ${l.text.slice(0, 40)}`)}>▶</button>}
          </div>
        ))}
      </div>}
    </div>
  )
}

/** The Inspector's five criteria, 0–5 with the /100 value, each with quotes that jump to the recording (t − 2 s) — #17. */
function Criteria({ rep, onJump }) {
  const { t } = useT()
  const [md, setMd] = useState(false)
  const rows = (rep.criteria || []).filter((c) => c.assessed)
  const skipped = (rep.criteria || []).filter((c) => !c.assessed)
  if (!rows.length) return null
  return (
    <div className="col gap-8">
      <div className="row"><span className="caps">{t('report.criteriaTitle')}</span><span className="spacer" />
        {rep.overall_5 != null && <span className="label-mono-sm">{t('report.overall', { overall: Number(rep.overall_5).toFixed(2), score: rep.score })}{rep.pass_threshold != null && t('report.threshold', { n: rep.pass_threshold })}</span>}</div>
      <table className="table">
        <thead><tr><th>{t('report.colCriterion')}</th><th>{t('report.colScore')}</th><th>{t('report.colRationale')}</th></tr></thead>
        <tbody>{rows.map((c) => (
          <tr key={c.key}>
            <td style={{ width: '22%' }}>{criterionLabel(c.key, t, c.label)}{c.weight != null && <div className="muted-2 small">{t('report.weight', { n: Math.round(c.weight * 100) })}</div>}</td>
            <td className="mono" style={{ width: '14%' }}>{Number(c.score).toFixed(1)}/5<div className="muted-2 small">{c.score_100}/100</div></td>
            <td className="small">
              <div className="muted">{c.rationale}</div>
              {c.evidence?.map((ev, j) => <div key={j} className="row top gap-8 mt-8"><i className="grow">“{ev.text}”</i>{ev.t != null && <JumpBtn jump={ev.jump} onJump={onJump} label={criterionLabel(c.key, t, c.label)} />}</div>)}
            </td>
          </tr>))}</tbody>
      </table>
      {skipped.length > 0 && <div className="small muted-2">{t('report.notAssessed', { list: skipped.map((c) => criterionLabel(c.key, t, c.label)).join(', ') })}</div>}
      {rep.markdown && (rep.markdown.en || rep.markdown.vi) && (
        <div className="cradle">
          <button className="btn ghost sm" onClick={() => setMd(!md)}>{md ? '▾' : '▸'} {t('report.fullReport')}</button>
          {md && <div className="md mt-8 small"><ReactMarkdown remarkPlugins={[remarkGfm]}>{rep.markdown.vi || rep.markdown.en}</ReactMarkdown></div>}
        </div>
      )}
    </div>
  )
}

/** Phase 2 AI-led: what the candidate asked at the end. The AI said HR would reply by email. Opens for print. */
function CandidateQuestions({ p, onJump }) {
  const { t } = useT()
  const qs = candidateQuestionsOf(p)
  if (!qs.length) return null
  return (
    <details className="cradle" open data-print-open>
      <summary className="caps" style={{ cursor: 'pointer' }}>{t('report.candidateQuestions', { n: qs.length })}</summary>
      <div className="muted-2 small mt-8">{t('report.candidateQuestionsNote')}</div>
      <div className="col gap-8 mt-8">
        {qs.map((q, i) => (
          <div key={i} className="row top gap-8 small">
            <span className="grow">{q.text}</span>
            {q.jump && !q.jump.deleted && <button className="btn ghost sm" onClick={() => onJump(q.jump, t('report.candidateQuestionJump', { text: q.text.slice(0, 40) }))}>▶</button>}
          </div>
        ))}
      </div>
    </details>
  )
}

/** The risk brain's view of one proctored phase (#33/#34): a level for HR to look at, its reasons, the findings with ▶
 *  (t − 5 s; a recording gap has no event but still a time) and what was checked. Rules only; it never decides. */
function RiskBlock({ risk, onJump }) {
  const { t } = useT()
  if (!risk) return null
  const cov = coverageText(risk.coverage, t)
  return (
    <div className="cradle col gap-8">
      <div className="row gap-8 wrap">
        <span className="caps">{t('report.integrityRisk')}</span>
        <Pill tone={riskTone(risk.level)} dot>{riskLabel(risk.level, t)}</Pill>
        {risk.provisional && <Pill tone="ai" dot live>{t('report.riskProvisional')}</Pill>}
        <span className="spacer" />
        <span className="muted-2 small">{t('report.riskRulesNote')}</span>
      </div>
      {risk.reasons?.length > 0 && <ul className="small" style={{ margin: 0, paddingLeft: 18 }}>{risk.reasons.map((x) => <li key={x}>{x}</li>)}</ul>}
      {risk.findings?.length > 0 && (
        <div className="col gap-4">{risk.findings.map((f, i) => (
          <div key={`${f.rule}-${i}`} className="row gap-8 small">
            <Pill tone={findingTone(f)}>{riskLabel(f.level, t)}</Pill>
            <span className="label-mono-sm muted" style={{ width: 28 }}>{f.rule}</span>
            <span className="grow">{f.text}{f.event_ids?.length > 0 && <span className="muted-2"> · {t('report.moments', { n: f.event_ids.length })}</span>}</span>
            {f.t != null && <JumpBtn jump={f.jump} onJump={onJump} label={f.text} />}
          </div>))}
        </div>
      )}
      {cov && <div className="muted-2 small">{cov}</div>}
    </div>
  )
}

const DECISIONS = ['hire', 'reject', 'hold', 'pass', 'fail']
const decisionWord = (code, t) => (DECISIONS.includes(code) ? t(`hr.decision.${code}`) : humanize(code))
const RECOMMENDATIONS = ['strong_hire', 'hire', 'lean_hire', 'no_hire', 'strong_no_hire']
const recommendationWord = (code, t) => (RECOMMENDATIONS.includes(code) ? t(`report.recommendations.${code}`) : humanize(code))
const SCORECARD = ['strong_yes', 'yes', 'no', 'strong_no']
const scorecardWord = (code, t) => (SCORECARD.includes(code) ? t(`report.scorecard.${code}`) : humanize(code))

// The Inspector's review of one OA coding task (#78): approach, quality, likely cause of failing tests, and snippets
// checked against the candidate's own code. Shown under the code; it never changes the score above.
function CodeReview({ review }) {
  const { t } = useT()
  const rows = [['approach', review.approach], ['quality', review.quality], ['failureCause', review.failureCause]]
  return (
    <div className="col gap-8 small mt-8">
      <div className="row gap-8"><span className="caps">{t('report.codeReview.title')}</span><span className="muted-2">{t('report.codeReview.note')}</span></div>
      {rows.filter(([, v]) => v).map(([k, v]) => <div key={k}><b>{t(`report.codeReview.${k}`)}:</b> {v}</div>)}
      {review.snippets.length > 0 && (
        <div className="col gap-8">
          <div className="muted">{t('report.codeReview.snippets')}</div>
          {review.snippets.map((sn, i) => (
            <div key={i} className="col gap-4">
              <pre style={{ fontFamily: 'var(--mono)', fontSize: 12, background: 'var(--field)', padding: 8, borderRadius: 6, overflow: 'auto', margin: 0 }}>{sn.code}</pre>
              {sn.note && <span className="muted">{sn.note}</span>}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function PhaseSection({ p, onJump, onReview, onBulk }) {
  const { t } = useT()
  const rep = p.report
  const { main: counted, info, rejected } = splitEvents(p.events)
  const integ = rep?.integrity
  const kinds = [...new Set([...counted, ...rejected].map((e) => e.kind))]  // "dismiss all" also covers the rows the server did not confirm
  return (
    <Card className="col gap-16" caps={t('report.phaseCaps', { n: p.order, mode: modeLabel(p.mode, t) })} title={t(`phase.${p.type}`)}
      actions={<div className="row gap-8">
        {p.state === 'skipped' ? <Pill tone="dim">{t('report.skipped', { reason: p.skipped_reason })}</Pill> : <Pill tone={p.state === 'done' ? 'ok' : 'human'}>{t(`state.${p.state}`)}</Pill>}
        {p.hr_decision && <Pill tone={p.hr_decision === 'pass' ? 'ok' : p.hr_decision === 'fail' ? 'danger' : 'human'}>{t('report.hrDecision', { decision: decisionWord(p.hr_decision, t) })}</Pill>}
        {notProctored(p) && <Pill tone="dim">{t('report.notProctored')}</Pill>}
        {!p.ai_assist && <Pill tone="dim">{t('report.aiOff')}</Pill>}
      </div>}>
      <span id={`phase-${p.order}`} />
      {!rep ? <div className="muted small">{p.state === 'evaluating' ? t('report.evaluating') : t('report.noReport')}</div> : (
        <>
          <div className="grid-3">
            <div className="col gap-8">
              <Score value={rep.score} label={rep.source === 'off' ? t('report.scoreNoAi') : t('report.scoreSource', { source: rep.source })} />
              {p.oa_detail?.incomplete === true && <div><Pill tone="human" dot>{t('report.oaGradingPending')}</Pill></div>}
            </div>
            <div className="col gap-8 small">
              <p>{rep.summary}</p>
              {rep.verdict_hint && <div>{t('report.aiHint')} <Pill tone={rep.verdict_hint === 'pass' ? 'ok' : rep.verdict_hint === 'fail' ? 'danger' : 'human'}>{decisionWord(rep.verdict_hint, t)}</Pill> <span className="muted-2">{t('report.hrDecides')}</span></div>}
            </div>
            <div className="col gap-8 small">
              {p.hr_evaluation && <div><div className="caps">{t('report.hrEvaluation')}</div><p className="pre">{p.hr_evaluation}</p></div>}
              {!rep.criteria?.length && Object.entries(rep.competencies || {}).filter(([, v]) => v != null).map(([k, v]) => (
                <div key={k} className="row gap-8"><span className="label-mono-sm muted" style={{ width: 120 }}>{criterionLabel(k, t)}</span><div className="bar grow"><i style={{ width: `${v * 10}%` }} /></div><span className="label-mono-sm">{v}/10</span></div>
              ))}
            </div>
          </div>
          {(rep.strengths?.length > 0 || rep.concerns?.length > 0) && (
            <div className="grid-2 small">
              <div>{rep.strengths?.map((x) => <div key={x} className="ok-text">+ {x}</div>)}</div>
              <div>{rep.concerns?.map((x) => <div key={x} className="warn-text">− {x}</div>)}</div>
            </div>
          )}
          {p.oa_detail && (
            <div className="cradle col gap-8">
              <div className="caps">{t('report.oaDetail', { quiz: p.oa_detail.quiz_pct ?? '—', coding: p.oa_detail.coding_pct ?? '—' })}</div>
              {p.oa_detail.coding.map((c) => {
                const review = codeReviewFor(rep, c.task_id)
                return (
                  <details key={c.task_id}>
                    <summary className="small" style={{ cursor: 'pointer' }}><b style={{ color: 'var(--text)' }}>{c.title}</b> · {t('report.codingLine', { lang: LANG_LABEL[c.language], passed: c.passed, total: c.total, runs: c.runs })}{c.compile_error ? t('report.compileError') : ''}{review && <> <Pill tone="ai">{t('report.codeReview.title')}</Pill></>}</summary>
                    <pre className="md" style={{ fontFamily: 'var(--mono)', fontSize: 12, background: 'var(--field)', padding: 12, borderRadius: 8, overflow: 'auto', maxHeight: 300 }}>{c.code || t('report.emptyCode')}</pre>
                    {review && <CodeReview review={review} />}
                  </details>
                )
              })}
            </div>
          )}
          <Criteria rep={rep} onJump={onJump} />
          {rep.items?.length > 0 && (
            <table className="table">
              <thead><tr><th>{t('report.colItem')}</th><th>{t('report.colScore')}</th><th>{t('report.colEvidence')}</th></tr></thead>
              <tbody>{rep.items.map((it, i) => (
                <tr key={i}>
                  <td style={{ width: '34%' }}>{it.label}{it.tag && <span className="muted-2 small"> · {it.tag}</span>}
                    {it.followups?.map((f, j) => <div key={j} className="small muted mt-8">{t('report.followUp', { question: f.question })}{f.answer && <><br /><i>“{f.answer}”</i></>}</div>)}</td>
                  <td className="mono">{it.asked === false ? <span className="muted-2">{t('report.notAsked')}</span> : it.score ?? '—'}{it.asked !== false && it.score != null && '/10'}</td>
                  <td className="small">
                    <div className="muted">{itemComment(it, t)}</div>
                    {it.evidence?.map((ev, j) => <div key={j} className="row top gap-8 mt-8"><i className="grow">“{ev.text}”</i>{ev.jump && <JumpBtn jump={ev.jump} onJump={onJump} label={it.label} />}</div>)}
                    {it.expected_missed?.length > 0 && <div className="warn-text mt-8">{t('report.missed', { list: it.expected_missed.join('; ') })}</div>}
                  </td>
                </tr>))}</tbody>
            </table>
          )}
          {rep.stations?.length > 0 && (
            <div className="col gap-8">
              <div className="caps">{t('report.stations')}</div>
              {rep.stations.map((st) => (
                <details key={st.order} className="cradle">
                  <summary style={{ cursor: 'pointer' }} className="row gap-8">
                    <span className="bubble" style={{ width: 26, height: 26, fontSize: 11 }}>S{st.order}</span>
                    <Pill tone={st.kind === 'coding' ? 'ai' : 'human'}>{st.kind}</Pill>
                    <b style={{ color: 'var(--text)' }}>{st.problem_title || (st.kind === 'qa' ? t('report.qaStation') : '—')}</b>
                    <span className="label-mono-sm muted">{st.duration_min}′ · {(st.present || []).join(', ')}</span>
                  </summary>
                  <div className="col gap-8 mt-8">
                    {st.notepad && <pre style={{ fontFamily: 'var(--mono)', fontSize: 12, background: 'var(--field)', padding: 12, borderRadius: 8, overflow: 'auto', maxHeight: 280 }}>{st.notepad}</pre>}
                    {st.notes?.map((n, i) => <div key={i} className="small"><span className="warn-text label-mono-sm">{n.author}:</span> {n.text}</div>)}
                    {st.ai_comment && <div className="muted-2 small">{st.ai_comment}</div>}
                  </div>
                </details>
              ))}
            </div>
          )}
          {(rep.workspace?.editor?.text || rep.workspace?.whiteboard?.text) && (
            <details className="cradle">
              <summary className="caps" style={{ cursor: 'pointer' }}>{t('report.workspace')}</summary>
              {rep.workspace.editor?.text && <>
                <div className="label-mono-sm muted mt-8">{t('report.editorLine', { lang: rep.workspace.editor.language, by: rep.workspace.editor.by })}</div>
                <pre style={{ fontFamily: 'var(--mono)', fontSize: 12, background: 'var(--field)', padding: 12, borderRadius: 8, overflow: 'auto', maxHeight: 280 }}>{rep.workspace.editor.text}</pre>
              </>}
              {rep.workspace.whiteboard?.text && <div className="label-mono-sm muted mt-8">{t('report.whiteboardLine', { n: (() => { try { return JSON.parse(rep.workspace.whiteboard.text).length } catch { return '?' } })(), by: rep.workspace.whiteboard.by })}</div>}
            </details>
          )}
          {rep.scorecards?.length > 0 && (
            <div className="grid-2">{rep.scorecards.map((c, i) => (
              <div key={i} className="cradle small col gap-4">
                <div className="row"><b style={{ color: 'var(--text)' }}>{c.author}</b><Pill tone={c.recommendation.includes('yes') ? 'ok' : 'danger'}>{scorecardWord(c.recommendation, t)}</Pill></div>
                {Object.entries(c.ratings).map(([k, v]) => <div key={k} className="label-mono-sm muted">{ratingLabel(k, t)}: {'●'.repeat(v)}{'○'.repeat(5 - v)}</div>)}
                {c.comment && <p className="muted">{c.comment}</p>}
              </div>))}</div>
          )}
        </>
      )}
      {!notProctored(p) && p.state !== 'skipped' && (
        <div className="col gap-8">
          <div className="row"><span className="caps grow">{t('report.integrity', { note: integrityNote(rep?.integrity_note, t) || t('report.moments', { n: counted.length }) })}</span>
            {integ?.server_checking && <Pill tone="ai" dot live>{t('report.checkingVideo')}</Pill>}
            {kinds.map((k) => <Button key={k} size="sm" variant="ghost" onClick={() => onBulk(p, k)}>{t('report.dismissAll', { kind: kindLabel(k, t) })}</Button>)}</div>
          <RiskBlock risk={integ?.risk} onJump={onJump} />
          {!integ?.risk && integ?.not_checked?.length > 0 && <div className="muted-2 small">{t('report.notCheckedLine', { list: notCheckedText(integ.not_checked, t) })}</div>}
          {p.events.length === 0 ? <div className="muted-2 small">{t('report.noMoments')}</div> : <>
            {counted.length > 0 && <div className="rows">{counted.map((e) => <EventRow key={e.id} e={e} onJump={onJump} onReview={onReview} />)}</div>}
            {rejected.length > 0 && (
              <details data-print-open open={rejected.some((e) => e.review_status === 'confirmed')}>
                <summary className="caps" style={{ cursor: 'pointer' }}>{t('report.forInformationRejected', { n: rejected.length })}</summary>
                <div className="rows mt-8">{rejected.map((e) => <EventRow key={e.id} e={e} onJump={onJump} onReview={onReview} />)}</div>
              </details>
            )}
            {info.length > 0 && (
              <details data-print-open>
                <summary className="caps" style={{ cursor: 'pointer' }}>{t('report.forInformation', { n: info.length })}</summary>
                <div className="rows mt-8">{info.map((e) => <EventRow key={e.id} e={e} onJump={onJump} onReview={onReview} />)}</div>
              </details>
            )}
          </>}
        </div>
      )}
      <CandidateQuestions p={p} onJump={onJump} />
      <Transcript lines={p.transcript} onJump={onJump} />
      {p.recordings?.length > 0 && <div className="row wrap gap-8">{p.recordings.map((r, i) => <button key={r.id} className="btn sm ghost" onClick={() => onJump({ url: r.url, seek_s: 0, status: r.status }, t('report.recordingPart', { n: i + 1 }))}>{t('report.recordingPartBtn', { n: i + 1, status: r.status })}</button>)}</div>}
    </Card>
  )
}

function Decision({ data, reload }) {
  const { t, lang } = useT()
  const toast = useToast()
  const ask = useConfirm()
  const c = data.case
  const [d, setD] = useState(c.final_decision || 'hold')
  const [note, setNote] = useState(c.final_note || '')
  const [dlg, setDlg] = useState(false)
  const last = data.decisions.find((x) => x.completed)
  return (
    <Card caps={t('report.decisionCaps')} title={c.completed_at ? t('report.completedTitle', { decision: decisionWord(c.final_decision, t) }) : t('report.decisionTitle')} raised
      actions={c.completed_at && <Button size="sm" onClick={async () => { const reason = (await ask({ title: t('report.reopen'), input: { label: t('report.reopenPrompt'), required: true }, confirmLabel: t('report.reopen') }))?.trim(); if (reason) { try { await hr.post(`/cases/${c.id}/reopen`, { reason }); reload() } catch (e) { toast(errText(e, t), true) } } }}>{t('report.reopen')}</Button>}>
      {!c.completed_at ? (
        <div className="col gap-12">
          <Segmented value={d} onChange={setD} options={[['hire', t('hr.decision.hire')], ['reject', t('hr.decision.reject')], ['hold', t('hr.decision.hold')]]} />
          <Field label={d === 'reject' ? t('report.noteLabelRequired') : t('report.noteLabel')}><textarea className="textarea" value={note} onChange={(e) => setNote(e.target.value)} /></Field>
          <div className="row">
            <Button onClick={async () => { try { await hr.post(`/cases/${c.id}/decision`, { decision: d, note }); toast(t('report.decisionSaved')); reload() } catch (e) { toast(errText(e, t), true) } }}>{t('report.save')}</Button>
            <Button variant="primary" disabled={d === 'hold'} onClick={() => setDlg(true)}>{t('report.complete')}</Button>
          </div>
        </div>
      ) : (
        <div className="col gap-8 small">
          <div>{t('report.outcomeMail')} <span className={last?.mail_status === 'sent' ? 'ok-text' : 'warn-text'}>{last?.mail_status ? t(`mail.${mailStatusKey(last.mail_status)}`) : '—'}</span> {last?.mail_sent_at && fmtTime(last.mail_sent_at, lang)}</div>
          {/* "sending" that never resolves = the server stopped between committing the row and recording the result; wait out the SMTP window first */}
          {canResend(last) && <Button size="sm" onClick={async () => { try { const r = await hr.post(`/cases/${c.id}/complete/resend`); toast(t('report.mailToast', { status: t(`mail.${mailStatusKey(r.mail_status)}`) })); reload() } catch (e) { toast(errText(e, t), true) } }}>{t('report.resend')}</Button>}
        </div>
      )}
      <details className="mt-16"><summary className="caps" style={{ cursor: 'pointer' }}>{t('report.history', { n: data.decisions.length })}</summary>
        <div className="col gap-4 mt-8">{data.decisions.map((x) => <div key={x.id} className="label-mono-sm muted">{fmtTime(x.decided_at, lang)} · {decisionWord(x.decision, t)}{x.completed ? t('report.historyCompleted') : ''}{x.mail_status ? t('report.historyMail', { status: t(`mail.${mailStatusKey(x.mail_status)}`) }) : ''}{x.note ? ` — ${x.note}` : ''}</div>)}</div>
      </details>
      {dlg && <CompleteDialog caseId={c.id} initial={d === 'reject' ? 'reject' : 'hire'} initialNote={note} onClose={() => setDlg(false)} onDone={() => { setDlg(false); reload() }} />}
    </Card>
  )
}

// ?phase=N shows only that phase's report (tabs switch phases); no ?phase = the final report over all phases.
function ReportTabs({ id, phases, current }) {
  const { t } = useT()
  return (
    <nav className="tabs" aria-label={t('hr.ux.reportTabs')}>
      <Link to={`/interviews/${id}/report`} className={current == null ? 'on' : ''} aria-current={current == null ? 'page' : undefined}>{t('hr.ux.final')}</Link>
      {phases.map((p) => (
        <Link key={p.id} to={`/interviews/${id}/report?phase=${p.order}`} className={current === p.order ? 'on' : ''} aria-current={current === p.order ? 'page' : undefined}>
          P{p.order} {t(`phase.${p.type}`)}
          <span className="sub">{p.hr_decision ? t(`hr.decision.${p.hr_decision}`) : t(`state.${p.state}`)}</span>
          {p.hr_decision === 'pass' && <Icon name="check" size={12} />}
        </Link>
      ))}
    </nav>
  )
}

export default function FinalReport() {
  const { t, lang } = useT()
  const ask = useConfirm()
  const [params] = useSearchParams()
  const { hash } = useLocation()
  const { id } = useParams()
  const toast = useToast()
  const [data, setData] = useState(null)
  const [video, setVideo] = useState(null)
  const [error, setError] = useState(null)
  const shown = useRef(false) // a report is on screen: a failed refresh then only toasts
  const load = useCallback(() => hr.get(`/cases/${id}/report`).then((d) => { shown.current = true; setData(d); setError(null) })
    .catch((e) => { if (shown.current) toast(errText(e, t), true); else setError(errText(e, t)) }), [id, t]) // eslint-disable-line
  useEffect(() => { load() }, [load])
  // any live event reloads, quietly: report_ready, integrity_updated after the server video check, and
  // code_review_ready when the AI code review lands after the OA report (#78; only report_ready toasts, in CaseSetup)
  useHrEvents(() => load(), id)
  useEffect(() => { // Export PDF: the "For information" groups print open, then go back to how HR left them
    let restore = null
    const before = () => { restore = openForPrint(document.querySelectorAll('details[data-print-open]')) }
    const after = () => { restore?.(); restore = null }
    window.addEventListener('beforeprint', before)
    window.addEventListener('afterprint', after)
    return () => { window.removeEventListener('beforeprint', before); window.removeEventListener('afterprint', after) }
  }, [])
  const review = async (e, status) => { try { await hr.patch(`/sessions/${e.session_id}/integrity/${e.id}`, { review_status: status }); load() } catch (x) { toast(errText(x, t), true) } }
  const bulk = async (p, kind) => { const note = await ask({ title: t('report.bulkPrompt', { kind: kindLabel(kind, t), n: p.order }), input: { label: t('hr.ux.noteOptional') }, confirmLabel: t('hr.ux.dismissAll') }); if (note !== null) { try { await hr.post(`/sessions/${p.id}/integrity/review`, { kind, review_status: 'dismissed', note }); load() } catch (x) { toast(errText(x, t), true) } } }
  const asked = +params.get('phase') || null
  const phase = asked && data?.phases.find((p) => p.order === asked)
  useEffect(() => { // old links: …/report#phase-N scroll to that section once it is rendered
    if (data && hash.startsWith('#phase-')) document.getElementById(hash.slice(1))?.scrollIntoView({ block: 'start' })
  }, [data, hash])
  if (!data) {
    return <div className="page">{error ? <LoadError message={error} onRetry={() => { setError(null); load() }} /> : <div className="skeleton" style={{ height: 300 }} />}</div>
  }
  const c = data.case
  const r = data.rollup
  const onJump = (jump, title) => setVideo({ jump, title })
  if (phase) {
    const strip = data.integrity_strip.filter((e) => e.phase === phase.order)
    return (
      <div className="page">
        <div className="page-head">
          <div className="grow"><Link to={`/interviews/${c.id}?phase=${phase.order}`} className="label-mono-sm muted"><Icon name="arrowLeft" size={12} /> {c.candidate_name}</Link><h1 className="mt-8">{t('hr.ux.phaseReportTitle', { n: phase.order, title: t(`phase.${phase.type}`) })}</h1><div className="muted">{c.candidate_name} · {c.position}</div></div>
          <Button onClick={() => window.print()}>{t('report.exportPdf')}</Button>
        </div>
        <ReportTabs id={c.id} phases={data.phases} current={phase.order} />
        <div className="col gap-16">
          {strip.length > 0 && (
            <Card caps={t('report.stripCaps')} title={t('hr.ux.stripPhase', { n: strip.length })}>
              <div className="row wrap gap-4">{strip.map((e) => (
                <button key={e.id} className={`pill ${e.review_status === 'confirmed' ? 'danger' : e.review_status === 'dismissed' ? 'dim' : 'human'}`} style={{ cursor: 'pointer' }} onClick={() => e.jump && onJump(e.jump, eventLabel(e, t))}>
                  {eventLabel(e, t)} · {fmtClock(e.started_at, lang)}{isStale(e) ? ` · ${t('report.outdated')}` : ''}
                </button>))}</div>
            </Card>
          )}
          <PhaseSection p={phase} onJump={onJump} onReview={review} onBulk={bulk} />
          <div className="row">
            <span className="muted small">{phase.hr_decision ? t('hr.ux.phaseDecision', { decision: t(`hr.decision.${phase.hr_decision}`) }) : t('hr.ux.noPhaseDecision')}</span>
            <span className="spacer" />
            {!c.completed_at && <Link className="btn sm primary" to={`/interviews/${c.id}?phase=${phase.order}`}>{t('hr.ux.decideOnCase')}<Icon name="arrowRight" size={14} /></Link>}
          </div>
        </div>
        {video && <VideoModal jump={video.jump} title={video.title} onClose={() => setVideo(null)} />}
      </div>
    )
  }
  return (
    <div className="page">
      <div className="page-head">
        <div className="grow"><Link to={`/interviews/${c.id}`} className="label-mono-sm muted"><Icon name="arrowLeft" size={12} /> {c.candidate_name}</Link><h1 className="mt-8">{t('report.title', { name: c.candidate_name })}</h1><div className="muted">{c.position}</div></div>
        <Button onClick={() => window.print()}>{t('report.exportPdf')}</Button>
      </div>
      <ReportTabs id={c.id} phases={data.phases} current={null} />
      <div className="split">
        <div className="col gap-16">
          <Card caps={t('report.summaryCaps')} title={r ? t('report.recommendation', { value: recommendationWord(r.recommendation, t) }) : t('report.noRollup')} raised
            actions={<div className="row gap-8">
              {data.rollup_status === 'pending' && <Pill tone="ai" dot live>{t('report.generating')}</Pill>}
              {data.rollup_stale && <Pill tone="human">{t('report.outOfDate')}</Pill>}
              <Button size="sm" onClick={async () => { try { await hr.post(`/cases/${c.id}/rollup`); toast(t('report.refreshing')); load() } catch (e) { toast(errText(e, t), true) } }}><Icon name="refresh" size={14} />{t('report.refresh')}</Button>
            </div>}>
            {r ? <div className="col gap-8">
              <p>{r.summary}</p>
              {r.risk_level && (
                <div className="row gap-8 wrap small">
                  <span className="caps">{t('report.integrityRiskHighest')}</span>
                  <Pill tone={riskTone(r.risk_level)} dot>{riskLabel(r.risk_level, t)}</Pill>
                  {r.risk_high_unreviewed > 0 && <span className="warn-text">{t('report.highRiskUnreviewed', { n: r.risk_high_unreviewed })}</span>}
                </div>
              )}
              {r.risks?.length > 0 && <div className="col gap-4">{r.risks.map((x) => <div key={x} className="warn-text small">⚠ {x}</div>)}</div>}
              <div className="label-mono-sm muted">{t('report.integrityLine', { overview: r.integrity_overview, time: fmtTime(r.generated_at, lang), source: r.source })}</div>
              <div className="muted-2 small">{t('report.aiSuggests')}</div>
            </div> : <div className="muted small">{t('report.rollupAuto')}</div>}
          </Card>
          {data.integrity_strip.length > 0 && (
            <Card caps={t('report.stripCaps')} title={t('report.stripTitle', { n: data.integrity_strip.length })}>
              <div className="row wrap gap-4">{data.integrity_strip.map((e) => (
                <button key={e.id} className={`pill ${e.review_status === 'confirmed' ? 'danger' : e.review_status === 'dismissed' ? 'dim' : 'human'}`} style={{ cursor: 'pointer' }} onClick={() => e.jump && setVideo({ jump: e.jump, title: eventLabel(e, t) })}>
                  P{e.phase} · {eventLabel(e, t)} · {fmtClock(e.started_at, lang)}{isStale(e) ? ` · ${t('report.outdated')}` : ''}
                </button>))}</div>
            </Card>
          )}
          {data.phases.map((p) => <PhaseSection key={p.id} p={p} onJump={onJump} onReview={review} onBulk={bulk} />)}
        </div>
        <div className="col gap-16 sticky"><Decision data={data} reload={load} /></div>
      </div>
      {video && <VideoModal jump={video.jump} title={video.title} onClose={() => setVideo(null)} />}
    </div>
  )
}
