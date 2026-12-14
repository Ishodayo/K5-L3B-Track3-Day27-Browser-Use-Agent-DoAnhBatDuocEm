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


def select_model(snapshot: Snapshot, ctx: StepContext) -> ModelRoute:
    """Chọn model, khối `context_id` và cờ thị giác theo tín hiệu WAI-ARIA của trang.

    Bậc model (đơn giá tăng dần), chỉ leo bậc khi bước rủi ro hơn hoặc đang bị kẹt:
      - kệ ảnh: model rẻ nhất, việc nhìn ảnh do `gemini-decision-1` làm;
      - đăng nhập, ổ khóa: model rẻ nhất;
      - chưa nhận diện được khu vực: bậc 2;
      - quy chế bảo quản, quầy thu ngân: bậc 3;
      - lỗi liên tiếp hoặc model yếu xin nâng bậc: bậc 4, kẹt lâu hơn nữa thì bậc 5.
    """
    refs = snapshot.get("refs") or []
    is_shelf = sum(r.get("role") == "img" for r in refs) >= _SHELF_MIN_IMAGES
    context_id = _detect_context(refs, is_shelf)
    failures = int(ctx.get("consecutive_failures") or 0)
    has_problem = bool(snapshot.get("alerts")) or any(r.get("aria_invalid") for r in refs)

    effort = "none"
    if failures >= 4:
        model, effort, reason = "gemini-4-hydrogen", "low", "kẹt lâu: lỗi liên tiếp >= 4"
    elif failures >= 2 or ctx.get("weak_requested_upgrade"):
        model, effort, reason = "gemini-3.8-flash", "low", "nâng bậc vì lỗi lặp hoặc model yếu xin trợ giúp"
    elif context_id in ("khi_ap", "thu_ngan") or has_problem:
        model, effort, reason = "gemini-3.5-flash-lite", "low", "bước nhiều điều kiện hoặc có cảnh báo"
    elif context_id is None:
        model, effort, reason = "gemini-3.1-flash-lite", "low", "chưa nhận diện được khu vực"
    else:
        model, reason = cheapest_chat_model(), "thao tác đơn giản"

    return {
        "model": model,
        "reasoning_effort": effort,
        "max_output_tokens": None,
        "temperature": 0.0,
        # Ảnh kệ đi qua gemini-decision-1; không cần gửi ảnh chụp trang cho model chat.
        "send_image": False,
        "use_visual_decision": is_shelf,
        "context_id": context_id,
        "subgoal": context_id or "tham_do",
        "reason": reason,
    }
