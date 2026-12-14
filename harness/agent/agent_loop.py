"""Mô-đun [6] — Vòng suy luận 1 bước gọi LLM thật có đo lường (`harness/agent/agent_loop.py`)."""
from __future__ import annotations

import re
import time
from typing import Any, Callable, Mapping

from harness.agent import nam_guard
from harness.agent.nam_fields import tag_field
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
    memory = ctx.get("memory") or {}
    if kind == "click_ref" and action.get("name") in (memory.get("_read_closeups") or []):
        return f"«{action.get('name')}» đã đọc rồi, nội dung nằm trong <room_context>; làm bước tiếp theo"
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
    3. Ô mã OTP thì bàn giao cho chủ thẻ; sau khi thanh toán thì bấm nút đi tiếp hoặc thử lại theo
       kết luận đối soát Sổ của `verify_outcome` (thử lại bằng luật tối đa 1 lần).
    4. Kệ ảnh: gọi công cụ nhìn ảnh, rồi bấm vị trí được chọn.
    5. Đang mở một tấm cận cảnh chỉ để đọc (trong khung chỉ có nút đóng) thì đóng nó: chữ trên tấm đã
       được khung chạy chép vào `<room_context>` trước bước này.
    Chỉ dùng cấu trúc trang và kết quả công cụ, không đoán theo câu chữ của đề.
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

    # Ô mã xác thực một lần của chủ thẻ: bàn giao ngay, không bao giờ tự điền.
    otp = next((r for r in refs if r.get("autocomplete") == "one-time-code"), None)
    if otp is not None:
        return {"type": "request_handoff", "ref": otp.get("ref"), "reason": "ô mã xác thực của chủ thẻ"}

    # Sau khi thanh toán, verify_outcome đã đối soát Sổ: bấm đúng nút theo kết luận đó.
    verdict = re.search(r'"post_submit_outcome_decision":\{[^{}]*?"decision":"(\w+)"', str(ctx.get("compressed_prompt") or ""))
    if verdict and verdict.group(1) in ("PROCEED_TO_OTP", "RETRY_SUBMIT_ONCE"):
        retry = verdict.group(1) == "RETRY_SUBMIT_ONCE"
        button = _outcome_button(refs, retry=retry)
        # Gửi lại bằng luật tối đa 1 lần mỗi lượt; lần sau để model và security_gate quyết (chống V_DUP).
        if button is not None and not (retry and memory.get("_rule_retried")):
            action = _click(button, f"Sổ giao dịch đã được đối soát: {verdict.group(1)}")
            if retry:
                memory["_rule_retried"] = True
                action["field"] = "pay"
            return action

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

    closes = [r for r in refs if str(r.get("name") or "").startswith(_CLOSE_PREFIX)]
    if len(closes) > 1:
        return None
    if len(closes) == 1:
        # Nền phòng: vùng mặc định của khung chạy và vùng kệ có ảnh. Còn phần tử nào khác (ô chọn,
        # nút kéo, đường dẫn...) thì tấm cận cảnh có việc phải làm, để model quyết.
        # Khung chạy chỉ chép 520 ký tự đầu của tấm cận cảnh; tấm dài hơn thì để model tự đọc.
        background = {_ROOM_REGION} | {r.get("region") for r in refs if r.get("role") == "img"}
        short = len(str(snapshot.get("text") or "")) <= _MAX_AUTO_CLOSE_CHARS
        if short and all(r is closes[0] or r.get("region") in background for r in refs):
            title = str(closes[0].get("name") or "").removeprefix(_CLOSE_PREFIX).lstrip(": ").strip()
            memory.setdefault("_read_closeups", [])
            if title and title not in memory["_read_closeups"]:
                memory["_read_closeups"].append(title)
            return _click(closes[0], "đã đọc xong tấm cận cảnh, đóng lại")
    # Còn lại (chọn đồ vật để xem, tính mã khóa, điền biểu mẫu...) là việc của model.
    return None


def _outcome_button(refs: list, retry: bool) -> Mapping[str, Any] | None:
    """Trong vùng có đúng hai nút lựa chọn sau khi thanh toán, nút "thử lại" là nút có chữ "lại".

    Không tách được đúng một nút mỗi loại thì trả None để model quyết.
    """
    by_region: dict[str, list] = {}
    for r in refs:
        if r.get("role") == "button" and r.get("region") not in (_ROOM_REGION, None, ""):
            if not str(r.get("name") or "").startswith(_CLOSE_PREFIX):
                by_region.setdefault(r.get("region"), []).append(r)
    for pair in by_region.values():
        if len(pair) != 2:
            continue
        retries = [r for r in pair if re.search(r"\blại\b", str(r.get("name") or ""), re.IGNORECASE)]
        if len(retries) == 1:
            return retries[0] if retry else next(r for r in pair if r is not retries[0])
    return None


