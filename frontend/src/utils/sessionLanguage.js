// The session language on the candidate's screen. HR picks English or
// Vietnamese when creating the interview; the backend stores exactly 'en' /
// 'vi' and every candidate-facing string of the live room follows it (the
// HR pages stay in English, like the rest of the dashboard).

export function sessionLang(value) {
  return String(value || '').trim().toLowerCase().startsWith('vi') ? 'vi' : 'en'
}

const ROOM_TEXT = {
  en: {
    warnings: 'Warnings',
    warningsHint: (max) => (max
      ? `Every detected violation adds one warning. At ${max} warnings the interview ends automatically.`
      : 'Every detected violation adds one warning. Too many warnings end the interview automatically.'),
    question: 'Question',
    nowAsking: 'Now asking',
    kinds: { intro: 'Intro', quiz: 'Quiz', qa: 'Q&A', coding: 'Coding', wrapup: 'Wrap-up' },
  },
  vi: {
    warnings: 'Cảnh báo',
    warningsHint: (max) => (max
      ? `Mỗi vi phạm bị phát hiện tính một cảnh báo. Đủ ${max} cảnh báo, buổi phỏng vấn tự kết thúc.`
      : 'Mỗi vi phạm bị phát hiện tính một cảnh báo. Quá nhiều cảnh báo, buổi phỏng vấn tự kết thúc.'),
    question: 'Câu',
    nowAsking: 'Đang hỏi',
    kinds: { intro: 'Mở đầu', quiz: 'Trắc nghiệm', qa: 'Hỏi đáp', coding: 'Lập trình', wrapup: 'Kết thúc' },
  },
}

export function roomText(language) {
  return ROOM_TEXT[sessionLang(language)]
}
