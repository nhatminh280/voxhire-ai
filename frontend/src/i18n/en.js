// English dictionary. Plain JS (no JSX / browser globals) so tests can import it.
export default {
  common: {
    save: 'Save', cancel: 'Cancel', close: 'Close', back: 'Back', next: 'Next', loading: 'Loading…',
    language: 'Language', langToggle: 'Switch language',
  },
  nav: {
    candidates: 'Candidates', new: 'New', bank: 'Bank', account: 'Account', signOut: 'Sign out', mailInbox: 'mail inbox ↗',
  },
  errors: {
    proposed_time_out_of_range: 'The proposed time is outside the allowed window.',
    limit_reached: 'The limit has been reached.',
    already_started: 'This has already started.',
    not_invited: 'You are not invited to this session.',
    request_open: 'A request is already open.',
    room_full: 'The room is full.',
    link_revoked: 'This link is no longer valid.',
    case_not_draft: 'This case is no longer a draft.',
    oa_grading_pending: 'The online assessment is still being graded.',
    wrong_phase_type: 'This link does not belong to this phase.',
    language_not_allowed: 'This language is not allowed for this case.',
  },
}