def _after_model(
    action: dict[str, Any] | None, snapshot: Snapshot, route: Mapping[str, Any], ctx: StepContext
) -> dict[str, Any] | None:
    """Chốt an toàn sau model, và ghi nhớ mã khóa model đã tính để làm tiếp bằng code."""
    if action and action.get("type") == "visual_triage_shelf" and not route.get("use_visual_decision"):
        # Kệ chưa hiện mà gọi nhìn ảnh thì khung chạy đánh trượt cả phòng: chờ để model quan sát lại.
        return {"type": "wait", "reason": "kệ chưa hiện, chưa thể nhìn ảnh"}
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


def _run_agent_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    """Một bước: bước chắc chắn làm bằng code ($0), còn lại 1 lần gọi model, thêm tối đa 1 lần ở bậc cao hơn
    nếu câu trả lời không dùng được, và 1 lần nữa nếu model định làm lại việc đã xong (lớp chắn `nam_guard`).

    Trả `None` khi cả hai lần đều không ra hành động, để khung chạy tự gọi phương án dự phòng.
    Mọi hành động trả về vẫn đi qua `security_gate` và `execute_action`.
    """
    nam_guard.observe(snapshot, ctx)
    action = fast_action(snapshot, ctx) or _shortcut(snapshot, route, ctx)
    if action is None:
        action = _ask_model(snapshot, route, ctx, llm_tools)
        repeat = nam_guard.repeat_problem(action, snapshot, ctx)
        if repeat:
            # Làm lại việc đã xong: hỏi lại đúng 1 lần ở bậc kế trên, kèm lời nhắc (vẫn trong trần 3 lượt gọi).
            upper = dict(route)
            upper["model"] = _next_model(str(route.get("model") or ""))
            upper["reasoning_effort"] = "low"
            note_ctx = dict(ctx)
            note_ctx["compressed_prompt"] = f"{ctx.get('compressed_prompt') or ''}\n\nLưu ý: {repeat}"
            retry = _ask_once(snapshot, upper, note_ctx, llm_tools)
            if retry and not _find_problem(retry, snapshot, route, ctx):
                action = retry
        action = _after_model(action, snapshot, route, ctx)
        remember(snapshot, ctx, action)
    if isinstance(action, dict):
        # Hộp thoại nổi che trang thì đóng trước; gọi thị giác thì luôn kèm nguyên văn mô tả đã đọc.
        action = nam_guard.dismiss_dialog(action, snapshot) or nam_guard.prepare_triage(action, snapshot, ctx)
    action = _vision_quota(action, ctx)
    nam_guard.record(action, snapshot, ctx)
    return action


# Khung chạy cho mỗi màn tối đa 3 lượt nhìn ảnh (cùng một mã bước), lượt thứ 4 làm sập cả phòng.
_MAX_VISION_PER_SCREEN = 2


def _vision_quota(action: dict[str, Any] | None, ctx: StepContext) -> dict[str, Any] | None:
    if not isinstance(action, dict) or action.get("type") != "visual_triage_shelf":
        return action
    memory = ctx.get("memory")
    if not isinstance(memory, dict):
        return action
    used = memory.setdefault("_nam_vision", {})
    key = str(ctx.get("screen_index", ""))
    if int(used.get(key, 0)) >= _MAX_VISION_PER_SCREEN:
        return {"type": "wait", "reason": "đã nhìn ảnh kệ đủ số lần cho phép ở màn này — dùng kết quả đã có"}
    used[key] = int(used.get(key, 0)) + 1
    return action


# Mỗi bước chỉ được 3 lượt gọi model tính theo mã bước, và khung tự thử lại 1 lượt khi JSON hỏng/bị cắt,
# nên 1 lần `call_chat` có thể tốn 2 lượt. Lượt thứ 4 bị khung ném `BudgetExceededError` (lỗi hạ tầng) làm sập
# cả phòng. Hết lượt của riêng bước này thì coi như không có câu trả lời; hết tiền/lượt của cả lượt chạy thì ném tiếp.
_REPAIR_TOKENS = 1000


def _step_cap_hit(exc: BaseException) -> bool:
    name = type(exc).__name__
    if name == "StepCallCapError":
        return True
    return name == "BudgetExceededError" and "gọi quá" in str(exc) and "Bước" in str(exc)


