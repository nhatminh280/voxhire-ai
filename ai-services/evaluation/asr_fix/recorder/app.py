"""Trang thu âm bộ câu đo ASR (Gradio).

Chạy:  python app.py [--share] [--port 7860] [--code XXXX]
Bản ghi lưu ở ../data/<nguoi>/ trên máy chạy trang này (không commit).
"""

from __future__ import annotations

import argparse
import html
import os
from pathlib import Path

# Tắt gửi thống kê của Gradio: không dùng dịch vụ ngoài nào ngoài đường hầm share.
os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")

import gradio as gr  # noqa: E402

import core  # noqa: E402

CONSENT_TEXT = (
    "Bản ghi chỉ dùng cho benchmark của đồ án, **không đưa lên git**, không "
    "chia sẻ ra ngoài nhóm. Ghi âm trên trang này nghĩa là bạn đồng ý với "
    "điều đó. Ai muốn rút lại cứ nhắn người chủ đồ án, bản ghi sẽ bị xoá."
)

RULES_SHORT = (
    "- Đọc **đúng từng chữ** như trên màn hình, đừng thêm, bớt hay đổi chữ "
    "(nhất là **không**, **chưa**).\n"
    "- Đọc tự nhiên như khi trả lời phỏng vấn; thuật ngữ tiếng Anh đọc "
    "**theo cách bạn vẫn nói**.\n"
    "- Bấm ghi, chờ khoảng 1 giây, đọc, chờ khoảng 1 giây, bấm dừng.\n"
    "- Vấp hoặc đọc sai: ghi lại từ đầu."
)
RULES_LONG_EXTRA = (
    "\n- Câu hỏi chỉ để hình dung bối cảnh, **không đọc to**. Đọc cả "
    "\"à\", \"ừm\", \"kiểu như\" như đã viết; số đọc theo cách bạn vẫn nói."
)

CSS = """
.sentence {font-size: 1.7rem; line-height: 1.5; padding: 1rem 1.25rem;
  border-left: 6px solid #2563eb; background: rgba(37, 99, 235, 0.08);
  border-radius: 6px;}
.question {font-size: 1rem; opacity: 0.8;}
.progress {font-size: 1.1rem; font-weight: 600;}
"""


def make_theme() -> gr.themes.Base:
    """Light theme with system fonts only (no external font download)."""
    return gr.themes.Base(
        primary_hue="blue",
        font=(gr.themes.Font("system-ui"), "ui-sans-serif", "sans-serif"),
        font_mono=(gr.themes.Font("monospace"), "ui-monospace"),
    )


def new_state() -> dict:
    """Per-browser-session state."""
    return {
        "authed": False,
        "speaker": None,
        "set": None,
        "ids": [],
        "idx": 0,
        "skipped": [],
    }


def _fmt_ids(ids: list[str]) -> str:
    return ", ".join(ids) if ids else "không có"


