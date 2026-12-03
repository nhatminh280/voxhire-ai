// "Delete draft": removes a case nothing was sent for yet (case.deletable: every phase a draft, never mailed or
// started, no decision), after HR confirms. The server checks again: 409 case_not_draft once a phase went out.
import { useState } from 'react'
import { errText, hr } from '../../lib/api.js'
import { Button, useToast } from '../../components/ui.jsx'

export default function DeleteDraft({ c, onDeleted }) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)

  async function remove(e) {
    e.stopPropagation() // a list row opens the case on click
    if (!window.confirm(`Delete the draft case of ${c.candidate_name}? Its phases and content are removed. `
      + 'Nothing was sent to anyone yet. This cannot be undone.')) return
    setBusy(true)
    try {
      await hr.del(`/cases/${c.id}`)
      toast('Draft case deleted')
      onDeleted?.()
    } catch (err) {
      toast(err?.detail === 'case_not_draft'
        ? 'A phase of this case has already been sent, so it cannot be deleted.'
        : errText(err), true)
      setBusy(false)
    }
  }

  return (
    <Button variant="danger" size="sm" loading={busy} onClick={remove}
      title="Delete this draft case: nothing has been sent for it yet">
      Delete draft
    </Button>
  )
}
