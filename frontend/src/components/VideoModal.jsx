import { useEffect, useRef } from 'react'
import { createPortal } from 'react-dom'
import { Icon } from '@/components/icons.jsx'
import { formatSeek } from '@/utils/caseSetup.js'

// Plays one recording part from `seekS` seconds (SOW-13 B10 / P12: a few
// seconds before an integrity moment). The seek is set once the metadata is
// loaded; a MediaRecorder webm may report duration Infinity and ignore that
// first seek, so it is tried once more when the media can play. Rendered
// into <body>: the animated .page would otherwise be the containing block
// of the fixed overlay and centre it on the whole page, not the viewport.
export default function VideoModal({ src, seekS = 0, title, caption, kind = 'video', onClose }) {
  const mediaRef = useRef(null)
  const closeRef = useRef(null)
  const target = Math.max(0, Number(seekS) || 0)

  useEffect(() => {
    const media = mediaRef.current
    if (!media) return undefined
    let retried = false
    const seek = () => {
      try {
        media.currentTime = target
      } catch { /* not seekable yet: canplay tries again */ }
    }
    const onCanPlay = () => {
      if (retried) return
      retried = true
      if (Math.abs(media.currentTime - target) > 1) seek()
      media.play()?.catch(() => { /* autoplay refused: the controls are there */ })
    }
    media.addEventListener('loadedmetadata', seek)
    media.addEventListener('canplay', onCanPlay)
    if (media.readyState >= 1) seek() // metadata already there (cached)
    return () => {
      media.removeEventListener('loadedmetadata', seek)
      media.removeEventListener('canplay', onCanPlay)
    }
  }, [src, target])

  useEffect(() => {
    closeRef.current?.focus()
    const onKey = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const Media = kind === 'audio' ? 'audio' : 'video'
  return createPortal(
    <div className="vm-overlay" onClick={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div className="vm-modal" role="dialog" aria-modal="true" aria-label={title || 'Recording'}>
        <div className="vm-head">
          <div>
            <div className="vm-title">{title || 'Recording'}</div>
            <div className="report-muted">
              {caption ? `${caption} · ` : ''}from {formatSeek(target)}
            </div>
          </div>
          <button ref={closeRef} type="button" className="btn btn--ghost btn--sm" onClick={onClose} aria-label="Close">
            <Icon name="x" size={16} />
          </button>
        </div>
        <Media ref={mediaRef} className={`vm-media vm-media--${Media}`} src={src} controls preload="auto" />
      </div>
    </div>,
    document.body,
  )
}
