"""Fixed Vietnamese sentences the Interview Agent says without an LLM (I29.3)."""

LAST = "Mình hỏi câu cuối nhé: "  # #9
CHECKPOINT = "Bạn giải thích hướng làm của mình được không?"  # V1: fixed point, not anchored to code
REVIEW_DSA = "Độ phức tạp thời gian của cách làm này là gì, còn tối ưu được nữa không?"  # I14.6
REVIEW_PROJECT = "Nếu có thêm thời gian, bạn sẽ cải thiện gì?"

HINT_REFUSAL_QA = "Phần này mình không gợi ý được, mình hỏi lại nhé: "
CODING_HINT_FALLBACK = "Bạn cứ thử tiếp theo hướng của bạn nhé."
CODING_SAFE_LINE = "Mình vẫn đang nghe, bạn nói rõ hơn giúp mình nhé."  # guard blocked both drafts while coding (R2)
CODING_SAFE_LINE_2 = "Mình ghi nhận rồi, bạn cứ tiếp tục làm bài nhé."  # second one in a row, so it does not repeat (I2)
# Q&A side lines (R1, R6, quyết định 1); MOVE_ON_CHECK là chữ của người dùng, còn lại Claude chọn
UNCLEAR = "Mình nghe chưa rõ, bạn nói lại giúp mình nhé?"
MOVE_ON_CHECK = "Bạn cần thêm thời gian, hay mình chuyển câu nhé?"
WAIT = "Được, bạn cứ suy nghĩ thêm nhé, sẵn sàng thì trả lời mình."
AUDIO_CHECK = "Mình chưa nghe thấy tiếng của bạn. Bạn kiểm tra giúp mình micro rồi nói thử một câu nhé?"
AUDIO_OK = "Mình nghe thấy bạn rồi. Mình nhắc lại câu hỏi nhé: "
V1_NUDGE = "Bạn cứ suy nghĩ thành tiếng nhé, nghĩ tới đâu nói tới đó."
# V2/V3 silence nudge in Q&A, no LLM (S5); picked by the number of nudges already said, so two in a row differ
QA_NUDGES = (
    "Bạn cứ thong thả suy nghĩ nhé, nghĩ tới đâu nói tới đó cũng được.",
    "Không sao đâu, bạn cứ từ từ. Bạn có thể nói hướng nghĩ của mình trước nhé.",
    "Mình vẫn đang nghe đây. Chưa chắc thì bạn cứ chia sẻ phần bạn biết nhé.",
    "Bạn cứ bình tĩnh, trả lời theo cách bạn hiểu là được nhé.",
)
# Bridge before the next main question when moving on (S6); picked by the main questions already asked,
# so two in a row differ. Not used with LAST, a refusal prefix, qa_start or V1.
BRIDGES = (
    "Cảm ơn bạn, mình sang câu tiếp theo nhé. ",
    "Được rồi, mình chuyển sang câu khác nhé. ",
    "Mình ghi nhận rồi, giờ sang câu tiếp nhé. ",
)
SILENT_BRIDGES = (  # after silence: no thanks, nothing was answered
    "Không sao, mình sang câu tiếp theo nhé. ",
    "Mình chuyển sang câu khác nhé. ",
)
# R2, R3 (D1, D3): the candidate may not ask to skip a question; "em không biết" is an answer that moves on
SKIP_REFUSALS = (
    "Bạn cứ chia sẻ những gì bạn biết về phần này nhé, chưa chắc cũng không sao.",
    "Mình muốn nghe cách bạn nghĩ về câu này, bạn cứ nói những gì bạn biết nhé.",
    "Bạn thử trả lời theo hiểu biết của mình nhé, chưa đầy đủ cũng được.",
)
UNKNOWN_ACK = "Không sao, mình sang câu tiếp theo nhé. "
# KL: the first "không biết" on a main question (or its follow-ups) is encouraged once instead of moving on; picked by
# the encouragements already said in Q&A, so two in a row differ (like ``fixed_nudge``)
ENCOURAGE_UNKNOWN = (
    "Không sao, bạn thử suy nghĩ thêm một chút, hoặc đoán theo cách bạn hiểu cũng được nhé.",
    "Bạn cứ thử đoán xem, nói hướng nghĩ của mình cũng được, không cần đúng hoàn toàn đâu.",
)
# A too-short answer to the last follow-up of a main question: keep listening once instead of moving on (the candidate
# was probably thinking aloud and paused); the brief's own text
KEEP_GOING = "Bạn cứ nói tiếp nhé, mình đang nghe."
# D4, D5: no content after the quota or an LLM "next": say the question once more, then move on (Claude chọn)
ANSWER_REASK = "Mình nhắc lại câu hỏi nhé: {main} Bạn cứ trả lời theo cách bạn hiểu là được."


