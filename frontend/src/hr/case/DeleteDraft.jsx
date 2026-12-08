// "Delete draft": removes a case nothing was sent for yet (case.deletable: every phase a draft, never mailed or
// started, no decision), after HR confirms. The server checks again: 409 case_not_draft once a phase went out.
import { useState } from 'react'
import { errText, hr } from '../../lib/api.js'
import { Button, useToast } from '../../components/ui.jsx'
import { useT } from '../../i18n/I18nProvider.jsx'

export default function DeleteDraft({ c, onDeleted }) {
  const toast = useToast()
  const { t } = useT()
  const [busy, setBusy] = useState(false)

  async function remove(e) {
    e.stopPropagation() // a list row opens the case on click
    if (!window.confirm(t('hr.delete.confirm', { name: c.candidate_name }))) return
    setBusy(true)
    try {
      await hr.del(`/cases/${c.id}`)
      toast(t('hr.delete.done'))
      onDeleted?.()
    } catch (err) {
      toast(errText(err, t), true) // case_not_draft has its own errors.<code> text
      setBusy(false)
    }
  }

  return (
    <Button variant="danger" size="sm" loading={busy} onClick={remove}
      title={t('hr.delete.title')}>
      {t('hr.delete.button')}
    </Button>
  )
}