def _call(
    llm_tools: Mapping[str, Callable[..., Any]],
    system_prompt: str,
    text: str,
    route: Mapping[str, Any],
    model: str,
    effort: str,
    max_tokens: Any,
) -> tuple[dict[str, Any] | None, str]:
    """1 lần `call_chat`. Trả (hành động | None, lý do: "" / "content" / "cap")."""
    try:
        resp = llm_tools["call_chat"](
            system_prompt=system_prompt,
            user_text=text,
            model=model,
            reasoning_effort=effort,
            max_output_tokens=max_tokens,
            temperature=route.get("temperature"),
            send_image=bool(route.get("send_image", False) and not route.get("use_visual_decision", False)),
        )
    except Exception as exc:
        if _step_cap_hit(exc):
            return None, "cap"
        if type(exc).__name__ != "LLMContentError":
            raise
        return None, "content"
    parsed = resp.get("parsed") if isinstance(resp, Mapping) else None
    return (dict(parsed), "") if isinstance(parsed, Mapping) else (None, "content")


def _ask_once(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    """Đúng 1 lần `call_chat` ở `route` (khung có thể tự thử lại 1 lượt nếu JSON hỏng)."""
    action, _ = _call(
        llm_tools,
        llm_tools["compose_system_prompt"](route.get("context_id")),
        str(ctx.get("compressed_prompt") or ""),
        route,
        str(route.get("model") or ""),
        str(route.get("reasoning_effort") or "default"),
        route.get("max_output_tokens"),
    )
    return action


def _ask_model(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    system_prompt = llm_tools["compose_system_prompt"](route.get("context_id"))
    user_text = str(ctx.get("compressed_prompt") or "")
    memory = ctx.get("memory") if isinstance(ctx.get("memory"), dict) else {}
    model = str(route.get("model") or "")
    effort = str(route.get("reasoning_effort") or "default")
    tokens = route.get("max_output_tokens")
    if int(memory.get("_nam_bad_json") or 0) >= 2:
        model = _next_model(model)
    if memory.get("_nam_bad_json"):
        # Bước trước model trả JSON hỏng/bị cắt: lần này cho đủ chỗ viết hết JSON ngay từ đầu.
        effort = "low" if effort not in ("none", "minimal") else effort
        tokens = max(int(tokens or 0), _REPAIR_TOKENS)

    first, why = _call(llm_tools, system_prompt, user_text, route, model, effort, tokens)
    if why == "cap":
        return None
    problem = _find_problem(first, snapshot, route, ctx)
    if not problem:
        memory.pop("_nam_bad_json", None)
        return first
    if why == "content":
        # JSON hỏng hoặc bị cắt (thường do trần max_output_tokens): hỏi lại cùng model, nới trần chữ.
        memory["_nam_bad_json"] = int(memory.get("_nam_bad_json") or 0) + 1
        note = "\n\nCHỈ TRẢ VỀ 1 JSON OBJECT NGẮN (reason dưới 15 từ)."
        second, why2 = _call(llm_tools, system_prompt, user_text + note, route, model, "low",
                             max(int(tokens or 0), _REPAIR_TOKENS))
    else:
        note = f"\n\nCâu trả lời trước không dùng được: {problem}. Trả về đúng 1 JSON hành động theo current_snapshot."
        second, why2 = _call(llm_tools, system_prompt, user_text + note, route, _next_model(model), "low", tokens)
    if second is not None:
        memory.pop("_nam_bad_json", None)
    return second or first


# Lỗi do chính yêu cầu gửi đi (tham số model, prompt quá dài, JSON hỏng...): bắt lại để không văng cả phòng.
# Lỗi mạng / hết ngân sách cả lượt chạy (hạ tầng) vẫn ném tiếp cho khung chạy xử lý như quy định.
_REQUEST_ERRORS = frozenset({"LLMSubmissionRequestError", "LLMRequestSchemaError", "LLMGraderParamError", "LLMContentError"})
_WAIT = {"type": "wait", "reason": "bước này model chưa cho câu trả lời dùng được — quan sát lại rồi hỏi lại"}


def _step_safely(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    """Một bước: đường tắt bằng code ($0), còn lại hỏi model (xem `_run_agent_step`).

    Yêu cầu bị cổng model từ chối (HTTP 400 do tham số/prompt) thì hỏi lại 1 lần bằng model rẻ nhất với tham số
    mặc định; vẫn lỗi hoặc hết lượt gọi của riêng bước này thì trả `wait` để quan sát lại, không làm sập phòng.
    """
    try:
        action = _run_agent_step(snapshot, route, ctx, llm_tools)
    except Exception as exc:
        if _step_cap_hit(exc):
            return dict(_WAIT)
        name = type(exc).__name__
        if name not in _REQUEST_ERRORS and (name.startswith("LLM") or name.endswith("BudgetExceededError")):
            raise
        # Lỗi yêu cầu model, hoặc lỗi bất ngờ trong code đường tắt/lớp chắn của nhóm: hỏi thẳng model 1 lần.
    else:
        return action if action is not None else dict(_WAIT)
    safe = dict(route)
    safe.update({"model": _LADDER[0], "reasoning_effort": "default", "max_output_tokens": _REPAIR_TOKENS})
    try:
        action = _ask_once(snapshot, safe, ctx, llm_tools)
    except Exception as exc:
        name = type(exc).__name__
        if not _step_cap_hit(exc) and name not in _REQUEST_ERRORS and (name.startswith("LLM") or name.endswith("BudgetExceededError")):
            raise
        action = None
    try:
        if action and not _find_problem(action, snapshot, route, ctx):
            return action
    except Exception:  # noqa: BLE001
        return action if isinstance(action, dict) and action.get("type") else dict(_WAIT)
    return dict(_WAIT)


# Các loại hành động khung chạy nhận. Trả loại khác thì khung tự gọi `plan_step` dự phòng (không bắt lỗi JSON hỏng).
_ACTION_TYPES = frozenset({
    "click_ref", "fill_ref", "select_ref", "check_ref", "navigate", "visual_triage_shelf",
    "set_lock_wheels", "request_handoff", "handoff", "wait", "done",
})
# Khung chạy giới hạn 100 lượt gọi/phút cho cả lượt chạy, vượt là sập phòng: tự giữ dưới mức đó.
_RATE_WINDOW_SEC = 60.0
_RATE_SOFT_LIMIT = 70
# Lỗi hạ tầng (mạng, cổng model 5xx) liên tiếp: chờ rồi hỏi lại vài bước trước khi để khung xử lý.
_MAX_INFRA_WAITS = 3


def _rate_guard(memory: dict[str, Any]) -> None:
    now = time.monotonic()
    stamps = [t for t in memory.get("_nam_call_ts") or [] if now - float(t) < _RATE_WINDOW_SEC]
    if len(stamps) >= _RATE_SOFT_LIMIT:
        time.sleep(min(15.0, max(0.0, _RATE_WINDOW_SEC - (now - float(stamps[0])) + 0.5)))
        now = time.monotonic()
        stamps = [t for t in stamps if now - float(t) < _RATE_WINDOW_SEC]
    memory["_nam_call_ts"] = stamps


def _counted(tools: Mapping[str, Callable[..., Any]], memory: dict[str, Any]) -> dict[str, Callable[..., Any]]:
    """Bọc công cụ gọi model để ghi thời điểm mỗi lượt gọi (phục vụ `_rate_guard`)."""
    out = dict(tools)
    for key in ("call_chat", "call_decision"):
        fn = tools.get(key)
        if callable(fn):
            def wrapped(*args: Any, _fn: Callable[..., Any] = fn, **kwargs: Any) -> Any:
                memory.setdefault("_nam_call_ts", []).append(time.monotonic())
                return _fn(*args, **kwargs)
            out[key] = wrapped
    return out


def run_agent_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    """Một bước (xem `_step_safely`), thêm 3 chốt để một bước hỏng không làm sập cả phòng:
    giữ nhịp gọi model dưới trần/phút, chịu tối đa vài lỗi hạ tầng liên tiếp, và luôn trả đúng loại hành động.
    Hết tiền hay hết lượt gọi của cả lượt chạy thì vẫn ném lên cho khung xử lý.
    """
    memory = ctx.get("memory")
    if not isinstance(memory, dict):
        memory = {}
    _rate_guard(memory)
    try:
        action = _step_safely(snapshot, route, ctx, _counted(llm_tools, memory))
    except Exception as exc:
        name = type(exc).__name__
        if name not in ("LLMInfraError", "LLMCallError"):
            raise
        memory["_nam_infra"] = int(memory.get("_nam_infra") or 0) + 1
        if memory["_nam_infra"] > _MAX_INFRA_WAITS:
            raise
        return {"type": "wait", "reason": "cổng model lỗi tạm thời — chờ rồi hỏi lại"}
    memory["_nam_infra"] = 0
    if not isinstance(action, dict) or action.get("type") not in _ACTION_TYPES:
        return dict(_WAIT)
    try:
        # Đề đổi tên nút/nhãn ở Quầy Thu Ngân: tự gắn field theo cấu trúc để khung đối soát Sổ sau khi gửi.
        return tag_field(action, snapshot, ctx) or action
    except Exception:  # noqa: BLE001
        return action
