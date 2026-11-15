import Editor from '@monaco-editor/react'
import { Icon, Spinner } from '@/components/icons.jsx'
import Markdown from '@/components/Markdown.jsx'
import { DIFFICULTY_STYLE } from '@/constants/code.js'

const MONO = "'JetBrains Mono', 'Fira Code', 'Cascadia Code', monospace"

function RunResult({ run }) {
  if (!run) {
    return <p style={{ margin: 0, color: 'var(--color-muted)' }}>Press “Run tests” to check your code against the example tests.</p>
  }
  if (run.error) return <p role="alert" style={{ margin: 0, color: '#ff6b6b' }}>{run.error}</p>
  const result = run.result
  if (!result) return null
  const allPassed = result.tests_total > 0 && result.tests_passed === result.tests_total
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ fontWeight: 700, color: result.timed_out ? '#fbbf24' : allPassed ? 'var(--color-accent)' : '#ff6b6b' }}>
        {result.timed_out
          ? 'Timed out (10 s limit)'
          : result.tests_total > 0
            ? `${result.tests_passed} / ${result.tests_total} example tests passed`
            : `Finished (exit code ${result.exit_code})`}
      </div>
      {(result.test_results || []).map((t, i) => (
        <div key={i} style={{ display: 'flex', gap: 10, alignItems: 'flex-start' }}>
          <span aria-hidden="true" style={{ color: t.passed ? 'var(--color-accent)' : '#ff6b6b' }}>{t.passed ? '✓' : '✗'}</span>
          <div style={{ minWidth: 0 }}>
            <div style={{ color: t.passed ? 'var(--color-accent)' : '#ff6b6b', fontWeight: 600 }}>
              {t.label}{t.passed ? ' — passed' : ' — failed'}
            </div>
            {!t.passed && (
              <div style={{ color: 'var(--ink-2)', wordBreak: 'break-word' }}>
                <div>input: {t.input}</div>
                <div>expected: {t.expected}</div>
                <div>got: <span style={{ color: '#ff6b6b' }}>{t.got}</span></div>
              </div>
            )}
          </div>
        </div>
      ))}
      {result.stdout && (
        <pre style={{ margin: 0, whiteSpace: 'pre-wrap', color: 'var(--ink-2)' }}>{result.stdout}</pre>
      )}
      {result.stderr && (
        <pre style={{ margin: 0, whiteSpace: 'pre-wrap', color: '#ff6b6b' }}>{result.stderr}</pre>
      )}
    </div>
  )
}

// One coding task: the statement and example tests on the left, the editor
// (copy / paste inside it is not a proctoring signal: data-proctor-allow)
// with "Run tests" and the visible results on the right.
export default function OACodeTask({ task, index, total, code, onChange, onRun, run }) {
  const difficulty = DIFFICULTY_STYLE[task.difficulty] ?? null
  const running = Boolean(run?.running)
  return (
    <div style={{ height: '100%', display: 'flex', minHeight: 0 }}>
      <section style={{ width: '40%', minWidth: 320, maxWidth: 560, overflowY: 'auto', padding: '22px 22px 80px',
        borderRight: '1px solid var(--color-border)', fontSize: 14, lineHeight: 1.65 }}>
        <div style={{ fontSize: 12, fontWeight: 700, letterSpacing: '0.1em', textTransform: 'uppercase',
          color: 'var(--color-muted)' }}>
          Coding task {index + 1} of {total}
        </div>
        <h2 style={{ margin: '8px 0 10px', fontSize: 20, color: 'var(--color-text)' }}>{task.title}</h2>
        {difficulty && (
          <span style={{ display: 'inline-block', marginBottom: 14, padding: '2px 8px', borderRadius: 4, fontSize: 10,
            fontWeight: 700, letterSpacing: '0.06em', background: difficulty.bg, color: difficulty.color }}>
            {task.difficulty.toUpperCase()}
          </span>
        )}
        <Markdown>{task.statement}</Markdown>
        <h3 style={{ margin: '18px 0 8px', fontSize: 13, color: 'var(--color-text)' }}>Example tests</h3>
        <ul style={{ margin: 0, padding: 0, listStyle: 'none', display: 'flex', flexDirection: 'column', gap: 6,
          fontFamily: MONO, fontSize: 12.5 }}>
          {task.visible_tests.map((t, i) => (
            <li key={i} style={{ padding: '8px 10px', borderRadius: 8, background: 'rgba(255,255,255,0.04)',
              wordBreak: 'break-word' }}>
              {t.call} <span style={{ color: 'var(--color-muted)' }}>→</span> {t.expected}
            </li>
          ))}
        </ul>
        {task.hidden_tests > 0 && (
          <p style={{ margin: '10px 0 0', fontSize: 12.5, color: 'var(--color-muted)' }}>
            {task.hidden_tests} more hidden test{task.hidden_tests === 1 ? '' : 's'} run when you submit.
          </p>
        )}
      </section>

      <section style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
        <div style={{ height: 46, flexShrink: 0, display: 'flex', alignItems: 'center', gap: 12, padding: '0 14px',
          borderBottom: '1px solid var(--color-border)', background: 'var(--color-surface)' }}>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--color-muted)' }}>
            <Icon name="code" size={14} /> Python 3 · define <code style={{ fontFamily: MONO }}>{task.function_name}</code>
          </span>
          <button type="button" className="btn btn--ghost btn--sm" style={{ marginLeft: 'auto' }}
            onClick={onRun} disabled={running}>
            {running ? <Spinner size={14} /> : <Icon name="spark" size={14} />}
            {running ? 'Running…' : 'Run tests'}
          </button>
        </div>
        <div data-proctor-allow="" style={{ flex: 1, minHeight: 0 }}>
          <Editor
            height="100%"
            language="python"
            path={`oa-task-${task.id}.py`}
            value={code}
            onChange={(value) => onChange(value ?? '')}
            theme="vs-dark"
            options={{
              fontSize: 13,
              fontFamily: MONO,
              minimap: { enabled: false },
              scrollBeyondLastLine: false,
              tabSize: 4,
              automaticLayout: true,
              padding: { top: 12 },
            }}
          />
        </div>
        <div aria-live="polite" style={{ height: 190, flexShrink: 0, overflowY: 'auto', padding: '12px 16px',
          borderTop: '1px solid var(--color-border)', background: '#0d1117', fontFamily: MONO, fontSize: 12.5,
          lineHeight: 1.6 }}>
          <RunResult run={run} />
        </div>
      </section>
    </div>
  )
}
