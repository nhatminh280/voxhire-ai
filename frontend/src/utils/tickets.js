// Support tickets ("Báo lỗi", SOW-05, task 5.4): categories, labels, and the
// diagnostics the candidate page attaches. Pure, so node:test covers it.

export const TICKET_CATEGORIES = ['audio', 'video', 'editor', 'ai_not_responding', 'connection', 'other']
// The candidate cannot answer: an AI-led session pauses until they continue.
const BLOCKING = new Set(['audio', 'video', 'editor'])

const LABELS = {
  en: {
    audio: 'Microphone / sound', video: 'Camera', editor: 'Code editor',
    ai_not_responding: 'The AI does not respond', connection: 'Connection', other: 'Something else',
  },
  vi: {
    audio: 'Micro / âm thanh', video: 'Camera', editor: 'Trình soạn code',
    ai_not_responding: 'AI không phản hồi', connection: 'Kết nối mạng', other: 'Vấn đề khác',
  },
}

const TEXT = {
  en: {
    button: 'Report a problem', title: 'What went wrong?', placeholder: 'Describe it in a few words (optional)',
    send: 'Send', cancel: 'Cancel', sent: 'Sent — HR has been told.',
    sentBlocking: 'Sent — the interview is paused. Press "Continue" when it works again.',
    failed: 'Could not send. Please try again.', limit: 'You have sent the maximum number of reports.',
    continue: 'Continue',
  },
  vi: {
    button: 'Báo lỗi', title: 'Bạn gặp vấn đề gì?', placeholder: 'Mô tả ngắn (không bắt buộc)',
    send: 'Gửi', cancel: 'Huỷ', sent: 'Đã gửi — HR đã được báo.',
    sentBlocking: 'Đã gửi — buổi phỏng vấn tạm dừng. Bấm "Tiếp tục" khi đã khắc phục.',
    failed: 'Chưa gửi được. Bạn thử lại nhé.', limit: 'Bạn đã gửi tối đa số lần báo lỗi.',
    continue: 'Tiếp tục',
  },
}

function lang(language) {
  return String(language || '').toLowerCase().startsWith('vi') ? 'vi' : 'en'
}

export function categoryLabel(category, language) {
  return LABELS[lang(language)][category] ?? category
}

export function ticketText(language) {
  return TEXT[lang(language)]
}

export function isBlocking(category) {
  return BLOCKING.has(category)
}

// What the page knows about the device and the call — no CV, no answers.
export function ticketDiagnostics({ userAgent, livekitStatus, reconnects, mode, micMuted, online } = {}) {
  const out = {}
  if (userAgent) out.browser = String(userAgent).slice(0, 300)
  if (livekitStatus) out.connection = livekitStatus
  if (Number.isInteger(reconnects)) out.reconnects = reconnects
  if (mode) out.screen = mode
  if (typeof micMuted === 'boolean') out.mic_muted = micMuted
  if (typeof online === 'boolean') out.online = online
  return out
}
