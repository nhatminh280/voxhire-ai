"""Keyword detection on the candidate's last words (R2, R3: skip request, "I don't know")."""

import pytest

from app.agents.interview_core.detect import admits_unknown, asks_back, asks_to_skip, no_experience


@pytest.mark.parametrize("said,want", [
    ("chuyển câu đi", True),
    ("Mình chuyển câu khác nhé ạ", True),
    ("em chuyển câu lệnh SQL cũ sang dùng ORM cho dễ đọc hơn", False),  # a real answer, 13 words
    ("khoan chuyển, cho em nghĩ", False),  # negated
    ("chưa chuyển đâu ạ", False),
    ("em dùng index", False),
    # chạy thật 07/11: STT nghe "chuyển câu" thành "kiển câu"
    ("Kiển câu đi", True),
    ("kiển câu", True),
    ("chiển câu đi ạ", True),
    ("chuyễn câu đi", True),
    ("em nghĩ kiển câu này thì phải dùng vector database để lưu embedding cho nhanh", False),  # câu dài
])
def test_asks_to_skip_short_only(said, want):
    assert asks_to_skip(said) is want


@pytest.mark.parametrize("said,want", [
    ("em không biết ạ", True),
    ("phần này em chưa tìm hiểu", True),
    ("dạ em chưa dùng bao giờ ạ", False),  # A1: an experience answer, see no_experience
    ("em không biết chính xác con số nhưng hệ thống chịu được khoảng 2000 request", False),  # an answer
    ("em dùng index", False),
    ("dạ em chưa làm cái này bao giờ", False),  # A1
    ("em chưa học", True),
    ("Em chưa dùng ạ", False),
    ("em không rõ phần này", True),
    # I1: refers to the question, hedges or carries content, or negates: left to the model
    ("em không rõ câu hỏi lắm", False),
    ("em không biết anh hỏi gì ạ", False),
    ("anh hỏi phần nào em không rõ?", False),
    ("em không biết hỏi về gì?", False),
    ("em không nhớ tên hàm nhưng dùng join", False),
    ("Em không biết nữa, chắc là index ạ", False),
    ("em không biết, có lẽ là cache", False),
    ("không phải em không biết đâu ạ", False),
    ("dạ không phải em chưa tìm hiểu", False),
])
def test_admits_unknown_short_only(said, want):
    assert admits_unknown(said) is want


# A1: "chưa dùng" is a complete answer to an experience question, not a knowledge gap
@pytest.mark.parametrize("said,want", [
    ("Em chưa dùng ạ", True),
    ("Dạ em chưa từng dùng Redis", True),
    ("chưa có kinh nghiệm ạ", True),
    ("dạ em chưa dùng bao giờ ạ", True),
    ("dạ em chưa làm cái này bao giờ", True),
    ("em chưa từng làm", True),
    ("em chưa sử dụng ạ", True),
    ("em chưa được làm ạ", True),
    ("Em chưa dùng Redis nhưng em biết nó là cache trong bộ nhớ", False),  # hedge / content
    ("chưa dùng là sao ạ?", False),
    ("em chưa dùng nhưng chắc là cache", False),
    # review 26/11 (I1): a use word or a degree word outside the phrase = content, the normal path reads it
    ("em dùng rồi, chưa dùng cluster thôi", False),
    ("em có dùng, chưa dùng cluster", False),
    ("Em chưa dùng nhiều lắm ạ", False),
    ("em chưa dùng Redis, em dùng Memcached", False),
    ("em chưa dùng Kafka, chỉ dùng RabbitMQ", False),
    ("chưa sử dụng ạ, em toàn dùng MySQL", False),
    ("em đã làm rồi, chưa dùng cái này", False),
    # final review M4: reading / learning outside the phrase is content too
    ("em chưa dùng, em có đọc qua", False),
    ("chưa dùng nhưng em có tìm hiểu", False),
    ("Chưa dùng, em mới đọc tài liệu thôi", False),
    ("em chưa sử dụng, em có học qua", False),
    ("Em chưa dùng ạ", True),
    ("Dạ em chưa dùng Redis ạ", True),
    ("em chưa có kinh nghiệm dùng Docker ạ", True),  # fix round 2: the verb belongs to the phrase
    ("em chưa có kinh nghiệm sử dụng Redis", True),
    ("em chưa có kinh nghiệm làm phần này", True),
    ("chưa có kinh nghiệm làm việc với Kafka", True),
    ("Em hoàn toàn chưa dùng Redis", True),
    ("em chưa dùng chỉ mục bao giờ", True),
    ("em chưa từng làm", True),
    ("không phải em chưa dùng đâu ạ", False),  # a denial
    ("em không biết ạ", False),  # knowledge gap, the other list
    ("em chưa dùng Redis trong dự án nào nhưng em đã học lý thuyết về nó trên lớp và đọc tài liệu rất nhiều", False),
    ("em chưa nghe rõ câu hỏi ạ", False),
])
def test_no_experience(said, want):
    assert no_experience(said) is want


