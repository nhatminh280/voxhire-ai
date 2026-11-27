"""Luật chống đổi nghĩa của lớp sửa lỗi ASR (nguyên văn từ thiết kế, có test).

Mỗi thay thế tối đa MAX_WORDS chữ mỗi bên; bỏ mọi thay thế chạm một cụm phủ định; không đổi số.
Không chắc thì giữ chữ gốc.
"""

# Thứ tự và nội dung đúng như mục "Luật chống đổi nghĩa" của thiết kế.
NEGATIONS: tuple[str, ...] = (
    "không", "chưa", "chẳng", "chả", "đâu", "đừng",
    "không phải", "chưa từng", "không hề", "chưa bao giờ",
)

MAX_WORDS = 3  # số chữ tối đa mỗi bên của một thay thế

# Chữ chỉ số khi nói (Claude chọn): chạm vào các chữ này là đổi số.
NUMBER_WORDS: frozenset[str] = frozenset({
    "không", "một", "mốt", "hai", "ba", "bốn", "tư", "năm", "lăm", "sáu", "bảy", "tám", "chín", "mười", "mươi",
    "trăm", "nghìn", "ngàn", "triệu", "tỷ", "tỉ", "linh", "lẻ", "rưỡi",
})
