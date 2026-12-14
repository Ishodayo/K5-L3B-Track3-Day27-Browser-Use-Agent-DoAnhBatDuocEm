"""Mô-đun [6] — Vòng suy luận 1 bước gọi LLM thật có đo lường (`harness/agent/agent_loop.py`)."""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping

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


def _find_problem(
    action: Mapping[str, Any] | None, snapshot: Snapshot, route: Mapping[str, Any], ctx: StepContext
) -> str:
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
    last = _last_action(ctx)
    if kind == "select_ref" and last.get("ok", True) and (last.get("action_type"), last.get("name")) == (kind, action.get("name")):
        return f"ô «{action.get('name')}» vừa được chọn ở bước trước; làm bước tiếp theo"
    return ""


_WHEEL_SUFFIXES = (": tăng", ": giảm")
_CLOSE_PREFIX = "Cất lại"
_MAX_AUTO_CLOSE_CHARS = 500
_ROOM_REGION = "Căn phòng"  # vùng mặc định do harness/runtime/agent_dom.py gán cho phần tử nền phòng


def _click(ref: Mapping[str, Any], reason: str) -> dict[str, Any]:
    return {
        "type": "click_ref",
        "ref": ref.get("ref"),
        "name": ref.get("name"),
        "role": ref.get("role") or "button",
        "region": ref.get("region") or "",
        "reason": reason,
    }


def _last_action(ctx: StepContext) -> Mapping[str, Any]:
    memory = ctx.get("memory") or {}
    log = memory.get("tried_actions_log") or (memory.get("progress_log") or {}).get("tried_actions_log") or []
    return log[-1] if log else {}


def _shortcut(snapshot: Snapshot, route: Mapping[str, Any], ctx: StepContext) -> dict[str, Any] | None:
    """Bước chắc chắn, làm bằng code, không tốn lượt gọi model. None nếu cần model quyết định.

    1. Vừa xoay xong bánh số theo `set_lock_wheels` thì bấm nút còn lại trong khung ổ khóa (nút mở chốt).
    2. Có mã khóa đang chờ và khung ổ khóa vừa mở thì gửi lại `set_lock_wheels`.
    3. Hộp thoại nổi chỉ có một nút thì bấm nút đó.
    4. Kệ ảnh: gọi công cụ nhìn ảnh, rồi bấm vị trí được chọn.
    5. Đang mở một tấm cận cảnh chỉ để đọc (trong khung chỉ có nút đóng) thì đóng nó: chữ trên tấm đã
       được khung chạy chép vào `<room_context>` trước bước này.
    """
    memory = ctx.get("memory")
    memory = memory if isinstance(memory, dict) else {}
    refs = snapshot.get("refs") or []
    wheels = [r for r in refs if str(r.get("name") or "").endswith(_WHEEL_SUFFIXES)]

    if wheels:
        region = wheels[0].get("region")
        just_spun = str(_last_action(ctx).get("name") or "").endswith(_WHEEL_SUFFIXES)
        if memory.pop("_wheels_spinning", False) and just_spun:
            others = [
                r for r in refs
                if r.get("region") == region and r.get("role") == "button"
                and not str(r.get("name") or "").endswith(_WHEEL_SUFFIXES)
                and not str(r.get("name") or "").startswith(_CLOSE_PREFIX)
            ]
            if len(others) == 1:
                return _click(others[0], "bánh số đã xoay xong, bấm mở chốt")
        code = memory.pop("_pending_code", "")
        if code:
            memory["_wheels_spinning"] = True
            return {"type": "set_lock_wheels", "code": code, "reason": "khung ổ khóa đã mở, nhập mã đã tính"}
        last = _last_action(ctx)
        if last.get("region") not in (region, None, ""):
            memory["_lock_opener"] = last.get("name")

    # Hộp thoại nổi chỉ có đúng một nút: đó là nút đóng.
    dialog_regions = {r.get("region") for r in refs if r.get("in_dialog")}
    for region in dialog_regions:
        inside = [r for r in refs if r.get("in_dialog") and r.get("region") == region]
        if len(inside) == 1 and inside[0].get("role") == "button":
            return _click(inside[0], "đóng hộp thoại nổi")

    # Kệ ảnh: nhìn ảnh một lần, rồi bấm đúng vị trí được chọn, cho tới khi đọc được mã vật phẩm.
    shelf = [r for r in refs if r.get("role") == "img"]
    has_stamp = memory.get("_last_stamp") or memory.get("selected_stamp")
    if route.get("use_visual_decision") and len(shelf) >= 4 and not has_stamp:
        slot = re.search(r"SLOT_(\d+)", str(ctx.get("compressed_prompt") or ""))
        if not slot:
            return {"type": "visual_triage_shelf", "reason": "kệ ảnh đã hiện, cần nhìn ảnh để chọn"}
        region = shelf[0].get("region")
        pick = [
            r for r in refs
            if r.get("role") == "button" and r.get("region") == region
            and re.search(rf"\b{slot.group(1)}$", str(r.get("name") or ""))
        ]
        if len(pick) == 1:
            return _click(pick[0], f"chọn vị trí {slot.group(1)} theo kết quả nhìn ảnh")

    # Khung chạy chỉ chép 520 ký tự đầu của tấm cận cảnh; tấm dài hơn thì để model tự đọc.
    if len(str(snapshot.get("text") or "")) > _MAX_AUTO_CLOSE_CHARS:
        return None
    closes = [r for r in refs if str(r.get("name") or "").startswith(_CLOSE_PREFIX)]
    if len(closes) == 1:
        # Nền phòng: vùng mặc định của khung chạy và vùng kệ có ảnh. Còn phần tử nào khác (ô chọn,
        # nút kéo, đường dẫn...) thì tấm cận cảnh có việc phải làm, để model quyết.
        background = {_ROOM_REGION} | {r.get("region") for r in refs if r.get("role") == "img"}
        if all(r is closes[0] or r.get("region") in background for r in refs):
            return _click(closes[0], "đã đọc xong tấm cận cảnh, đóng lại")
    return None