def answer_reask_line(main: str) -> str:
    """ANSWER_REASK with the main question; the line is read aloud, so a question with no closing mark gets "?"."""
    main = main.rstrip()
    return ANSWER_REASK.format(main=main if main.endswith((".", "?", "!", "…")) else main + "?")


# A blocked reply to a question the candidate asked back: say the main question once more, never move on (Claude chọn)
ASK_BACK_FALLBACK = ("Phần này mình chưa giải thích thêm được. Mình nhắc lại câu hỏi nhé: {main} "
                     "Bạn cứ trả lời theo cách bạn hiểu là được.")


def ask_back_fallback_line(main: str) -> str:
    """ASK_BACK_FALLBACK with the main question; same closing-mark rule as ``answer_reask_line``."""
    main = main.rstrip()
    return ASK_BACK_FALLBACK.format(main=main if main.endswith((".", "?", "!", "…")) else main + "?")


MOVE_ON_ACK = "Được rồi. "  # the candidate just agreed to move on after MOVE_ON_CHECK
V1_REFER_HR = "Phần thông tin về công ty bạn hỏi HR ở vòng sau nhé, mình hỏi lại nhé: "
V1_TRICK = "Phần này mình chưa chia sẻ được, mình hỏi lại nhé: "
# Refusals that lead straight into the next main question (follow-up quota used or last question)
HINT_REFUSAL_NEXT = "Phần này mình không gợi ý được, mình sang câu tiếp nhé: "
TRICK_REFUSAL_NEXT = "Phần này mình chưa chia sẻ được, mình sang câu tiếp nhé: "
V1_THINK_ALOUD = "Bạn vừa code vừa nói to điều bạn đang nghĩ giúp mình nhé."

# Told to the model when the guard blocks its draft (hard-rule codes, Task 8, and the LLM check).
REGEN_REASONS: dict[str, str] = {
    "too_long": "câu quá dài, hãy nói ngắn hơn (tối đa 35 từ)",
    "not_one_question": "câu phải có đúng một dấu hỏi, tức đúng một câu hỏi",
    "imperative": "đừng bắt đầu bằng \"Bạn hãy\" hay \"Hãy\", hãy hỏi tự nhiên",
    "personal_topic": "câu chạm tới chuyện cá nhân của ứng viên, hãy chỉ hỏi về chuyên môn",
    "repeats_earlier": "câu gần giống một câu đã hỏi, hãy hỏi ý khác",
    "move_not_allowed": "nước đi này không được phép ở bước hiện tại, hãy chọn nước đi khác",
    "calls_em": "đừng gọi ứng viên là \"em\", hãy xưng \"mình\" và gọi \"bạn\"",
    "code_symbols": "câu sẽ được đọc thành tiếng nên đừng dùng ký hiệu code, hãy nói bằng lời",
    "llm": "bộ kiểm cho rằng câu vi phạm quy tắc hỏi (ví dụ gợi ý đáp án hoặc dẫn dắt)",
    "wrong_language": "câu không nói bằng ngôn ngữ của buổi phỏng vấn, hãy nói đúng ngôn ngữ đó",
}

# Structure v2: the candidate's questions after the test (Claude chọn)
CLOSING_INVITE = "Phần cuối, bạn có câu hỏi nào cho bên mình về vị trí, đội ngũ hay các bước tiếp theo không?"
CLOSING_DEFER = "Câu này bộ phận nhân sự sẽ phản hồi bạn qua email nhé. Bạn còn câu hỏi nào khác không?"
