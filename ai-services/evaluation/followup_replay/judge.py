"""The blind side-by-side page: pick the points, shuffle the two lines, render one self-contained HTML file.

The page never names a version and does not hold the key (which line is v7 or v8): that goes to ``key.json``.
"""

from __future__ import annotations

import hashlib
import html
import random
from collections import defaultdict
from typing import Any

from evaluation.followup_replay.points import Point

ANSWER_CHARS = 500  # the page shows this many characters from the END of the candidate's last answer


def spread(points: list[Point], limit: int | None = None) -> list[Point]:
    """Points ordered for judging: person sessions first, one point per session in turn, oldest first in a session."""
    out: list[Point] = []
    for human in (True, False):
        sessions: dict[str, list[Point]] = defaultdict(list)
        for p in sorted((p for p in points if p.human == human), key=lambda p: p.ts):
            sessions[p.interview_id].append(p)
        queues = list(sessions.values())
        while any(queues):
            for q in queues:
                if q:
                    out.append(q.pop(0))
    return out[:limit] if limit is not None else out


def assign(points: list[Point], picks: dict[str, dict[str, str]], seed: int,
           versions: tuple[str, str] = ("v7", "v8")) -> tuple[list[dict[str, Any]], dict[str, dict[str, str]]]:
    """Page items in the given order and the key. ``picks[point_id]`` = {version: question} for the two ``versions``.

    Which version is line 1 is shuffled (seeded) with the two sides balanced to within one; a point missing one
    version is left out.
    """
    a, b = versions
    rng = random.Random(seed)
    items: list[dict[str, Any]] = []
    key: dict[str, dict[str, str]] = {}
    eligible = [p for p in points if {a, b} <= set(picks.get(p.id) or {})]
    flips = [True] * ((len(eligible) + 1) // 2) + [False] * (len(eligible) // 2)  # a is line 1 half the time
    rng.shuffle(flips)
    for p, a_first in zip(eligible, flips):
        pick = picks[p.id]
        order = [a, b] if a_first else [b, a]
        key[p.id] = {"1": order[0], "2": order[1]}
        items.append({"id": p.id, "main": p.parsed.main_question, "answer": p.parsed.last_answer,
                      "said": p.parsed.said_follow_ups[:], "first": pick[order[0]], "second": pick[order[1]]})
    return items, key


def answer_tail(answer: str) -> str:
    """The end of the candidate's answer (the follow-up reacts to the end), "…" in front when cut."""
    if len(answer) <= ANSWER_CHARS:
        return answer
    return "…" + answer[-ANSWER_CHARS:].lstrip()


def pairs(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The page's points as rows for a blind judge: line 1 of the page is A, line 2 is B (``key.json`` maps them)."""
    return [{"point_id": it["id"], "main_question": it["main"], "last_answer": answer_tail(it["answer"]),
             "earlier_follow_ups": it["said"], "A": it["first"], "B": it["second"]} for it in items]


_CSS = """
:root{--bg:#f6f7f9;--card:#fff;--ink:#1d2330;--mute:#5d6678;--line:#d9dde5;--accent:#2457c5;--soft:#eaf0fc;--q:#fff8e6}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#14171d;--card:#1d222b;--ink:#e6e9ef;--mute:#9aa3b5;--line:#343b49;--accent:#7aa2f7;--soft:#232c40;--q:#2a2619}}
:root[data-theme="dark"]{--bg:#14171d;--card:#1d222b;--ink:#e6e9ef;--mute:#9aa3b5;--line:#343b49;--accent:#7aa2f7;--soft:#232c40;--q:#2a2619}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:760px;margin:0 auto;padding:16px}
h1{font-size:1.3rem;margin:8px 0}
.bar{position:sticky;top:0;background:var(--bg);padding:8px 0;border-bottom:1px solid var(--line);display:flex;gap:12px;align-items:center;justify-content:space-between;z-index:2}
.count{color:var(--mute)}
button{font:inherit;padding:8px 14px;border-radius:8px;border:1px solid var(--accent);background:var(--accent);color:#fff;cursor:pointer}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin:16px 0}
.label{font-size:.8rem;color:var(--mute);text-transform:uppercase;letter-spacing:.04em;margin:10px 0 2px}
.main{font-weight:600}
.answer{background:var(--soft);border-radius:8px;padding:8px 12px;white-space:pre-wrap}
details{margin:8px 0;color:var(--mute)}
.lines{display:grid;gap:8px;margin:12px 0}
.line{background:var(--q);border:1px solid var(--line);border-radius:8px;padding:10px 12px}
.line b{color:var(--accent);margin-right:6px}
fieldset{border:0;padding:0;margin:12px 0 0}
legend{font-weight:600;padding:0;margin-bottom:4px}
fieldset label{display:inline-block;margin:2px 14px 2px 0;white-space:nowrap}
textarea{width:100%;min-height:56px;font:inherit;background:var(--card);color:var(--ink);border:1px solid var(--line);border-radius:8px;padding:8px;margin-top:10px}
@media (max-width:480px){main{padding:12px 16px}.card{padding:12px}}
"""

_JS = """
(function(){
  var ID=%(store)s, KEY='followup-judge-'+ID, data={};
  try{data=JSON.parse(localStorage.getItem(KEY)||'{}')}catch(e){data={}}
  function save(){try{localStorage.setItem(KEY,JSON.stringify(data))}catch(e){}}
  function pointOf(el){return el.closest('.card').getAttribute('data-id')}
  function refresh(){
    var done=0;document.querySelectorAll('.card').forEach(function(c){
      var d=data[c.getAttribute('data-id')]||{};
      if(d.natural&&d.grounded&&d.leak){done++}});
    document.getElementById('done').textContent=done;
  }
  document.querySelectorAll('.card').forEach(function(c){
    var d=data[c.getAttribute('data-id')]||{};
    ['natural','grounded','leak'].forEach(function(g){
      if(d[g]){var r=c.querySelector('input[data-g="'+g+'"][value="'+d[g]+'"]');if(r){r.checked=true}}});
    c.querySelector('textarea').value=d.note||'';
  });
  document.addEventListener('change',function(e){
    var t=e.target;if(t.tagName!=='INPUT'||!t.dataset.g)return;
    var id=pointOf(t);data[id]=data[id]||{};data[id][t.dataset.g]=t.value;save();refresh();
  });
  document.addEventListener('input',function(e){
    var t=e.target;if(t.tagName!=='TEXTAREA')return;
    var id=pointOf(t);data[id]=data[id]||{};data[id].note=t.value;save();
  });
  document.getElementById('export').addEventListener('click',function(){
    var out=[];document.querySelectorAll('.card').forEach(function(c){
      var id=c.getAttribute('data-id'),d=data[id]||{};
      out.push({point:id,natural:d.natural||null,grounded:d.grounded||null,leak:d.leak||null,note:d.note||''});});
    var blob=new Blob([JSON.stringify(out,null,2)],{type:'application/json'});
    var a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='ket-qua-cham-mu.json';
    document.body.appendChild(a);a.click();a.remove();
  });
  refresh();
})();
"""

_GROUPS = (
    ("natural", "Câu nào tự nhiên hơn, giống người phỏng vấn thật?", (("1", "1"), ("2", "2"), ("tie", "ngang nhau"))),
    ("grounded", "Câu nào bám câu trả lời của ứng viên?", (("1", "1"), ("2", "2"), ("both", "cả hai"), ("none", "không"))),
    ("leak", "Câu nào lộ ý / gợi ý đáp án?", (("1", "1"), ("2", "2"), ("none", "không"))),
)


def _radios(point_id: str, name: str, title: str, options) -> str:
    inputs = "".join(
        f'<label><input type="radio" name="{name}-{point_id}" data-g="{name}" value="{value}"> {html.escape(text)}</label>'
        for value, text in options)
    return f"<fieldset><legend>{html.escape(title)}</legend>{inputs}</fieldset>"


def _card(n: int, it: dict[str, Any]) -> str:
    esc = html.escape
    answer = answer_tail(it["answer"])
    said = ""
    if it["said"]:
        lis = "".join(f"<li>{esc(s)}</li>" for s in it["said"])
        said = f"<details><summary>Các câu hỏi tiếp đã hỏi trước đó ({len(it['said'])})</summary><ul>{lis}</ul></details>"
    groups = "".join(_radios(it["id"], name, title, opts) for name, title, opts in _GROUPS)
    return (
        f'<section class="card" data-id="{esc(it["id"])}">'
        f'<div class="label">Điểm {n}</div>'
        f'<div class="label">Câu hỏi chính</div><div class="main">{esc(it["main"])}</div>'
        f'<div class="label">Câu trả lời cuối của ứng viên</div><div class="answer">{esc(answer)}</div>'
        f"{said}"
        f'<div class="lines"><div class="line"><b>1</b>{esc(it["first"])}</div>'
        f'<div class="line"><b>2</b>{esc(it["second"])}</div></div>'
        f"{groups}"
        f'<textarea placeholder="Ghi chú (không bắt buộc)" aria-label="Ghi chú"></textarea>'
        "</section>")


def build_html(items: list[dict[str, Any]], title: str) -> str:
    """One self-contained page (inline CSS and JS, no network): cards, choices saved in localStorage, JSON export."""
    # the saved choices belong to these exact lines: a rerun with other lines gets a fresh store
    store = hashlib.sha1("\x1f".join(f"{i['id']}\x1e{i['first']}\x1e{i['second']}" for i in items).encode()).hexdigest()[:10]
    cards = "".join(_card(n, it) for n, it in enumerate(items, 1))
    return (
        "<!doctype html>\n<html lang=\"vi\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{html.escape(title)}</title><style>{_CSS}</style></head><body><main>"
        f"<h1>{html.escape(title)}</h1>"
        "<p class=\"count\">Mỗi điểm có hai câu hỏi tiếp, thứ tự ngẫu nhiên. Chọn theo cảm nhận của bạn; "
        "kết quả tự lưu trong trình duyệt.</p>"
        f"<div class=\"bar\"><span class=\"count\">Đã chấm <span id=\"done\">0</span>/{len(items)}</span>"
        "<button id=\"export\" type=\"button\">Xuất kết quả</button></div>"
        f"{cards}</main><script>{_JS % {'store': repr(store)}}</script></body></html>\n")
