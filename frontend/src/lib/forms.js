// Small decisions behind the HR forms, kept pure so they can be tested without a browser.

/** The structure the phase panel should show: unsaved local edits win over a server refresh. */
export const syncedStructure = (local, incoming, dirty) => (dirty ? local : incoming)

/** window.prompt returns null on Cancel (and '' on an empty OK): only null means "do nothing". */
export const promptCancelled = (value) => value === null

/** A fetched mail template may replace subject/body only if HR has not typed in them. */
export const templateApplies = (edited) => !edited
