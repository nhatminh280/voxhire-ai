import {
  formatClock, formatDuration, formatOffset, formatSeek, integrityLabel, recordingFor,
} from '@/utils/caseSetup.js'

// One phase's integrity events in time order (SOW-13 B10, §5.3): what
// happened, when, for how long, the frames around it, and a jump into the
// candidate's video at the moment − 5 s (`seek_s`, P12). `onPlay` gets
// {src, seekS, title, caption}.
export default function IntegrityTimeline({ events, recordings, onPlay }) {
  if (!events?.length) return <div className="report-muted">No integrity events in this phase.</div>
  return (
    <ol className="fr-events">
      {events.map((ev) => {
        const label = integrityLabel(ev.kind)
        const clock = formatClock(ev.started_at)
        const part = recordingFor(ev, recordings)
        const playable = Boolean(part?.url) && ev.seek_s != null
        return (
          <li key={ev.id} className={`fr-event fr-event--${ev.severity || 'low'}`}>
            <div className="fr-event__head">
              <span className="fr-event__kind">{label}</span>
              <span className="report-muted">{clock}</span>
              <span className="report-muted">· {formatDuration(ev.duration_s)}</span>
              {ev.severity && <span className={`fr-sev fr-sev--${ev.severity}`}>{ev.severity}</span>}
              <button
                type="button"
                className="btn btn--ghost btn--xs fr-jump"
                disabled={!playable}
                title={playable ? 'Play the recording 5 s before this moment' : 'This moment was not recorded'}
                onClick={() => onPlay({
                  src: part.url,
                  seekS: ev.seek_s,
                  kind: part.kind,
                  title: label,
                  caption: clock,
                })}
              >
                ▶ {playable ? formatSeek(ev.seek_s) : 'no video'}
              </button>
            </div>
            {ev.detail && <div className="fr-event__detail">{ev.detail}</div>}
            {ev.frames?.some((f) => f.url) && (
              <div className="fr-frames">
                {ev.frames.filter((f) => f.url).map((f) => (
                  <a key={f.url} className="fr-frame" href={f.url} target="_blank" rel="noreferrer">
                    <img src={f.url} alt={`${label}, ${formatOffset(f.offset_ms)}`} loading="lazy" />
                    <span>{formatOffset(f.offset_ms)}</span>
                  </a>
                ))}
              </div>
            )}
          </li>
        )
      })}
    </ol>
  )
}
