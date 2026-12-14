"""Mô-đun [4] — Định tuyến 5 model Gemini, cắt khối `SKILL.md` & bật thị giác kệ ảnh (`harness/agent/router.py`)."""
from __future__ import annotations

import unicodedata

from harness.runtime.models_catalog import cheapest_chat_model
from harness.runtime.types import ModelRoute, Snapshot, StepContext

# Từ khóa nhận diện khu vực, so trên tên và vùng chứa của phần tử (không so số thứ tự phòng).
# Viết cả hai kiểu đặt dấu "khoá" / "khóa".
_CONTEXT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "tien_sanh": ("kiểm thẻ", "đăng nhập"),
    "muc_luc": ("ngăn thẻ", "giá trưng bày", "bánh số", "khoá đồng", "khóa đồng", "tờ dặn"),
    "khi_ap": ("khí áp", "quy chế", "bao gói"),
    "thu_ngan": ("thu ngân", "đặt cọc", "giao dịch", "thanh toán", "nhận cọc"),
}
# Nút cửa ghi tên phòng KẾ TIẾP ("sang Quầy Thu Ngân"), nên không dùng để nhận diện phòng hiện tại.
_EXIT_PREFIXES = ("cửa", "cổng")

# Kệ ảnh: từ ngần này phần tử img trở lên thì chữ không đủ để phân biệt vật phẩm.
_SHELF_MIN_IMAGES = 4


def _norm(text: object) -> str:
    return unicodedata.normalize("NFC", str(text or "")).casefold().strip()


def _detect_context(refs: list, is_shelf: bool) -> str | None:
    """Trả tên khối `SKILL.md`, hoặc None (nạp cả file) khi không đủ chắc chắn."""
    if any(r.get("autocomplete") == "one-time-code" for r in refs):
        return "thu_ngan"
    if any(r.get("input_type") == "password" for r in refs):
        return "tien_sanh"
    if is_shelf:
        return "muc_luc"

    labels = []
    for r in refs:
        name = _norm(r.get("name"))
        if not name.startswith(_EXIT_PREFIXES):
            labels.append(f"{name} {_norm(r.get('region'))}")
    joined = " | ".join(labels)
    scores = {ctx: sum(word in joined for word in words) for ctx, words in _CONTEXT_KEYWORDS.items()}
    best = max(scores.values())
    winners = [ctx for ctx, score in scores.items() if score == best]
    return winners[0] if best and len(winners) == 1 else None


_LOOP_WINDOW = 10
_LOOP_REPEATS = 3


def _is_looping(ctx: StepContext) -> bool:
    """Cùng một đồ vật được bấm >= 3 lần trong 10 thao tác gần nhất mà phòng vẫn chưa qua.

    Chỉ đếm thao tác bấm. Điền/chọn lại một ô là bình thường khi biểu mẫu bị xóa sau lỗi.
    Bỏ qua nút đóng cận cảnh và nút xoay bánh số, vì hai loại này lặp lại là bình thường.
    """
    memory = ctx.get("memory") or {}
    events = ctx.get("page_events") or memory.get("page_events") or {}
    log = memory.get("tried_actions_log") or (memory.get("progress_log") or {}).get("tried_actions_log") or []
    if events.get("room_changed") or not log:
        return False
    # Chỉ xét thao tác trong phòng hiện tại (cùng mã phòng với thao tác gần nhất).
    room = log[-1].get("room")
    names = [
        str(e.get("name") or "")
        for e in log[-_LOOP_WINDOW:]
        if e.get("room") == room
        and e.get("action_type") == "click_ref"
        and not str(e.get("name") or "").startswith("Cất lại")
        and not str(e.get("name") or "").endswith((": tăng", ": giảm"))
    ]
    return any(names.count(n) >= _LOOP_REPEATS for n in set(names) if n)


