// Vietnamese dictionary; must keep exactly the same keys as en.js (enforced by i18nKeys.test.js).
export default {
  common: {
    save: 'Lưu', cancel: 'Hủy', close: 'Đóng', back: 'Quay lại', next: 'Tiếp theo', loading: 'Đang tải…',
    language: 'Ngôn ngữ', langToggle: 'Đổi ngôn ngữ',
  },
  nav: {
    candidates: 'Ứng viên', new: 'Tạo mới', bank: 'Ngân hàng', account: 'Tài khoản', signOut: 'Đăng xuất', mailInbox: 'hộp thư ↗',
  },
  errors: {
    proposed_time_out_of_range: 'Thời gian đề xuất nằm ngoài khoảng cho phép.',
    limit_reached: 'Đã đạt giới hạn cho phép.',
    already_started: 'Phần này đã bắt đầu.',
    not_invited: 'Bạn chưa được mời tham gia phiên này.',
    request_open: 'Đã có một yêu cầu đang chờ xử lý.',
    room_full: 'Phòng đã đầy.',
    link_revoked: 'Liên kết này không còn hiệu lực.',
    case_not_draft: 'Hồ sơ này không còn ở trạng thái nháp.',
    oa_grading_pending: 'Bài đánh giá trực tuyến đang được chấm.',
    wrong_phase_type: 'Liên kết này không thuộc giai đoạn này.',
    language_not_allowed: 'Ngôn ngữ này không được phép cho hồ sơ này.',
    gate_closed: 'Giai đoạn trước chưa có kết quả Đạt.',
    need_jd_or_cv: 'Hãy thêm và lưu JD hoặc CV trong hồ sơ trước để AI có thể gợi ý câu hỏi.',
    hold_cannot_complete: 'Hồ sơ đang giữ lại thì không thể hoàn tất.',
  },

  phase: {
    oa: 'Bài đánh giá trực tuyến', screening: 'Sàng lọc', interview: 'Phỏng vấn',
  },
  state: {
    not_set_up: 'Chưa thiết lập', ready: 'Sẵn sàng', invited: 'Đã mời', expired: 'Hết hạn', in_progress: 'Đang diễn ra',
    evaluating: 'Đang đánh giá', done: 'Hoàn tất', canceled: 'Đã hủy', skipped: 'Đã bỏ qua',
  },
  mail: {
    sent: 'đã gửi', sending: 'đang gửi', failed: 'gửi lỗi', skipped: 'bỏ qua (liên kết mở)', not_sent: 'không gửi', unknown: 'không rõ',
  },
  notify: {
    scheduled: 'Buổi phỏng vấn đã được xếp lịch.', late_join: 'Ứng viên vào trễ.', joined_early: 'Ứng viên đang ở phòng chờ; bước kiểm tra thiết bị sẽ bắt đầu trước giờ hẹn.',
    disconnected: 'Ứng viên đã rời phòng; đang chờ ứng viên vào lại.', candidate_back: 'Ứng viên đã mở lại liên kết; buổi phỏng vấn vẫn chờ quyết định của bạn.',
    rejoined: 'Ứng viên đã vào lại phòng.', needs_decision: 'Đang chờ quyết định của bạn.', hr_timeout: 'Chưa có quyết định trong thời hạn nên buổi phỏng vấn đã được đóng.',
    rescheduled: 'Buổi phỏng vấn đã được hẹn lại.', ai_degraded: 'Một thành phần AI báo lỗi; buổi phỏng vấn vẫn tiếp tục.',
    agent_failed: 'Người phỏng vấn AI báo lỗi.', worker_lost: 'Người phỏng vấn AI mất kết nối với phòng.', rescore_failed: 'Chấm lại không thành công; báo cáo trước đó được giữ nguyên.',
    evaluation_failed: 'Chấm điểm lỗi: hãy chọn chấm lại hoặc hủy.', needs_review: 'Có các đoạn bị gắn cờ cần xem lại trên video.',
    report_ready: 'Báo cáo đã sẵn sàng.', episode: 'Đã ghi nhận một đợt nghi gian lận.', canceled: 'Buổi phỏng vấn đã bị hủy.',
    interviewer_joined: 'Người phỏng vấn đã vào phòng.', interviewer_left: 'Người phỏng vấn đã rời phòng.',
  },
  hr: {
    decision: {
      hire: 'Tuyển', reject: 'Từ chối', hold: 'Giữ lại', pass: 'Đạt', fail: 'Không đạt',
    },
    difficulty: {
      easy: 'dễ', medium: 'trung bình', hard: 'khó',
    },
    tag: {
      qa: 'Hỏi đáp', behavioral: 'Hành vi',
    },
    timerWarning: {
      '2m_left': 'còn 2 phút',
    },
    login: {
      console: 'Cổng HR', title: 'Đăng nhập', email: 'Email', password: 'Mật khẩu', hint: 'Mỗi nền tảng có một tài khoản HR. Người phỏng vấn và ứng viên tham gia qua liên kết nhận được trong email.',
    },
    account: {
      caps: 'Tài khoản', title: 'Tài khoản HR', changePassword: 'Đổi mật khẩu', current: 'Mật khẩu hiện tại', new: 'Mật khẩu mới (ít nhất 8 ký tự)',
      changed: 'Đã đổi mật khẩu', forgot: 'Quên mật khẩu? Chạy trên máy chủ:',
    },
    delete: {
      button: 'Xóa bản nháp', title: 'Xóa hồ sơ nháp này: chưa có gì được gửi đi', confirm: 'Xóa hồ sơ nháp của {name}? Các giai đoạn và nội dung của hồ sơ sẽ bị xóa. Chưa có gì được gửi cho ai. Không thể hoàn tác.',
      done: 'Đã xóa hồ sơ nháp',
    },
    list: {
      caps: 'Quy trình', title: 'Ứng viên', search: 'Tìm theo tên, email, số điện thoại, vị trí…', new: '+ Ứng viên mới',
      fAll: 'Tất cả', fAction: 'Cần tôi xử lý · {n}', fOpen: 'Đang mở', fDone: 'Đã đóng', empty: 'Chưa có ứng viên nào.',
      addFirst: 'Thêm ứng viên đầu tiên →',
      col: {
        candidate: 'Ứng viên', position: 'Vị trí', phase: 'Giai đoạn', next: 'Tiếp theo', integrity: 'Tính trung thực', decision: 'Quyết định',
      },
      phaseTitle: 'Giai đoạn {n}: {state}', needsAttention: 'Cần chú ý', confirmed: '{n} đã xác nhận', unreviewed: '{n} chưa xem',
      completedPill: '{decision} · đã đóng', draftPill: '{decision} (nháp)',
      needs: {
        reschedule_requested: 'yêu cầu hẹn lại', evaluation_pending: 'chờ đánh giá', expired: 'lời mời hết hạn', decision_missing: 'chưa có quyết định',
        outcome_mail_failed: 'gửi mail kết quả lỗi', ai_needs_hr: 'AI sàng lọc đang tạm dừng',
      },
    },
    setup: {
      locked: 'đã khóa', rescheduleRequested: 'yêu cầu hẹn lại', toastReschedule: 'Một ứng viên đề nghị đổi giờ', toastReport: 'Báo cáo giai đoạn đã sẵn sàng',
      back: '← Tất cả ứng viên', newCandidate: 'Ứng viên mới', completedPill: 'đã đóng · {decision}', finalReport: 'Báo cáo cuối ▸',
      saveToUnlock: 'Hãy lưu ứng viên để mở ba giai đoạn.',
    },
    bank: {
      editCaps: 'Sửa → phiên bản nháp mới', saveDraft: 'Lưu nháp', draftSaved: 'Đã lưu nháp — hãy duyệt từ phần xem trước',
      fTitle: 'Tiêu đề', fTopic: 'Chủ đề', fDifficulty: 'Độ khó', fQuestion: 'Câu hỏi (Markdown)', fStatement: 'Đề bài (Markdown) — test và code mẫu được sửa trong data/bank/coding.json và bộ kiểm tra',
      caps: 'Ngân hàng câu hỏi', intro: 'Do nhóm tạo (script + bộ kiểm tra + hai người duyệt), đồng bộ khi triển khai. Các chỉnh sửa ở đây là bản nháp cho đến khi được duyệt.',
      filter: 'Lọc…', kCoding: 'Lập trình', kQuiz: 'Trắc nghiệm', kSets: 'Bộ câu hỏi sàng lọc', sApproved: 'Đã duyệt',
      sDraft: 'Bản nháp', sRetired: 'Đã ngừng dùng', setCaps: '{language} · {n} câu hỏi', empty: 'Chưa có mục nào.', preview: 'xem trước',
      edit: 'sửa', approve: 'duyệt', approved: 'Đã duyệt',
    },
    cand: {
      capsNew: 'Ứng viên mới', caps: 'Ứng viên', titleNew: 'Bạn sắp phỏng vấn ai?', title: 'Chi tiết', flagged: 'từng bị xác nhận gắn cờ',
      before: 'đã phỏng vấn trước đây ▸', name: 'Họ và tên', email: 'Email', phone: 'Số điện thoại', position: 'Vị trí',
      positionPh: 'Kỹ sư Backend', language: 'Ngôn ngữ của hồ sơ', langEn: 'English', langVi: 'Tiếng Việt', docs: 'JD / CV (tùy chọn)',
      saveCreate: 'Lưu và tạo các giai đoạn', jd: 'Mô tả công việc', cv: 'CV (dán văn bản hoặc tải tệp)', whatJd: 'JD',
      whatCv: 'CV', created: 'Đã lưu ứng viên — ba giai đoạn đã sẵn sàng', saved: 'Đã lưu',
    },
    dup: {
      caps: 'Kiểm tra trùng lặp', title: { one: 'Người này đã được phỏng vấn trước đây ({n} lần ứng tuyển trước)', other: 'Người này đã được phỏng vấn trước đây ({n} lần ứng tuyển trước)' },
      confirmedPill: 'đã xác nhận', flaggedPre: 'Bị gắn cờ nghi gian lận,', flaggedBold: 'đã được HR xác nhận', flaggedPost: { one: 'trong {n} buổi phỏng vấn trước.', other: 'trong {n} buổi phỏng vấn trước.' },
      unreviewedPill: 'chưa xem', unreviewedText: { one: '{n} tín hiệu trung thực chưa được xem — chưa phải gian lận cho đến khi HR xác nhận.', other: '{n} tín hiệu trung thực chưa được xem — chưa phải gian lận cho đến khi HR xác nhận.' },
      matched: 'khớp theo {by}',
      match: {
        email: 'email', phone: 'số điện thoại',
      },
      thPosition: 'Vị trí', thMonth: 'Tháng', thStatus: 'Trạng thái', thDecision: 'Quyết định', thIntegrity: 'Tính trung thực',
      reached: 'đến G{n}', open: 'mở ▸', whyDifferent: 'Vì sao đây là người khác? (bắt buộc, có ghi nhật ký)', whyPlaceholder: 'ví dụ: dùng chung số điện thoại gia đình',
      differentBtn: 'Người khác…', createDifferent: 'Tạo như một người khác', same: 'Cùng một người — tiếp tục', sameAs: 'Cùng người với {name}',
    },
    file: {
      load: 'Tải từ tệp', hint: 'PDF, DOCX hoặc TXT, đọc ngay trong trình duyệt (tệp không được tải lên)', replace: 'Thay nội dung {what} bằng nội dung của "{name}"?',
      read: 'Đã đọc {what} từ {name}: {chars} ký tự. Hãy kiểm tra trước khi lưu.', readCut: 'Đã đọc {what} từ {name}: {chars} ký tự (cắt còn {max} ký tự đầu). Hãy kiểm tra trước khi lưu.',
    },
    docError: {
      too_large: 'Tệp lớn hơn {mb} MB.', unsupported: 'Chỉ đọc được tệp PDF, DOCX và TXT. Hãy lưu tệp thành PDF hoặc DOCX, hoặc dán văn bản.',
      old_word: 'Không đọc được tệp Word cũ (.doc). Hãy lưu thành .docx hoặc PDF, hoặc dán văn bản.', scanned: 'PDF này không có lớp văn bản (ảnh quét). Hãy dán văn bản thủ công.',
      empty: 'Không tìm thấy văn bản trong tệp này. Hãy dán văn bản thủ công.', encrypted: 'PDF này được bảo vệ bằng mật khẩu. Hãy gỡ mật khẩu hoặc dán văn bản.',
      unknown: 'Không đọc được tệp. Hãy dán văn bản thủ công.',
    },
    complete: {
      caps: 'Đóng hồ sơ', title: 'Hoàn tất…', replaceMail: 'Bạn đã sửa nội dung mail. Thay bằng mẫu của quyết định mới?',
      done: 'Đã đóng hồ sơ · mail: {status}', sendBtn: 'Hoàn tất và gửi', noMailBtn: 'Hoàn tất, không gửi mail', decision: 'Quyết định',
      holdNote: 'Giữ lại chưa phải kết quả cuối — không có bước Hoàn tất.', note: 'Ghi chú nội bộ (không gửi đi)', noteRequired: 'Ghi chú nội bộ (bắt buộc, không gửi đi)',
      alreadySent: 'Mail kết quả đã được gửi vào {when}.', template: 'mẫu', to: 'Đến:', noEmail: '— hồ sơ chưa có email',
      subject: 'Tiêu đề', body: 'Nội dung (đúng như sẽ gửi — không kèm điểm, nội dung AI hay dữ liệu trung thực)', sendMail: 'Gửi mail cho ứng viên',
      sendMailHint: '(bỏ chọn nếu đã báo qua điện thoại — có ghi nhật ký)',
    },
    preview: {
      capsQuiz: 'Trắc nghiệm · như ứng viên thấy', capsCoding: 'Lập trình · như ứng viên thấy', answer: 'đáp án', why: 'giải thích',
      tests: '{tests} test · {hidden} ẩn · ~{min} phút',
    },
    picker: {
      allTopics: 'Tất cả chủ đề', anyLevel: 'Mọi mức độ', selected: 'Đã chọn {n}',
    },
    oa: {
      quizItems: 'Câu trắc nghiệm', codingTasks: 'Bài lập trình', minutes: 'phút', weights: 'Trọng số · trắc nghiệm {quiz}% / lập trình {coding}%',
      languages: 'Ngôn ngữ ứng viên được dùng',
    },
    proctoring: {
      label: 'Mức giám sát', hint: 'Các tín hiệu chỉ là bằng chứng cho HR — không bao giờ dừng buổi làm bài.', standard: 'Tiêu chuẩn',
      strict: 'Nghiêm ngặt', off: 'Tắt',
    },
    screening: {
      locked: 'Các câu hỏi hiện đã bị khóa nên gợi ý của AI chưa được thêm', suggestFailed: 'AI chưa thể gợi ý câu hỏi lúc này. Vui lòng thử lại sau ít phút.',
      noGaze: 'Ở Giai đoạn 2, việc nhìn đi chỗ khác hoặc nhìn xuống chỉ được liệt kê cho HR chứ không tính điểm: người ta thường nhìn đi để suy nghĩ khi nói.',
      questions: 'Câu hỏi · {n} · ~{min} phút', followups: 'Hỏi thêm: tối đa', loadSet: 'Nạp một bộ câu hỏi từ ngân hàng…',
      suggest: 'AI gợi ý', suggesting: 'Đang gợi ý…', add: '+ Thêm', qPlaceholder: 'Câu hỏi như sẽ nói / hiển thị', details: 'Chi tiết',
      up: 'Lên', remove: 'Xóa', expected: 'Câu trả lời tốt cần có gì (tiêu chí cho AI, không hiển thị cho ứng viên)', mustAsk: 'Bắt buộc hỏi',
      aiFollowUp: 'AI được hỏi thêm', estMinutes: 'Số phút dự kiến', none: 'Chưa có câu hỏi — hãy nạp bộ “Giới thiệu” hoặc tự thêm câu hỏi.',
    },
    interview: {
      noSetup: 'Không cần thiết lập trước.', panel: 'Một cuộc gọi hội đồng tối đa 4 người phỏng vấn. Trong cuộc gọi, người phỏng vấn chuyển qua lại giữa',
      and: 'và', coding: 'Lập trình', station1: '; mỗi lần chuyển hoặc đổi bài mới sẽ tự động mở một', station: 'trạm',
      station2: '(bảng ghi chú Monaco dùng chung, ghi chú và phiếu chấm riêng cho từng người phỏng vấn).',
    },
    panel: {
      phase: 'Giai đoạn {n}', phaseTitle: 'Giai đoạn {n} · {title}', rescheduleRequested: 'yêu cầu hẹn lại', newDateTime: 'Ngày giờ mới (Asia/Ho_Chi_Minh)',
      notProctored: 'không giám sát', saved: 'Đã lưu nội dung', interviewer: 'Người phỏng vấn', modeAi: 'AI', modeHuman: 'Con người',
      aiLockedTitle: 'Sàng lọc do AI dẫn dắt: AI là người phỏng vấn nên không thể tắt', aiTitle: 'Báo cáo đánh giá của AI + giám sát bằng thị giác AI cho giai đoạn này',
      aiAssist: 'Hỗ trợ AI', aiRequired: '(bắt buộc ở chế độ AI)', on: 'bật', off: 'tắt', automated: 'tự động', aiLed: 'AI dẫn dắt',
      humanLed: 'người dẫn dắt', unsaved: 'có thay đổi chưa lưu', saveContent: 'Lưu nội dung', locked: 'Nội dung bị khóa sau khi gửi lời mời. Muốn sửa, hãy hủy rồi mời lại.',
    },
    timeline: {
      title: 'Đổi lịch', asRequested: 'Theo đề nghị của bạn: {reason}', candidate: 'ứng viên', changed: 'Đã đổi lịch — liên kết mới đã được gửi cho ứng viên',
      overlap: 'Cảnh báo: trùng với giai đoạn {phases}', save: 'Lưu thời gian mới', proposed: 'Các thời điểm ứng viên đề xuất',
      reason: 'Lý do (đưa vào mail, tùy chọn)', notify: 'Thông báo cho tất cả', note: 'Liên kết cũ của ứng viên sẽ không còn dùng được (“đã thay thế”). Các giai đoạn sau không bị dời.',
    },
    skip: {
      title: 'Bỏ qua {title}', button: 'Bỏ qua giai đoạn', reason: 'Lý do (bắt buộc — hiển thị trên thanh tiến trình và báo cáo cuối)',
    },
    schedule: {
      sent: 'Đã gửi lời mời', confirmOverride: 'Giai đoạn {n} chưa có kết quả Đạt. Vẫn gửi lời mời này? (được ghi nhận là ngoại lệ)',
      time: 'Thời gian', start: 'Bắt đầu (Asia/Ho_Chi_Minh)', minutes: 'Số phút', oaDuration: '{min} phút (tính từ các phần của bài đánh giá) · cửa sổ làm bài 24 giờ',
      invite: 'Xong & gửi lời mời', skip: 'Bỏ qua giai đoạn…', windowPassed: 'đã quá hạn, chưa bắt đầu', confirmCancel: 'Hủy giai đoạn này và gửi mail cho tất cả?',
      canceled: 'Đã hủy', skipShort: 'Bỏ qua…', extendPrompt: 'Thêm bao nhiêu phút?', extended: '+{min} phút', extend: 'Gia hạn thời gian',
      confirmFinalize: 'Nộp bài ngay bây giờ?', confirmEnd: 'Kết thúc buổi này ngay bây giờ?', finalize: 'Chốt bài', end: 'Kết thúc',
      ended: 'Đã kết thúc', skipped: 'Đã bỏ qua — {reason}', unskip: 'Hoàn tác bỏ qua', gateWarn: 'Giai đoạn {n} chưa có kết quả Đạt — gửi lúc này sẽ cần xác nhận ngoại lệ (cổng mềm).',
    },
    request: {
      pick: 'Chọn giờ', notePrompt: 'Ghi chú cho ứng viên (tùy chọn)', kept: 'Giữ nguyên giờ — đã gửi mail cho ứng viên',
      keep: 'Giữ nguyên giờ',
    },
    people: {
      links: 'Liên kết', candidate: 'Ứng viên', minted: 'được tạo khi bấm “Xong & gửi lời mời”', observers: 'Người quan sát',
      interviewers: 'Người phỏng vấn', hiddenOa: 'Bài đánh giá: ẩn, chỉ xem', hiddenAi: 'Chế độ AI: ẩn, chỉ xem', join: 'Tham gia với tư cách người phỏng vấn ↗',
      openLink: 'liên kết mở', joined: '{name} đã vào', resend: 'gửi lại', resent: 'Đã gửi liên kết mới; liên kết cũ không còn dùng được',
      revoke: 'thu hồi', confirmRevoke: 'Thu hồi liên kết này?', revoked: 'Đã thu hồi', addPlaceholder: 'thêm email, cách nhau bằng dấu phẩy',
      add: '+ thêm', addedInvited: 'Đã mời — mail đã được gửi', addedLater: 'Đã thêm — sẽ nhận mail cùng lời mời', labelPrompt: 'Nhãn cho liên kết mở (ví dụ: “Trưởng nhóm”)',
      addOpen: '+ liên kết mở',
    },
    ai: {
      caps: 'Người phỏng vấn AI', rescheduleTitle: 'Hẹn lại buổi AI', send: 'Gửi', confirmCancel: 'Hủy buổi AI này?', sent: '{choice} — đã gửi',
      refused: 'Bị từ chối: {why}', listen: 'Nghe trực tiếp ↗', notices: 'Thông báo từ AI ({n})',
    },
    aiState: {
      scheduled: 'đang chờ ứng viên', precheck: 'kiểm tra micro', in_qa: 'đang đặt câu hỏi', in_closing: 'phần ứng viên đặt câu hỏi',
      disconnected: 'ứng viên đã rời — chờ 5 phút', awaiting_hr: 'tạm dừng — chờ quyết định của bạn', evaluating: 'đang chấm',
      completed: 'đã chấm', failed: 'chấm lỗi — chờ quyết định của bạn', canceled: 'đã hủy',
    },
    aiReason: {
      no_show: 'Ứng viên không tham gia.', precheck_failed: 'Bước kiểm tra micro không đạt sau 15 phút.', candidate_left: 'Ứng viên đã rời và không vào lại trong 5 phút.',
      worker_lost: 'Người phỏng vấn AI bị mất kết nối.', evaluation_failed: 'AI không chấm được buổi này.', agent_failed: 'Người phỏng vấn AI gặp lỗi trong buổi.',
    },
    aiChoice: {
      continue: 'Tiếp tục', continueHint: 'Cho ứng viên tiếp tục từ chỗ đã dừng (thêm 5 phút chờ mới).', score_partial: 'Chấm phần đã có',
      score_partialHint: 'Đóng buổi và chấm các câu trả lời đã có.', reschedule: 'Hẹn lại', rescheduleHint: 'Chọn giờ mới; ứng viên giữ nguyên liên kết.',
      rescore: 'Chấm lại', rescoreHint: 'Chạy lại bước chấm điểm của AI.', cancel: 'Hủy', cancelHint: 'Hủy buổi AI này.',
    },
    results: {
      title: 'Kết quả', decided: 'Giai đoạn {n}: {decision}', evaluating: 'Đang đánh giá — báo cáo thường mất chưa đến một phút.',
      autoScore: 'Điểm tự động', aiScore: 'Điểm AI', score: 'Điểm', quiz: 'Trắc nghiệm', coding: 'Lập trình', hint: 'Gợi ý:',
      aiOff: 'Đã tắt hỗ trợ AI', openReport: 'Mở báo cáo giai đoạn ▸', evalLabel: 'Đánh giá của HR (bắt buộc khi chọn Đạt / Không đạt)',
      evalPlaceholder: 'Đánh giá của bạn về giai đoạn này…', scheduleNext: 'Xếp lịch Giai đoạn {n} →', finalReport: 'Báo cáo cuối →',
      closeCase: 'Đóng hồ sơ…',
    },
  },
}
