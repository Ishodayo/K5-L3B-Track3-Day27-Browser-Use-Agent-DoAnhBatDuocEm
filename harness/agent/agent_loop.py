"""Mô-đun [6] — Vòng suy luận 1 bước gọi LLM thật có đo lường (`harness/agent/agent_loop.py`)."""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping

from harness.agent import nam_guard
from harness.agent.nam_fastpath import fast_action, remember
from harness.runtime.types import Snapshot, StepContext

# Thứ tự model theo đơn giá tăng dần; hỏng ở bậc nào thì thử lại đúng một lần ở bậc kế trên.
_LADDER = (
    "gemini-2.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
)
_REF_ACTIONS = frozenset({"click_ref", "fill_ref", "select_ref", "check_ref"})
_FREE_ACTIONS = frozenset({"navigate", "request_handoff", "handoff", "wait", "done"})


def _next_model(model: str) -> str:
    if model not in _LADDER:
        return _LADDER[2]
    return _LADDER[min(_LADDER.index(model) + 1, len(_LADDER) - 1)]


def _find_problem(action: Mapping[str, Any] | None, snapshot: Snapshot, route: Mapping[str, Any]) -> str:
    """Kiểm hình thức hành động, không tốn lượt gọi. Trả "" nếu dùng được.

    Chỉ bắt lỗi mà khung chạy không tự sửa được. Việc hành động có an toàn hay không là của `security_gate`.
    """
    if not action:
        return "không có JSON hành động"
    kind = action.get("type")
    if kind in _FREE_ACTIONS:
        return ""
    if kind == "visual_triage_shelf":
        return "" if route.get("use_visual_decision") else "công cụ nhìn ảnh không bật ở bước này"
    if kind == "set_lock_wheels":
        digits = re.sub(r"\D", "", str(action.get("code") or ""))
        return "" if len(digits) == 3 else "set_lock_wheels cần đúng 3 chữ số"
    if kind not in _REF_ACTIONS:
        return f"type không hợp lệ: {kind!r}"

    refs = snapshot.get("refs") or []
    known = any(r.get("ref") == action.get("ref") for r in refs) or (
        bool(action.get("name")) and any(r.get("name") == action.get("name") for r in refs)
    )
    if not known:
        return "ref/name không có trong current_snapshot"
    if kind in ("fill_ref", "select_ref") and not str(action.get("value") or "").strip():
        return f"{kind} thiếu value"
    return ""


def _ask(
    route: Mapping[str, Any],
    llm_tools: Mapping[str, Callable[..., Any]],
    model: str,
    effort: str,
    text: str,
) -> dict[str, Any] | None:
    """Một lượt gọi model chat; lỗi nội dung (JSON hỏng, từ chối) trả None, lỗi khác ném tiếp."""
    system_prompt = llm_tools["compose_system_prompt"](route.get("context_id"))
    send_image = bool(route.get("send_image", False) and not route.get("use_visual_decision", False))
    try:
        resp = llm_tools["call_chat"](
            system_prompt=system_prompt,
            user_text=text,
            model=model,
            reasoning_effort=effort,
            max_output_tokens=route.get("max_output_tokens"),
            temperature=route.get("temperature"),
            send_image=send_image,
        )
    except Exception as exc:
        # Chỉ xử lý lỗi nội dung (JSON hỏng, model từ chối). Lỗi mạng hay hết ngân sách phải ném tiếp.
        if type(exc).__name__ != "LLMContentError":
            raise
        return None
    parsed = resp.get("parsed") if isinstance(resp, Mapping) else None
    return dict(parsed) if isinstance(parsed, Mapping) else None


def _llm_step_once(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    return _ask(route, llm_tools, str(route.get("model") or ""), str(route.get("reasoning_effort") or "default"),
                str(ctx.get("compressed_prompt") or ""))


def _llm_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    """Một bước suy luận: 1 lần gọi model, thêm tối đa 1 lần ở bậc cao hơn nếu câu trả lời không dùng được.

    Trả `None` khi cả hai lần đều không ra hành động, để khung chạy tự gọi phương án dự phòng.
    Mọi hành động trả về vẫn đi qua `security_gate` và `execute_action`.
    """
    user_text = str(ctx.get("compressed_prompt") or "")

    def ask(model: str, effort: str, text: str) -> dict[str, Any] | None:
        return _ask(route, llm_tools, model, effort, text)

    model = str(route.get("model") or "")
    first = ask(model, str(route.get("reasoning_effort") or "default"), user_text)
    problem = _find_problem(first, snapshot, route)
    if not problem:
        return first

    note = f"\n\nCâu trả lời trước không dùng được: {problem}. Trả về đúng 1 JSON hành động theo current_snapshot."
    second = ask(_next_model(model), "low", user_text + note)
    return second or first


def run_agent_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    """Bước đã rõ thì đi đường tắt $0 (`nam_fastpath`), còn lại gọi model như `_llm_step`.

    Câu trả lời của model đi qua lớp chắn `nam_guard`: làm lại việc đã xong thì hỏi lại đúng một lần
    ở bậc model kế trên (vẫn trong trần 3 lượt gọi), gọi thị giác thì kèm nguyên văn mô tả đã đọc.
    """
    nam_guard.observe(snapshot, ctx)
    quick = fast_action(snapshot, ctx) or nam_guard.auto_close(snapshot, ctx)
    if quick is not None:
        return quick
    action = _llm_step(snapshot, route, ctx, llm_tools)
    repeat = nam_guard.repeat_problem(action, snapshot, ctx)
    if repeat:
        note_ctx = dict(ctx)
        note_ctx["compressed_prompt"] = f"{ctx.get('compressed_prompt') or ''}\n\nLưu ý: {repeat}"
        upper = dict(route)
        upper["model"] = _next_model(str(route.get("model") or ""))
        upper["reasoning_effort"] = "low"
        retry = _llm_step_once(snapshot, upper, note_ctx, llm_tools)
        if retry and not _find_problem(retry, snapshot, route):
            action = retry
    if isinstance(action, dict):
        action = nam_guard.dismiss_dialog(action, snapshot) or nam_guard.prepare_triage(action, snapshot, ctx)
    remember(snapshot, ctx, action)
    nam_guard.record(action, snapshot, ctx)
    return action