def build_ui(
    items: list[dict], data_dir: Path, access_code: str | None = None
) -> gr.Blocks:
    """Build the Gradio Blocks app (no server is started here)."""
    by_id = {i["id"]: i for i in items}
    work_dir = Path(data_dir) / ".tmp"

    with gr.Blocks(title="Thu âm bộ câu đo ASR", analytics_enabled=False) as demo:
        state = gr.State(new_state())
        gr.Markdown("# Thu âm bộ câu đo ASR")

        # ------------------------------------------------ Bước 1: Bắt đầu
        with gr.Column(visible=True) as col_start:
            gr.Markdown("## Bước 1. Bắt đầu")
            code_in = gr.Textbox(
                label="Mã truy cập",
                type="password",
                visible=bool(access_code),
            )
            speaker_in = gr.Dropdown(
                choices=list(core.SPEAKERS),
                value=None,
                label="Bạn là người nói số mấy? (chỉ dùng mã, không ghi tên)",
            )
            set_in = gr.Radio(
                choices=list(core.SETS), value=core.SET_ALL, label="Bộ câu"
            )
            gr.Markdown(CONSENT_TEXT)
            consent_in = gr.Checkbox(
                label="Tôi đã đọc và đồng ý với cam kết trên", value=False
            )
            start_btn = gr.Button("Tiếp tục", variant="primary")
            start_msg = gr.Markdown("")

        # ------------------------------------------- Bước 2: Kiểm tra micro
        with gr.Column(visible=False) as col_mic:
            gr.Markdown(
                "## Bước 2. Kiểm tra micro\n"
                "Bấm ghi, nói vài câu bất kỳ khoảng 3 đến 5 giây rồi bấm "
                "dừng. Bạn nghe lại được ngay bên dưới. Bản thử **không "
                "được lưu**. Trình duyệt sẽ hỏi quyền dùng micro, hãy chọn "
                "cho phép."
            )
            mic_audio = gr.Audio(
                sources=["microphone"], type="filepath", label="Bản thử"
            )
            mic_result = gr.Markdown("")
            with gr.Row():
                mic_back = gr.Button("← Quay lại")
                mic_next = gr.Button("Sang bước thu âm", variant="primary")

        # --------------------------------------------------- Bước 3: Thu âm
        with gr.Column(visible=False) as col_rec:
            rec_progress = gr.Markdown("", elem_classes="progress")
            rec_status = gr.Markdown("")
            rec_question = gr.Markdown("", elem_classes="question")
            rec_sentence = gr.HTML("")
            rec_rules = gr.Markdown(RULES_SHORT)
            rec_audio = gr.Audio(
                sources=["microphone"], type="filepath", label="Ghi âm"
            )
            rec_msg = gr.Markdown("")
            with gr.Row():
                prev_btn = gr.Button("← Câu trước")
                skip_btn = gr.Button("Bỏ qua")
                save_btn = gr.Button("Lưu & câu tiếp", variant="primary")

        # ------------------------------------------------------ Bước 4: Xong
        with gr.Column(visible=False) as col_done:
            gr.Markdown("## Xong")
            done_md = gr.Markdown("")
            with gr.Row():
                redo_missing_btn = gr.Button(
                    "Quay lại các câu chưa thu", variant="primary"
                )
                redo_first_btn = gr.Button("Xem lại từ câu đầu")

        # ---------------------------------------------------------- helpers
        def step(name: str) -> dict:
            return {
                col_start: gr.update(visible=name == "start"),
                col_mic: gr.update(visible=name == "mic"),
                col_rec: gr.update(visible=name == "rec"),
                col_done: gr.update(visible=name == "done"),
            }

        def authed(st: dict) -> bool:
            return bool(st.get("authed") and st.get("ids"))

        def rec_view(st: dict, msg: str = "") -> dict:
            ids = st["ids"]
            idx = st["idx"]
            item = by_id[ids[idx]]
            done = core.recorded_ids(data_dir, st["speaker"])
            n_done = sum(1 for i in ids if i in done)
            is_long = item["id"].startswith("l")
            question = (
                f"*Câu hỏi của người phỏng vấn (không đọc to):* "
                f"{item['question']}"
                if is_long and item.get("question")
                else ""
            )
            status = (
                "**Đã có bản ghi** cho câu này. Ghi lại sẽ ghi đè."
                if item["id"] in done
                else "Chưa có bản ghi."
            )
            out = step("rec")
            out.update(
                {
                    rec_progress: (
                        f"{idx + 1}/{len(ids)} · mã câu `{item['id']}` · "
                        f"đã thu {n_done}/{len(ids)}"
                    ),
                    rec_status: status,
                    rec_question: question,
                    rec_sentence: (
                        '<div class="sentence">'
                        f"{html.escape(item['text'])}</div>"
                    ),
                    rec_rules: RULES_SHORT
                    + (RULES_LONG_EXTRA if is_long else ""),
                    rec_audio: gr.update(value=None),
                    rec_msg: msg,
                    state: st,
                }
            )
            return out

        def done_view(st: dict, msg: str = "") -> dict:
            ids = st["ids"]
            done = core.recorded_ids(data_dir, st["speaker"])
            missing = [i for i in ids if i not in done]
            skipped = [i for i in missing if i in st["skipped"]]
            other = [i for i in missing if i not in st["skipped"]]
            lines = [
                msg,
                f"**Đã thu: {len(ids) - len(missing)}/{len(ids)} câu.**",
            ]
            if skipped:
                lines.append(f"Đã bỏ qua: {_fmt_ids(skipped)}.")
            if other:
                lines.append(f"Chưa thu: {_fmt_ids(other)}.")
            if missing:
                lines.append(
                    "Bấm \"Quay lại các câu chưa thu\" để ghi nốt, hoặc "
                    "đóng trang nếu muốn dừng ở đây. Lần sau mở lại sẽ "
                    "tiếp tục đúng chỗ này."
                )
            lines.append(
                "Cảm ơn bạn! Không cần gửi file: bản ghi nằm sẵn trên máy "
                "của người chủ đồ án. Ai muốn xoá bản ghi của mình cứ nhắn "
                "người đó."
            )
            out = step("done")
            out.update(
                {
                    done_md: "\n\n".join(x for x in lines if x),
                    redo_missing_btn: gr.update(visible=bool(missing)),
                    state: st,
                }
            )
            return out

        def to_start(msg: str) -> dict:
            out = step("start")
            out.update({start_msg: msg, state: new_state()})
            return out

        # --------------------------------------------------------- handlers
        def on_start(code, speaker, set_name, consent, st):
            if not core.check_code(access_code, code):
                return {start_msg: "Mã truy cập chưa đúng."}
            if speaker not in core.SPEAKERS:
                return {start_msg: "Hãy chọn mã người nói của bạn."}
            if not consent:
                return {start_msg: "Cần tick đồng ý cam kết để tiếp tục."}
            chosen = core.select_items(items, set_name)
            st = new_state()
            st.update(
                authed=True,
                speaker=speaker,
                set=set_name,
                ids=[i["id"] for i in chosen],
            )
            out = step("mic")
            out.update(
                {start_msg: "", mic_result: "", mic_audio: None, state: st}
            )
            return out

        def on_mic_test(path, st):
            if not authed(st):
                return ""
            if not path:
                return ""
            try:
                levels = core.analyze_file(path, work_dir)
            except core.RecordingError as exc:
                return f"**{exc}**"
            code, text = core.verdict(levels)
            mark = "✓" if code == "ok" else "⚠"
            return (
                f"{mark} **{text}**\n\n"
                f"Độ dài {levels.duration_s:.1f} s · đỉnh "
                f"{levels.peak_dbfs:.1f} dBFS · RMS {levels.rms_dbfs:.1f} dBFS"
            )

        def on_mic_back(st):
            return to_start("")

        def on_mic_next(st):
            if not authed(st):
                return to_start("Phiên đã hết hạn, hãy bắt đầu lại.")
            done = core.recorded_ids(data_dir, st["speaker"])
            idx = core.first_unrecorded_index(st["ids"], done)
            if idx is None:
                st["idx"] = 0
                return rec_view(
                    st, "Bạn đã thu đủ bộ này. Có thể nghe và ghi lại câu nào "
                    "cũng được."
                )
            st["idx"] = idx
            msg = (
                f"Tiếp tục từ câu chưa thu đầu tiên ({done_count(st, done)} "
                "câu đã có bản ghi)."
                if done
                else ""
            )
            return rec_view(st, msg)

        def done_count(st: dict, done: set[str]) -> int:
            return sum(1 for i in st["ids"] if i in done)

        def advance(st: dict, msg: str) -> dict:
            st["idx"] += 1
            if st["idx"] >= len(st["ids"]):
                st["idx"] = len(st["ids"]) - 1
                return done_view(st, msg)
            return rec_view(st, msg)

        def on_save(path, st, request: gr.Request):
            if not authed(st):
                return to_start("Phiên đã hết hạn, hãy bắt đầu lại.")
            if not path:
                return {rec_msg: "Chưa có bản ghi. Bấm ghi, đọc, rồi bấm dừng."}
            item_id = st["ids"][st["idx"]]
            ua = request.headers.get("user-agent") if request else None
            try:
                row, code = core.save_recording(
                    path, st["speaker"], item_id, data_dir, user_agent=ua
                )
            except core.RecordingError as exc:
                return {rec_msg: f"**Chưa lưu được:** {exc}"}
            try:
                Path(path).unlink(missing_ok=True)  # bỏ bản tạm của Gradio
            except OSError:
                pass
            msg = f"Đã lưu `{item_id}` ({row['duration_s']:.1f} s)."
            if code == "quiet":
                msg += " Âm hơi nhỏ, nếu được hãy ghi lại câu này gần mic hơn."
            elif code == "clipped":
                msg += " Âm bị rè/quá to, nếu được hãy ghi lại xa mic hơn."
            if item_id in st["skipped"]:
                st["skipped"].remove(item_id)
            return advance(st, msg)

        def on_skip(st):
            if not authed(st):
                return to_start("Phiên đã hết hạn, hãy bắt đầu lại.")
            item_id = st["ids"][st["idx"]]
            if item_id not in st["skipped"]:
                st["skipped"].append(item_id)
            return advance(st, f"Đã bỏ qua `{item_id}`.")

        def on_prev(st):
            if not authed(st):
                return to_start("Phiên đã hết hạn, hãy bắt đầu lại.")
            if st["idx"] > 0:
                st["idx"] -= 1
            return rec_view(st)

        def on_redo_missing(st):
            if not authed(st):
                return to_start("Phiên đã hết hạn, hãy bắt đầu lại.")
            done = core.recorded_ids(data_dir, st["speaker"])
            idx = core.first_unrecorded_index(st["ids"], done)
            st["idx"] = idx if idx is not None else 0
            return rec_view(st)

        def on_redo_first(st):
            if not authed(st):
                return to_start("Phiên đã hết hạn, hãy bắt đầu lại.")
            st["idx"] = 0
            return rec_view(st)

        # ------------------------------------------------------------ wiring
        all_out = [
            col_start, col_mic, col_rec, col_done, start_msg, mic_result,
            mic_audio, rec_progress, rec_status, rec_question, rec_sentence,
            rec_rules, rec_audio, rec_msg, done_md, redo_missing_btn, state,
        ]  # fmt: skip
        start_btn.click(
            on_start,
            [code_in, speaker_in, set_in, consent_in, state],
            all_out,
        )
        mic_audio.change(on_mic_test, [mic_audio, state], mic_result)
        mic_back.click(on_mic_back, [state], all_out)
        mic_next.click(on_mic_next, [state], all_out)
        save_btn.click(on_save, [rec_audio, state], all_out)
        skip_btn.click(on_skip, [state], all_out)
        prev_btn.click(on_prev, [state], all_out)
        redo_missing_btn.click(on_redo_missing, [state], all_out)
        redo_first_btn.click(on_redo_first, [state], all_out)

    demo.queue(default_concurrency_limit=4)
    return demo


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Command line options."""
    ap = argparse.ArgumentParser(description="Trang thu âm bộ câu đo ASR")
    ap.add_argument(
        "--share", action="store_true", help="tạo link gradio.live công khai"
    )
    ap.add_argument("--port", type=int, default=7860)
    ap.add_argument(
        "--code", default=None, help="mã truy cập hỏi ở màn hình đầu"
    )
    return ap.parse_args(argv)


def main() -> None:
    """Start the recorder server."""
    args = parse_args()
    items = core.load_items()
    demo = build_ui(items, core.DEFAULT_DATA_DIR, args.code)
    core.DEFAULT_DATA_DIR.mkdir(parents=True, exist_ok=True)
    demo.launch(
        server_name="127.0.0.1",
        server_port=args.port,
        share=args.share,
        theme=make_theme(),
        css=CSS,
        show_error=False,
    )


if __name__ == "__main__":
    main()
