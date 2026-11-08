import Markdown from './Markdown.jsx'
import { LETTERS, assignmentProblems } from '../utils/assignmentEdit.js'

// The whole test exactly as the candidate will get it — every problem
// (statement, starter code / files, test cases) or every quiz question with
// its correct answer — so HR reads it before approving.
export default function AssignmentReview({ assignment }) {
  if (!assignment) {
    return <p className="hint">No assignment yet — it lands together with the plan.</p>
  }
  if (assignment.type === 'cognitive' && assignment.cognitive) {
    const quiz = assignment.cognitive
    return (
      <div className="ar">
        <p className="ar__summary">{assignment.summary}</p>
        <div className="ar__meta">Cognitive quiz · {quiz.topic} · {quiz.questions.length} questions</div>
        <ol className="ar__quiz">
          {quiz.questions.map((q, i) => (
            <li key={i} className="ar__q">
              <div className="ar__prompt">{q.prompt}</div>
              <ul className="ar__options">
                {q.options.map((opt, j) => (
                  <li key={j} className={LETTERS[j] === q.answer ? 'ar__opt ar__opt--right' : 'ar__opt'}>
                    <b>{LETTERS[j]}.</b> {opt}
                    {LETTERS[j] === q.answer && <span className="ar__right"> ✓ correct</span>}
                  </li>
                ))}
              </ul>
              {q.explanation && <div className="hint">Why: {q.explanation}</div>}
            </li>
          ))}
        </ol>
      </div>
    )
  }
  const problems = assignmentProblems(assignment)
  return (
    <div className="ar">
      <p className="ar__summary">{assignment.summary}</p>
      {problems.map((p, i) => (
        <details key={i} className="ar__problem" open={i === 0}>
          <summary>
            <span className="ar__num">Problem {i + 1}/{problems.length}</span>
            <span className="ar__title">{p.title}</span>
            <span className="ar__meta">
              {p.mode === 'project' ? 'Project' : 'DSA'} · {p.difficulty || 'medium'}
              {p.mode === 'project' ? ' · AI assistant on' : ''}
            </span>
          </summary>
          <div className="ar__body">
            <Markdown>{p.statement}</Markdown>
            {p.mode !== 'project' && (
              <>
                <div className="ar__label">Starter code (function <code>{p.function_name}</code>)</div>
                <pre className="ar__code">{p.starter_code}</pre>
              </>
            )}
            {Object.keys(p.starter_files || {}).length > 0 && (
              <>
                <div className="ar__label">Starter files</div>
                {Object.entries(p.starter_files).map(([path, content]) => (
                  <details key={path} className="ar__file">
                    <summary><code>{path}</code></summary>
                    <pre className="ar__code">{content}</pre>
                  </details>
                ))}
              </>
            )}
            <div className="ar__label">Test cases ({(p.test_cases || []).length})</div>
            {(p.test_cases || []).length ? (
              <table className="ar__tests">
                <thead><tr><th>Label</th><th>Inputs</th><th>Expected</th></tr></thead>
                <tbody>
                  {p.test_cases.map((t, j) => (
                    <tr key={j}>
                      <td>{t.label}</td>
                      <td><code>{JSON.stringify(t.inputs)}</code></td>
                      <td><code>{JSON.stringify(t.expected)}</code></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="hint">No test cases.</p>
            )}
          </div>
        </details>
      ))}
    </div>
  )
}
