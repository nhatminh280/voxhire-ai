import Markdown from '@/components/Markdown.jsx'
import { optionLetter } from '@/utils/oaTest.js'

// `code` spans inside an option (no other markdown in a one-line option).
function InlineCode({ text }) {
  return String(text).split('`').map((part, i) => (i % 2 === 1
    ? <code key={i} style={{ fontFamily: "'JetBrains Mono', 'Fira Code', monospace", fontSize: '0.92em',
      background: 'rgba(255,255,255,0.08)', borderRadius: 4, padding: '1px 5px' }}>{part}</code>
    : <span key={i}>{part}</span>))
}

// One multiple-choice question: the statement and its options A–D. A click
// selects the option; the page autosaves it.
export default function OAQuizCard({ item, index, total, choice, onChoose }) {
  return (
    <article className="card" style={{ maxWidth: 820, margin: '0 auto', padding: 28 }}>
      <div style={{ fontSize: 12, fontWeight: 700, letterSpacing: '0.1em', textTransform: 'uppercase',
        color: 'var(--color-muted)', marginBottom: 14 }}>
        Question {index + 1} of {total}
      </div>
      <div style={{ fontSize: 16, lineHeight: 1.7, marginBottom: 20 }}>
        <Markdown>{item.question}</Markdown>
      </div>
      <div role="radiogroup" aria-label={`Answer to question ${index + 1}`}
        style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        {item.options.map((option, i) => {
          const selected = choice === i
          return (
            <button key={i} type="button" role="radio" aria-checked={selected} onClick={() => onChoose(i)}
              style={{ display: 'flex', alignItems: 'center', gap: 14, width: '100%', textAlign: 'left',
                padding: '12px 16px', borderRadius: 12, cursor: 'pointer', fontSize: 15, lineHeight: 1.5,
                color: 'var(--color-text)',
                background: selected ? 'var(--tint)' : 'rgba(255,255,255,0.03)',
                border: `1px solid ${selected ? 'var(--green-500)' : 'var(--color-border)'}` }}>
              <span aria-hidden="true" style={{ flexShrink: 0, width: 30, height: 30, borderRadius: '50%',
                display: 'grid', placeItems: 'center', fontWeight: 700, fontSize: 13,
                color: selected ? '#04150b' : 'var(--ink-2)',
                background: selected ? 'var(--green-500)' : 'rgba(255,255,255,0.07)' }}>
                {optionLetter(i)}
              </span>
              <span><InlineCode text={option} /></span>
            </button>
          )
        })}
      </div>
    </article>
  )
}
