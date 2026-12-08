// Small decisions behind the HR forms, kept pure so they can be tested without a browser.

/** The structure the phase panel should show: unsaved local edits win over a server refresh. */
export const syncedStructure = (local, incoming, dirty) => (dirty ? local : incoming)

/** window.prompt returns null on Cancel (and '' on an empty OK): only null means "do nothing". */
export const promptCancelled = (value) => value === null

/** A fetched mail template may replace subject/body only if HR has not typed in them. */
export const templateApplies = (edited) => !edited

/** Changing Hire/Reject over a mail HR has edited: only an explicit OK replaces it, otherwise the decision stays. */
export const decisionSwitch = (edited, confirmed) => (!edited || confirmed ? 'apply' : 'keep')

/** A datetime-local value (Vietnam time) that is filled in and after `now`. */
export const isFutureLocalInput = (value, now = Date.now()) => {
  if (!value) return false
  const t = new Date(value + ':00Z').getTime() - 7 * 3600e3
  return Number.isFinite(t) && t > now
}

// The HR case form's first values: an existing case as saved, a new case in the HR's UI language.
export const initialForm = (data, lang) => ({
  name: data?.candidate_name || '', email: data?.candidate_email || '', phone: data?.candidate_phone || '',
  position: data?.position || '', language: data?.language || lang, jd_text: data?.jd_text || '', cv_text: data?.cv_text || '',
})