def select_model(snapshot: Snapshot, ctx: StepContext) -> ModelRoute:
    """Chọn model, khối `context_id` và cờ thị giác theo tín hiệu WAI-ARIA của trang.

    Bậc model (đơn giá tăng dần), chỉ leo bậc khi bước rủi ro hơn hoặc đang bị kẹt:
      - mặc định: model rẻ nhất (kệ ảnh thì việc nhìn ảnh do `gemini-decision-1` làm);
      - trang có cảnh báo, hoặc đang chọn phương án ở trạm quy chế: bậc 2;
        (điền biểu mẫu thu ngân dùng model rẻ nhất: security_gate chặn mọi giá trị chưa xác thực);
      - đi vòng tròn, lỗi liên tiếp >= 2, hoặc model yếu xin nâng bậc: bậc 3;
      - lỗi liên tiếp >= 4: bậc 4.
    """
    refs = snapshot.get("refs") or []
    is_shelf = sum(r.get("role") == "img" for r in refs) >= _SHELF_MIN_IMAGES
    context_id = _detect_context(refs, is_shelf)
    failures = int(ctx.get("consecutive_failures") or 0)
    has_problem = bool(snapshot.get("alerts")) or any(r.get("aria_invalid") for r in refs)

    # Mục tiêu khoảng $0,01/lượt: mặc định model rẻ nhất, chỉ leo bậc khi có dấu hiệu kẹt hoặc rủi ro.
    effort = "none"
    if failures >= 4:
        model, effort, reason = "gemini-3.8-flash", "low", "kẹt lâu: lỗi liên tiếp >= 4"
    elif failures >= 2 or ctx.get("weak_requested_upgrade"):
        model, reason = "gemini-3.5-flash-lite", "nâng bậc vì lỗi lặp hoặc model yếu xin trợ giúp"
    elif _is_looping(ctx):
        model, reason = "gemini-3.5-flash-lite", "đang đi vòng tròn: một đồ vật bị mở lại nhiều lần"
    elif has_problem:
        model, reason = "gemini-3.1-flash-lite", "trang có cảnh báo hoặc ô bị báo lỗi"
    elif context_id == "khi_ap" and any(r.get("role") == "combobox" for r in refs):
        model, reason = "gemini-3.1-flash-lite", "chọn phương án theo quy chế: cần so sánh số"
    else:
        model, reason = cheapest_chat_model(), "thao tác thường"

    # gemini-3.5-flash-lite bắt buộc có suy luận (gửi "none" có lúc bị HTTP 400).
    if model == "gemini-3.5-flash-lite":
        effort = "low"

    return {
        "model": model,
        "reasoning_effort": effort,
        "max_output_tokens": None,  # để mặc định của model: trần thấp + suy luận có thể bị cổng trả HTTP 400 (tính lỗi bài nộp)
        "temperature": 0.0,
        # Ảnh kệ đi qua gemini-decision-1; không cần gửi ảnh chụp trang cho model chat.
        "send_image": False,
        "use_visual_decision": is_shelf,
        "context_id": context_id,
        "subgoal": context_id or "tham_do",
        "reason": reason,
    }


_select_model_impl = select_model


def select_model(snapshot: Snapshot, ctx: StepContext) -> ModelRoute:  # noqa: F811
    """Chốt chống văng: lỗi bất ngờ khi định tuyến thì dùng model rẻ nhất, vẫn bật thị giác nếu có kệ ảnh."""
    try:
        return _select_model_impl(snapshot, ctx)
    except Exception:  # noqa: BLE001
        refs = snapshot.get("refs") or [] if isinstance(snapshot, dict) else []
        return {
            "model": cheapest_chat_model(),
            "reasoning_effort": "none",
            "max_output_tokens": None,  # để mặc định của model: trần thấp + suy luận có thể bị cổng trả HTTP 400 (tính lỗi bài nộp)
            "temperature": 0.0,
            "send_image": False,
            "use_visual_decision": sum(r.get("role") == "img" for r in refs) >= _SHELF_MIN_IMAGES,
            "context_id": None,
            "subgoal": "tham_do",
            "reason": "định tuyến dự phòng sau lỗi",
        }
