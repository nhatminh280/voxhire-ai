// Multi-problem coding part (D2, issue #7): candidate-facing labels, by
// session language. Vietnamese wording follows the D2 requirement doc
// (docs/orchestrator/yeu-cau-phan-lam-bai.md §4).

const LABELS = {
  vi: {
    problem: (i, n) => `Bài ${i}/${n}`,
    asking: 'Đã nộp bài này. Agent đang hỏi về lời giải.',
    timeLeft: 'Thời gian còn lại',
    submit: 'Nộp bài này',
    confirm: 'Nộp bài này? Sau khi nộp, bài sẽ bị khoá và không sửa được nữa.',
  },
  en: {
    problem: (i, n) => `Problem ${i}/${n}`,
    asking: 'Submitted. The interviewer is asking about your solution.',
    timeLeft: 'Time left',
    submit: 'Submit this problem',
    confirm: 'Submit this problem? It becomes read-only once submitted.',
  },
}

export function problemLabels(language) {
  return (language ?? '').toLowerCase().startsWith('vi') ? LABELS.vi : LABELS.en
}
