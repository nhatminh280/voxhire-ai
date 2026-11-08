// "Now asking": the part under way and the question number, with a pulsing
// dot (the candidate sees it in the session language, HR in English).
// `now`: { kind, index, total } from nowAsking(); `labels`: roomText(lang).
export default function NowAsking({ now, labels }) {
  if (!now) return null
  const part = labels.kinds[now.kind] || now.kind
  const number = now.index && now.total ? ` · ${labels.question} ${now.index}/${now.total}` : ''
  return (
    <span key={`${now.kind}-${now.index}`} className="now" role="status" aria-live="polite">
      <span className="now__dot" />
      <span className="now__label">{labels.nowAsking}:</span>
      <span className="now__value">{part}{number}</span>
    </span>
  )
}