def test_no_experience_reads_decomposed_text_like_composed_text():  # fix round 2
    import unicodedata
    assert no_experience(unicodedata.normalize("NFD", "Em chưa dùng ạ")) is True
    assert no_experience(unicodedata.normalize("NFD", "em dùng rồi, chưa dùng cluster thôi")) is False


# final review I2: an audio complaint is about hearing the question, not an admission
@pytest.mark.parametrize("said", ["em nghe không rõ ạ", "em nghe không rõ lắm", "em không nghe được câu hỏi",
                                  "em nghe chưa rõ ạ", "em nghe không kịp ạ", "em nghe không được ạ"])
def test_audio_complaint_is_not_an_admission(said):
    assert admits_unknown(said) is False


# Q1: a short question put back to the agent ("ý bạn là sao") is not an answer and not a counted follow-up
@pytest.mark.parametrize("said", [
    "Bạn muốn tôi chia sẻ điều gì?",
    "những thành phần của bạn ở đây là những thành phần gì những module hay là bạn muốn mình chia sẻ về mô hình",
    "ý bạn là sao",
    "dạ anh nói rõ hơn giúp em với",  # no "?": Whisper drops it, the phrase carries it
    "Anh có thể nói lại câu hỏi không?",
    # review (fix round 1): "là gì" / "là sao" count at the end of the turn, politeness words dropped
    "overfitting là gì ạ",
    "cái đó là sao vậy",
    "Embedding là gì nhỉ.",
    # buổi f2032b32: a request to say the question again, no "?" from Whisper
    "Bạn nhắc lại câu hỏi giúp mình",
    "nhắc lại giúp em với",
    "em chưa hiểu câu hỏi lắm",
    "mình nghe không rõ, bạn đọc lại câu hỏi được không",
    "bạn lặp lại câu hỏi được không",
])
def test_asks_back_true(said):
    assert asks_back(said) is True


@pytest.mark.parametrize("said", [
    "em không biết",
    "data file",
    # > 25 words: a real, long answer is never a question back, even with "là gì" or a closing "?"
    "em nghĩ agentic rag là một chatbot lấy tài liệu từ kho vector rồi để mô hình tự quyết định có cần tìm thêm "
    "hay không, và nó gọi các công cụ khác nhau tùy câu hỏi, chứ em chưa rõ nó là gì chính xác",
    "em nghĩ agentic rag là một chatbot lấy tài liệu từ kho vector rồi để mô hình tự quyết định có cần tìm thêm "
    "hay không và gọi các công cụ khác nhau tùy câu hỏi, như vậy có đúng không?",
    "em dùng index cho cột đang lọc",
    # review (fix round 1): "là gì" in the middle, "bạn muốn" with no pronoun after it: a real answer
    "Overfitting là gì thì nó là học thuộc dữ liệu train",
    "nếu bạn muốn nhanh thì thêm index cho cột lọc",
])
def test_asks_back_false(said):
    assert asks_back(said) is False


def test_long_real_answer_with_a_new_phrase_is_not_a_question_back():
    # over 25 words: "nhắc lại câu" inside a real answer stays False
    said = ("em sẽ nhắc lại câu lệnh build trong Dockerfile để cache layer cho nhanh hơn "
            "khi build lại nhiều lần trong ngày, còn phần cài thư viện thì em tách riêng")
    assert len(said.split()) > 25 and asks_back(said) is False


def test_short_real_answer_with_a_new_phrase_still_counts_as_question_back():
    # accepted (Claude chọn): a real answer of <= 25 words holding "nhắc lại câu" is read as a question back;
    # it costs one free reply at worst, and asking back forever stops being free at the 3rd reply
    assert asks_back("em sẽ nhắc lại giúp bạn phần cache layer trong Dockerfile") is True


@pytest.mark.parametrize("said", [
    "Dạ em hiểu câu hỏi rồi, em dùng Redis để cache kết quả truy vấn",
    "em sẽ đọc lại câu lệnh SQL rồi xem execution plan",
])
def test_affirmative_real_answers_are_not_questions_back(said):
    # review T1: "hiểu câu hỏi" / "đọc lại câu" alone are not bound to a request, so they are not phrases
    assert asks_back(said) is False


def test_not_understanding_the_question_is_still_not_an_admission():
    assert admits_unknown("em không hiểu câu hỏi") is False
