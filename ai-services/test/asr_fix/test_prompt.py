"""Lớp 1: prompt Whisper dựng từ từ vựng của buổi."""
import pytest

from app.asr_fix.prompt import (LIST_FRAME, NATURAL_FRAME, PROMPT_BUDGET, build_whisper_prompt,
                                estimate_tokens)


def test_constants_are_verbatim():
    assert PROMPT_BUDGET == 200
    assert LIST_FRAME == "Phỏng vấn tuyển dụng IT. Thuật ngữ: {terms}."
    assert NATURAL_FRAME == "Trong buổi phỏng vấn, ứng viên nói về {terms}."
    assert estimate_tokens("") == 1 and estimate_tokens("ab") == 2 and estimate_tokens("ế") == 2  # 3 byte // 2 + 1


def test_prompt_frames_exact():
    assert build_whisper_prompt(["FastAPI", "Redis"], "list") == "Phỏng vấn tuyển dụng IT. Thuật ngữ: FastAPI, Redis."
    assert build_whisper_prompt(["FastAPI", "Redis"], "natural") == "Trong buổi phỏng vấn, ứng viên nói về FastAPI và Redis."


def test_natural_joins_one_two_and_three_terms():
    assert build_whisper_prompt(["Redis"], "natural") == "Trong buổi phỏng vấn, ứng viên nói về Redis."
    assert build_whisper_prompt(["A", "B", "C"], "natural") == "Trong buổi phỏng vấn, ứng viên nói về A, B và C."


def test_prompt_respects_budget_and_priority():
    terms = [f"VeryLongTermName{i}" for i in range(100)]
    for style in ("list", "natural"):
        p = build_whisper_prompt(terms, style)
        assert estimate_tokens(p) <= 200 and terms[0] in p and terms[-1] not in p
    p = build_whisper_prompt(terms, "list", budget=60)  # ngân sách nhỏ hơn thì lấy ít thuật ngữ hơn, vẫn theo thứ tự
    assert estimate_tokens(p) <= 60 and terms[0] in p and terms[5] not in p


def test_empty_terms_give_empty_prompt():
    for style in ("list", "natural"):
        assert build_whisper_prompt([], style) == ""
        assert build_whisper_prompt(["", "  "], style) == ""


def test_budget_too_small_for_any_term_gives_empty_prompt():
    assert build_whisper_prompt(["FastAPI"], "list", budget=10) == ""


def test_unknown_style_is_rejected():
    with pytest.raises(ValueError):
        build_whisper_prompt(["Redis"], "oracle")  # type: ignore[arg-type]


def _whisper_tokenizer():
    """Tokenizer whisper-large-v3 trong cache HF (offline); không có thì bỏ qua test."""
    tokenizers = pytest.importorskip("tokenizers")
    hub = pytest.importorskip("huggingface_hub")
    try:
        path = hub.hf_hub_download("openai/whisper-large-v3", "tokenizer.json", local_files_only=True)
    except Exception:  # noqa: BLE001 - không có trong cache (hay lỗi khác) thì không có gì để so
        pytest.skip("tokenizer whisper-large-v3 không có trong cache HF")
    return tokenizers.Tokenizer.from_file(path)


def test_estimate_is_conservative():
    tk = _whisper_tokenizer()
    texts = [
        "Phỏng vấn tuyển dụng IT. Thuật ngữ: FastAPI, PostgreSQL, Docker, Kubernetes, CI/CD, REST API, React, TypeScript.",
        "Trong buổi phỏng vấn, ứng viên nói về machine learning, data pipeline, microservices và event sourcing.",
        "Anh từng triển khai hệ thống thanh toán chịu tải cao bằng Spring Boot, Kafka và Redis ở công ty cũ.",
        "SQL, NoSQL, GraphQL, OAuth, JWT, Terraform, Ansible, Prometheus, Grafana, Elasticsearch, RabbitMQ, gRPC",
    ]
    for t in texts:
        assert estimate_tokens(t) >= len(tk.encode(t).ids)
