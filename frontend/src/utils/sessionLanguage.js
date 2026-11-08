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
    kinds: { intro: 'Intro', quiz: 'Quiz', qa: 'Q&A', coding: 'Coding', wrapup: 'Wrap-up', closing: 'Your questions' },
    lockedTitle: 'This interview is open somewhere else',
    lockedBody: 'Your interview is already running in another tab or on another device. Only one can be open at a time.',
    takeOver: 'Continue here instead',
    lockedHint: 'The other tab or device will be closed.',
    supersededTitle: 'The interview moved to another tab',
    supersededBody: 'You continued the interview in another tab or on another device, so this one was closed. You can close this page.',
  },
  vi: {
    warnings: 'Cảnh báo',
    warningsHint: (max) => (max
      ? `Mỗi vi phạm bị phát hiện tính một cảnh báo. Đủ ${max} cảnh báo, buổi phỏng vấn tự kết thúc.`
      : 'Mỗi vi phạm bị phát hiện tính một cảnh báo. Quá nhiều cảnh báo, buổi phỏng vấn tự kết thúc.'),
    question: 'Câu',
    nowAsking: 'Đang hỏi',
    kinds: { intro: 'Mở đầu', quiz: 'Trắc nghiệm', qa: 'Hỏi đáp', coding: 'Lập trình', wrapup: 'Kết thúc', closing: 'Bạn hỏi lại' },
    lockedTitle: 'Buổi phỏng vấn đang mở ở nơi khác',
    lockedBody: 'Buổi phỏng vấn của bạn đang chạy ở một tab hoặc thiết bị khác. Mỗi lúc chỉ được mở ở một nơi.',
    takeOver: 'Tiếp tục ở đây',
    lockedHint: 'Tab hoặc thiết bị kia sẽ bị đóng.',
    supersededTitle: 'Buổi phỏng vấn đã chuyển sang nơi khác',
    supersededBody: 'Bạn đã tiếp tục buổi phỏng vấn ở một tab hoặc thiết bị khác nên trang này đã đóng. Bạn có thể đóng trang này.',
  },
}

export function roomText(language) {
  return ROOM_TEXT[sessionLang(language)]
}
