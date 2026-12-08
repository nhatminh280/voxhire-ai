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
    gate_closed: 'The previous phase has no Pass yet.',
    need_jd_or_cv: 'Add and save a JD or CV in the case first so the AI can suggest questions.',
    hold_cannot_complete: 'A case on hold cannot be completed.',
  },

  phase: {
    oa: 'Online assessment', screening: 'Screening', interview: 'Interview',
  },
  state: {
    not_set_up: 'Not set up', ready: 'Ready', invited: 'Invited', expired: 'Expired', in_progress: 'In progress', evaluating: 'Evaluating',
    done: 'Done', canceled: 'Canceled', skipped: 'Skipped',
  },
  mail: {
    sent: 'sent', sending: 'sending', failed: 'failed', skipped: 'skipped (open link)', not_sent: 'not sent', unknown: 'unknown',
  },
  notify: {
    scheduled: 'The session is scheduled.', late_join: 'The candidate joined late.', joined_early: 'The candidate is in the waiting room; the device check starts before the scheduled time.',
    disconnected: 'The candidate left the room; waiting for them to come back.', candidate_back: 'The candidate reopened the link; the session still waits for your decision.',
    rejoined: 'The candidate is back in the room.', needs_decision: 'Waiting for your decision.', hr_timeout: 'No decision was made in time; the session was closed.',
    rescheduled: 'The session was rescheduled.', ai_degraded: 'An AI component reported an error; the session continues.',
    agent_failed: 'The AI interviewer reported an error.', worker_lost: 'The AI interviewer lost its connection to the room.',
    rescore_failed: 'Grading again failed; the previous report is kept.', evaluation_failed: 'Grading failed: choose to grade again or cancel.',
    needs_review: 'Flagged episodes need a review on video.', report_ready: 'The report is ready.', episode: 'A suspected-cheating episode was recorded.',
    canceled: 'The session was canceled.', interviewer_joined: 'An interviewer joined the room.', interviewer_left: 'An interviewer left the room.',
  },
  hr: {
    decision: {
      hire: 'Hire', reject: 'Reject', hold: 'Hold', pass: 'Pass', fail: 'Fail',
    },
    difficulty: {
      easy: 'easy', medium: 'medium', hard: 'hard',
    },
    tag: {
      qa: 'QA', behavioral: 'Behavioral',
    },
    timerWarning: {
      '2m_left': '2 min left',
    },
    login: {
      console: 'HR console', title: 'Sign in', email: 'Email', password: 'Password', hint: 'One HR account per platform. Interviewers and candidates join through the links they receive by mail.',
    },
    account: {
      caps: 'Account', title: 'The HR account', changePassword: 'Change password', current: 'Current', new: 'New (at least 8 characters)',
      changed: 'Password changed', forgot: 'Forgot it? On the server:',
    },
    delete: {
      button: 'Delete draft', title: 'Delete this draft case: nothing has been sent for it yet', confirm: 'Delete the draft case of {name}? Its phases and content are removed. Nothing was sent to anyone yet. This cannot be undone.',
      done: 'Draft case deleted',
    },
    list: {
      caps: 'Pipeline', title: 'Candidates', search: 'Search name, email, phone, position…', new: '+ New candidate', fAll: 'All',
      fAction: 'Needs my action · {n}', fOpen: 'Open', fDone: 'Completed', empty: 'No candidates here yet.', addFirst: 'Add the first one →',
      col: {
        candidate: 'Candidate', position: 'Position', phase: 'Phase', next: 'Next', integrity: 'Integrity', decision: 'Decision',
      },
      phaseTitle: 'Phase {n}: {state}', needsAttention: 'Needs attention', confirmed: '{n} confirmed', unreviewed: '{n} unreviewed',
      completedPill: '{decision} · completed', draftPill: '{decision} (draft)',
      needs: {
        reschedule_requested: 'reschedule requested', evaluation_pending: 'evaluation pending', expired: 'invite expired',
        decision_missing: 'decision missing', outcome_mail_failed: 'outcome mail failed', ai_needs_hr: 'AI screening paused',
      },
    },
    setup: {
      locked: 'locked', rescheduleRequested: 'reschedule requested', toastReschedule: 'A candidate asked for another time',
      toastReport: 'A phase report is ready', back: '← All candidates', newCandidate: 'New candidate', completedPill: 'completed · {decision}',
      finalReport: 'Final report ▸', saveToUnlock: 'Save the candidate to unlock the three phases.',
    },
    bank: {
      editCaps: 'Edit → new draft version', saveDraft: 'Save draft', draftSaved: 'Draft saved — approve it from the preview',
      fTitle: 'Title', fTopic: 'Topic', fDifficulty: 'Difficulty', fQuestion: 'Question (Markdown)', fStatement: 'Statement (Markdown) — tests and starters are edited in data/bank/coding.json + the validator',
      caps: 'Question bank', intro: 'Generated by the team (script + validator + two-person review), synced on deploy. Edits here are drafts until approved.',
      filter: 'Filter…', kCoding: 'Coding', kQuiz: 'Quiz', kSets: 'Screening sets', sApproved: 'Approved', sDraft: 'Drafts',
      sRetired: 'Retired', setCaps: '{language} · {n} questions', empty: 'Nothing here.', preview: 'preview', edit: 'edit',
      approve: 'approve', approved: 'Approved',
    },
    cand: {
      capsNew: 'New candidate', caps: 'Candidate', titleNew: 'Who are we interviewing?', title: 'Details', flagged: 'confirmed flag before',
      before: 'interviewed before ▸', name: 'Full name', email: 'Email', phone: 'Phone', position: 'Position', positionPh: 'Backend Engineer',
      language: 'Language of the case', langEn: 'English', langVi: 'Tiếng Việt', docs: 'JD / CV (optional)', saveCreate: 'Save & create phases',
      jd: 'Job description', cv: 'CV (paste text or load a file)', whatJd: 'JD', whatCv: 'CV', created: 'Candidate saved — the three phases are ready',
      saved: 'Saved',
    },
    dup: {
      caps: 'Duplicate check', title: { one: 'This person was interviewed before ({n} earlier application)', other: 'This person was interviewed before ({n} earlier applications)' },
      confirmedPill: 'confirmed', flaggedPre: 'Flagged for possible cheating,', flaggedBold: 'confirmed by HR', flaggedPost: { one: 'in {n} earlier interview.', other: 'in {n} earlier interviews.' },
      unreviewedPill: 'unreviewed', unreviewedText: { one: '{n} integrity signal not reviewed yet — these are not cheating until HR confirms them.', other: '{n} integrity signals not reviewed yet — these are not cheating until HR confirms them.' },
      matched: 'matched on {by}',
      match: {
        email: 'email', phone: 'phone',
      },
      thPosition: 'Position', thMonth: 'Month', thStatus: 'Status', thDecision: 'Decision', thIntegrity: 'Integrity', reached: 'reached P{n}',
      open: 'open ▸', whyDifferent: 'Why is this a different person? (required, logged)', whyPlaceholder: 'e.g. shared family phone number',
      differentBtn: 'Different person…', createDifferent: 'Create as a different person', same: 'Same person — continue',
      sameAs: 'Same as {name}',
    },
    file: {
      load: 'Load from file', hint: 'PDF, DOCX or TXT, read in your browser (the file is not uploaded)', replace: 'Replace the {what} text with the text of "{name}"?',
      read: '{what} read from {name}: {chars} characters. Check it before saving.', readCut: '{what} read from {name}: {chars} characters (cut to the first {max}). Check it before saving.',
    },
    docError: {
      too_large: 'The file is larger than {mb} MB.', unsupported: 'Only PDF, DOCX and TXT files can be read. Save the file as PDF or DOCX, or paste the text.',
      old_word: 'Old Word files (.doc) cannot be read. Save it as .docx or PDF, or paste the text.', scanned: 'This PDF has no text layer (a scanned image). Paste the text by hand.',
      empty: 'No text was found in this file. Paste the text by hand.', encrypted: 'This PDF is password-protected. Remove the password or paste the text.',
      unknown: 'The file could not be read. Paste the text by hand.',
    },
    complete: {
      caps: 'Close the case', title: 'Complete…', replaceMail: 'You edited the mail. Replace it with the template for the new decision?',
      done: 'Case completed · mail {status}', sendBtn: 'Complete & send', noMailBtn: 'Complete without mail', decision: 'Decision',
      holdNote: 'Hold is not an outcome — it has no Complete.', note: 'Internal note (never mailed)', noteRequired: 'Internal note (required, never mailed)',
      alreadySent: 'An outcome mail was already sent on {when}.', template: 'template', to: 'To:', noEmail: '— no email on the case',
      subject: 'Subject', body: 'Body (exactly what will be sent — no scores, AI text or integrity data)', sendMail: 'Send the mail to the candidate',
      sendMailHint: '(untick if already told by phone — logged)',
    },
    preview: {
      capsQuiz: 'Quiz · as the candidate sees it', capsCoding: 'Coding · as the candidate sees it', answer: 'answer', why: 'why',
      tests: '{tests} tests · {hidden} hidden · ~{min} min',
    },
    picker: {
      allTopics: 'All topics', anyLevel: 'Any level', selected: '{n} selected',
    },
    oa: {
      quizItems: 'Quiz items', codingTasks: 'Coding tasks', minutes: 'minutes', weights: 'Weights · quiz {quiz}% / coding {coding}%',
      languages: 'Languages the candidate may use',
    },
    proctoring: {
      label: 'Proctoring profile', hint: 'Signals are evidence for HR — they never stop the session.', standard: 'Standard',
      strict: 'Strict', off: 'Off',
    },
    screening: {
      locked: 'The questions are locked now, so the AI suggestions were not added', suggestFailed: 'The AI could not suggest questions right now. Try again in a moment.',
      noGaze: 'In Phase 2, looking away or down is listed for HR but never counted: people look away to think while they talk.',
      questions: 'Questions · {n} · ~{min} min', followups: 'Follow-ups: up to', loadSet: 'Load a bank set…', suggest: 'AI suggest',
      suggesting: 'Suggesting…', add: '+ Add', qPlaceholder: 'Question as spoken / shown', details: 'Details', up: 'Up',
      remove: 'Remove', expected: 'What a good answer covers (AI rubric, never shown to the candidate)', mustAsk: 'Must ask',
      aiFollowUp: 'AI may follow up', estMinutes: 'Estimated minutes', none: 'No questions yet — load the “Introduction” set or add your own.',
    },
    interview: {
      noSetup: 'No setup beforehand.', panel: 'One panel call with up to 4 interviewers. Inside the call, interviewers switch between',
      and: 'and', coding: 'Coding', station1: '; each switch or new problem opens a', station: 'station', station2: 'automatically (shared Monaco notepad, notes and scorecards per interviewer).',
    },
    panel: {
      phase: 'Phase {n}', phaseTitle: 'Phase {n} · {title}', rescheduleRequested: 'reschedule requested', newDateTime: 'New date & time (Asia/Ho_Chi_Minh)',
      notProctored: 'not proctored', saved: 'Content saved', interviewer: 'Interviewer', modeAi: 'AI', modeHuman: 'Human',
      aiLockedTitle: 'AI-led screening: the AI is the interviewer, so it cannot be switched off', aiTitle: 'AI evaluation report + AI vision proctoring for this phase',
      aiAssist: 'AI assistance', aiRequired: '(required in AI mode)', on: 'on', off: 'off', automated: 'automated', aiLed: 'AI-led',
      humanLed: 'human-led', unsaved: 'unsaved changes', saveContent: 'Save content', locked: 'Content is locked after the invite. To change it, cancel and invite again.',
    },
    timeline: {
      title: 'Change timeline', asRequested: 'As you requested: {reason}', candidate: 'candidate', changed: 'Timeline changed — a new candidate link was mailed',
      overlap: 'Warning: overlaps phase {phases}', save: 'Save new time', proposed: 'Times the candidate proposed', reason: 'Reason (included in the mail, optional)',
      notify: 'Notify everyone', note: 'The old candidate link stops working (“replaced”). Later phases are not moved.',
    },
    skip: {
      title: 'Skip {title}', button: 'Skip phase', reason: 'Reason (required — shown on the stepper and the final report)',
    },
    schedule: {
      sent: 'Invites sent', confirmOverride: 'Phase {n} has no Pass yet. Send this invite anyway? (logged as an override)',
      time: 'Time', start: 'Start (Asia/Ho_Chi_Minh)', minutes: 'Minutes', oaDuration: '{min} min (from the OA parts) · window 24 h',
      invite: 'Done & Send invite', skip: 'Skip phase…', windowPassed: 'window passed, never started', confirmCancel: 'Cancel this phase and mail everyone?',
      canceled: 'Canceled', skipShort: 'Skip…', extendPrompt: 'Add how many minutes?', extended: '+{min} min', extend: 'Extend time',
      confirmFinalize: 'Submit the test now?', confirmEnd: 'End this session now?', finalize: 'Finalize', end: 'End', ended: 'Ended',
      skipped: 'Skipped — {reason}', unskip: 'Un-skip', gateWarn: 'Phase {n} has no Pass yet — sending now asks for an override (soft gate).',
    },
    request: {
      pick: 'Pick a time', notePrompt: 'Note to the candidate (optional)', kept: 'Kept the time — candidate mailed', keep: 'Keep the time',
    },
    people: {
      links: 'Links', candidate: 'Candidate', minted: 'minted on “Done & Send invite”', observers: 'Observers', interviewers: 'Interviewers',
      hiddenOa: 'OA: hidden, watch only', hiddenAi: 'AI mode: hidden, watch only', join: 'Join as interviewer ↗', openLink: 'open link',
      joined: '{name} joined', resend: 'resend', resent: 'New link sent; the old one stopped working', revoke: 'revoke',
      confirmRevoke: 'Revoke this link?', revoked: 'Revoked', addPlaceholder: 'add emails, comma separated', add: '+ add',
      addedInvited: 'Invited — mails sent', addedLater: 'Added — mailed with the invite', labelPrompt: 'Label for the open link (e.g. “Team lead”)',
      addOpen: '+ open link',
    },
    ai: {
      caps: 'AI interviewer', rescheduleTitle: 'Reschedule the AI session', send: 'Send', confirmCancel: 'Cancel this AI session?',
      sent: '{choice} — sent', refused: 'Refused: {why}', listen: 'Listen live ↗', notices: 'AI notices ({n})',
    },
    aiState: {
      scheduled: 'waiting for the candidate', precheck: 'mic check', in_qa: 'asking questions', in_closing: 'candidate\'s questions',
      disconnected: 'candidate left — waiting 5 min', awaiting_hr: 'paused — your decision', evaluating: 'grading', completed: 'graded',
      failed: 'grading failed — your decision', canceled: 'canceled',
    },
    aiReason: {
      no_show: 'The candidate did not join.', precheck_failed: 'The microphone check did not pass in 15 minutes.', candidate_left: 'The candidate left and did not come back in 5 minutes.',
      worker_lost: 'The AI interviewer lost its connection.', evaluation_failed: 'The AI could not grade the session.',
      agent_failed: 'The AI interviewer failed during the session.',
    },
    aiChoice: {
      continue: 'Continue', continueHint: 'Let the candidate resume where they stopped (a new 5-minute window).', score_partial: 'Grade what we have',
      score_partialHint: 'Close the session and grade the answers so far.', reschedule: 'Reschedule', rescheduleHint: 'Pick a new time; the candidate keeps the same link.',
      rescore: 'Grade again', rescoreHint: 'Run the AI grading again.', cancel: 'Cancel', cancelHint: 'Cancel this AI session.',
    },
    results: {
      title: 'Results', decided: 'Phase {n}: {decision}', evaluating: 'Evaluating — the report usually takes under a minute.',
      autoScore: 'Automatic score', aiScore: 'AI score', score: 'Score', quiz: 'Quiz', coding: 'Coding', hint: 'Hint:',
      aiOff: 'AI assistance off', openReport: 'Open the phase report ▸', evalLabel: 'HR evaluation (required for Pass / Fail)',
      evalPlaceholder: 'Your evaluation of this phase…', scheduleNext: 'Schedule Phase {n} →', finalReport: 'Final report →',
      closeCase: 'Close case…',
    },
  },
}
