function cellStyle(active, done) {
  return {
    display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: 8,
    minWidth: 40, height: 36, padding: '0 10px', borderRadius: 9, fontSize: 13, fontWeight: 600,
    cursor: 'pointer', textAlign: 'left',
    color: done ? 'var(--on-tint)' : 'var(--ink-2)',
    background: done ? 'var(--tint)' : 'rgba(255,255,255,0.04)',
    border: `1px solid ${active ? 'var(--green-500)' : done ? 'var(--tint-border)' : 'var(--color-border)'}`,
    boxShadow: active ? '0 0 0 3px var(--tint)' : 'none',
  }
}

function Section({ title, count, children }) {
  return (
    <section style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11, fontWeight: 700,
        letterSpacing: '0.1em', textTransform: 'uppercase', color: 'var(--color-muted)' }}>
        <span>{title}</span>
        <span>{count.done} / {count.total}</span>
      </div>
      {children}
    </section>
  )
}

// The left task list: quiz questions Q1..Qn (answered ones filled) and coding
// tasks T1..Tk (started ones filled).
export default function OANavigator({ entries, current, onSelect, progress }) {
  const quiz = entries.filter((e) => e.kind === 'quiz')
  const tasks = entries.filter((e) => e.kind === 'task')
  return (
    <nav aria-label="Test questions" style={{ width: 248, flexShrink: 0, overflowY: 'auto',
      borderRight: '1px solid var(--color-border)', background: 'var(--color-surface)',
      padding: '20px 16px 80px', display: 'flex', flexDirection: 'column', gap: 24 }}>
      {quiz.length > 0 && (
        <Section title="Quiz" count={progress.quiz}>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
            {quiz.map((e) => (
              <button key={e.key} type="button" onClick={() => onSelect(e.key)} style={cellStyle(e.key === current, e.done)}
                aria-current={e.key === current ? 'step' : undefined}
                aria-label={`${e.label}${e.done ? ', answered' : ', not answered'}`}>
                {e.label}
              </button>
            ))}
          </div>
        </Section>
      )}
      {tasks.length > 0 && (
        <Section title="Coding" count={progress.tasks}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {tasks.map((e) => (
              <button key={e.key} type="button" onClick={() => onSelect(e.key)}
                style={{ ...cellStyle(e.key === current, e.done), justifyContent: 'flex-start', width: '100%' }}
                aria-current={e.key === current ? 'step' : undefined}
                aria-label={`${e.label} ${e.title}${e.done ? ', started' : ', not started'}`}>
                <span>{e.label}</span>
                <span style={{ fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {e.title}
                </span>
              </button>
            ))}
          </div>
        </Section>
      )}
    </nav>
  )
}