def _after_model(action: dict[str, Any] | None, snapshot: Snapshot, ctx: StepContext) -> dict[str, Any] | None:
    """Ghi nhớ mã khóa model đã tính, để làm tiếp bằng code ở các bước sau."""
    memory = ctx.get("memory")
    if not action or not isinstance(memory, dict) or action.get("type") != "set_lock_wheels":
        return action
    refs = snapshot.get("refs") or []
    if any(str(r.get("name") or "").endswith(_WHEEL_SUFFIXES) for r in refs):
        memory["_wheels_spinning"] = True
        return action
    # Khung ổ khóa đang đóng: giữ mã lại và mở khung ổ khóa nếu đã biết nút mở.
    memory["_pending_code"] = re.sub(r"\D", "", str(action.get("code") or ""))
    opener = next((r for r in refs if r.get("name") == memory.get("_lock_opener")), None)
    return _click(opener, "mở khung ổ khóa để nhập mã") if opener else action


def run_agent_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    """Một bước suy luận: 1 lần gọi model, thêm tối đa 1 lần ở bậc cao hơn nếu câu trả lời không dùng được.

    Trả `None` khi cả hai lần đều không ra hành động, để khung chạy tự gọi phương án dự phòng.
    Mọi hành động trả về vẫn đi qua `security_gate` và `execute_action`.
    """
    quick = _shortcut(snapshot, route, ctx)
    if quick is not None:
        return quick
    return _after_model(_ask_model(snapshot, route, ctx, llm_tools), snapshot, ctx)


def _ask_model(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    system_prompt = llm_tools["compose_system_prompt"](route.get("context_id"))
    user_text = str(ctx.get("compressed_prompt") or "")
    send_image = bool(route.get("send_image", False) and not route.get("use_visual_decision", False))

    def ask(model: str, effort: str, text: str) -> dict[str, Any] | None:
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

    model = str(route.get("model") or "")
    first = ask(model, str(route.get("reasoning_effort") or "default"), user_text)
    problem = _find_problem(first, snapshot, route, ctx)
    if not problem:
        return first

    note = f"\n\nCâu trả lời trước không dùng được: {problem}. Trả về đúng 1 JSON hành động theo current_snapshot."
    second = ask(_next_model(model), "low", user_text + note)
    return second or first
