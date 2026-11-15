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
    warningsHint: 'Every detected violation is counted and recorded for review. The interview continues normally.',
    question: 'Question',
    nowAsking: 'Now asking',
    kinds: { intro: 'Intro', quiz: 'Quiz', qa: 'Q&A', coding: 'Coding', wrapup: 'Wrap-up', closing: 'Your questions' },
    lockedTitle: 'This interview is open somewhere else',
    lockedBody: 'Your interview is already running in another tab or on another device. Only one can be open at a time.',
    takeOver: 'Continue here instead',
    lockedHint: 'The other tab or device will be closed.',
    supersededTitle: 'The interview moved to another tab',
    supersededBody: 'You continued the interview in another tab or on another device, so this one was closed. You can close this page.',
    pausedTitle: 'The interview is paused',
    pausedBody: 'We are reconnecting. Please stay on this page — you will continue from the same question.',
    shownTextTitle: 'Question (shown because the audio failed)',
    dismiss: 'Close',
    answerDone: 'I have finished answering',
    answerDoneHint: 'or press Space',
    preparingTitle: 'Your interview is being prepared',
    preparingBody: 'The questions are still being prepared. Please try again in a minute.',
    retry: 'Try again',
    timeLeft: 'Time left',
    timeUp: 'Time is up — your work was submitted.',
  },
  vi: {
    warnings: 'Cảnh báo',
    warningsHint: 'Mỗi vi phạm bị phát hiện được đếm và ghi lại để xem xét. Buổi phỏng vấn vẫn tiếp tục bình thường.',
    question: 'Câu',
    nowAsking: 'Đang hỏi',
    kinds: { intro: 'Mở đầu', quiz: 'Trắc nghiệm', qa: 'Hỏi đáp', coding: 'Lập trình', wrapup: 'Kết thúc', closing: 'Bạn hỏi lại' },
    lockedTitle: 'Buổi phỏng vấn đang mở ở nơi khác',
    lockedBody: 'Buổi phỏng vấn của bạn đang chạy ở một tab hoặc thiết bị khác. Mỗi lúc chỉ được mở ở một nơi.',
    takeOver: 'Tiếp tục ở đây',
    lockedHint: 'Tab hoặc thiết bị kia sẽ bị đóng.',
    supersededTitle: 'Buổi phỏng vấn đã chuyển sang nơi khác',
    supersededBody: 'Bạn đã tiếp tục buổi phỏng vấn ở một tab hoặc thiết bị khác nên trang này đã đóng. Bạn có thể đóng trang này.',
    pausedTitle: 'Buổi phỏng vấn đang tạm dừng',
    pausedBody: 'Hệ thống đang kết nối lại. Bạn vui lòng ở lại trang này — buổi sẽ tiếp tục từ đúng câu đang dở.',
    shownTextTitle: 'Câu hỏi (hiển thị vì âm thanh gặp sự cố)',
    dismiss: 'Đóng',
    answerDone: 'Tôi đã trả lời xong',
    answerDoneHint: 'hoặc nhấn phím Space',
    preparingTitle: 'Buổi phỏng vấn đang được chuẩn bị',
    preparingBody: 'Câu hỏi vẫn đang được chuẩn bị. Bạn vui lòng thử lại sau một phút.',
    retry: 'Thử lại',
    timeLeft: 'Thời gian còn lại',
    timeUp: 'Hết giờ — bài làm đã được nộp.',
  },
}

export function roomText(language) {
  return ROOM_TEXT[sessionLang(language)]
}
