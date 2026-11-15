import { useEffect, useRef } from 'react'
import { bindTextarea } from '@/utils/notepadSync.js'

const INDENT = '    '

// Tab indents instead of leaving the editor (the input event keeps the
// notepad in step).
function indentOnTab(event) {
  if (event.key !== 'Tab' || event.shiftKey || event.altKey || event.ctrlKey || event.metaKey) return
  event.preventDefault()
  const el = event.currentTarget
  el.setRangeText(INDENT, el.selectionStart, el.selectionEnd, 'end')
  el.dispatchEvent(new Event('input', { bubbles: true }))
}

// The shared notepad of a human-led call (SOW-13 P9): a plain textarea bound
// to the call's NotepadSync — both sides type, every browser sees it live.
// Wrapped in data-proctor-allow: typing and shortcuts here are the work.
export default function NotepadEditor({ sync, onLocalChange, placeholder }) {
  const ref = useRef(null)
  const changeRef = useRef(onLocalChange)

  useEffect(() => {
    changeRef.current = onLocalChange
  }, [onLocalChange])

  useEffect(() => {
    if (!sync || !ref.current) return undefined
    return bindTextarea(sync, ref.current, { onLocalChange: (value) => changeRef.current?.(value) })
  }, [sync])

  return (
    <div className="call-notepad-wrap" data-proctor-allow="">
      <textarea
        ref={ref}
        className="call-notepad"
        spellCheck={false}
        autoComplete="off"
        autoCorrect="off"
        autoCapitalize="off"
        placeholder={placeholder}
        onKeyDown={indentOnTab}
        aria-label="Shared notepad"
      />
    </div>
  )
}
