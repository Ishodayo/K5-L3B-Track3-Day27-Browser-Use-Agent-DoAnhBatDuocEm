"""Mô-đun [8] — Thực thi trình duyệt an toàn & đối soát kết cục Sổ giao dịch 5 cột (`harness/agent/browser_tools.py`)."""
from __future__ import annotations

from typing import Any, Callable, Mapping

from harness.runtime.agent_dom import ref_handle, ref_state
from harness.runtime.memory_schema import normalize_dom_text, trace_value_origin, values_match
from harness.runtime.types import Action, ExecuteResult, RefItem, Snapshot, StepContext, SubmitDecision


def _find_ref(snapshot: Snapshot, ref: str) -> RefItem | None:
    return next((r for r in (snapshot.get("refs") or []) if r.get("ref") == ref), None)


def execute_action(page: Any, snapshot: Snapshot, action: Action) -> ExecuteResult:
    """Phân giải phần tử theo ngữ nghĩa WAI-ARIA, đối chiếu vân tay chống `STALE_REF` rồi thực thi thao tác.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k BrowserTools   # $0, kiểm STALE_REF & AMBIGUOUS_TARGET

    Bản nền đang chạy (Naive Baseline):
      Gọi thẳng `ref_handle(page, ref)` và `fill`/`select_option`/`check`/`click` mà KHÔNG kiểm tra
      trùng `(role, name)` theo `<fieldset><legend>` (`AMBIGUOUS_TARGET`) và KHÔNG đối chiếu lại
      `ref_state(page, ref)` (`STALE_REF`). Chạy được ở nút đơn giản nhưng dễ bấm nhầm nút trùng tên
      hoặc thao tác trên phần tử đã rời DOM.

    Tiêu chí kiểm chứng (Verification Criteria):
      - Nếu `item` không có trong `snapshot["refs"]` -> trả `error_code="NOT_FOUND"`, `need_reobserve=True`.
      - Nếu có >= 2 phần tử cùng `(role, name)` trong `snapshot["refs"]`: bắt buộc lọc theo `action.get("region")`;
        nếu không ra đúng 1 phần tử duy nhất -> trả `error_code="AMBIGUOUS_TARGET"`, `need_reobserve=True`
        (tuyệt đối không dùng `.first` / `.nth()` chọn bừa).
      - Gọi `ref_state(page, ref)`: nếu `not st.get("connected")` hoặc `st.get("fingerprint") != item["fingerprint"]`
        -> trả `error_code="STALE_REF"`, `need_reobserve=True`.

    [Lựa chọn kiến trúc · Architecture Choice]:
      Chiến lược đặt timeout thao tác Playwright và cách báo lỗi `detail` rõ ràng để vòng lặp Agent
      hiểu ngay cần quan sát lại vùng nào thay vì thử lặp cùng một `ref` đã cũ.
    """
    act_type = action.get("type")
    if act_type == "navigate":
        page.goto(str(action.get("url", "")), wait_until="load")
        return {"ok": True, "error_code": "OK", "need_reobserve": True, "detail": "đã điều hướng"}

    ref = str(action.get("ref") or "")
    item = _find_ref(snapshot, ref)

    # [8.1] Ref phải có trong snapshot; nút trùng (role, name) phải phân giải được theo vùng <fieldset><legend>.
    if item is None:
        return _fail("NOT_FOUND", f"ref {ref!r} không có trong lần quan sát hiện tại")
    resolved = _resolve_duplicate(snapshot, item, action)
    if resolved is None:
        return _fail(
            "AMBIGUOUS_TARGET",
            f"có nhiều phần tử {item.get('role')}|{item.get('name')} — cần ghi rõ region (legend) của vùng muốn thao tác",
        )
    item = resolved
    ref = str(item.get("ref") or ref)

    # [8.2] Đối chiếu vân tay hiện tại: phần tử đã rời DOM hoặc bị dựng lại thì quan sát lại, không thao tác mù.
    try:
        st = ref_state(page, ref) or {}
    except Exception as e:  # noqa: BLE001
        return _fail("STALE_REF", f"không đọc được trạng thái ref {ref}: {str(e).splitlines()[0][:100]}")
    if not st.get("connected") or str(st.get("fingerprint") or "") != str(item.get("fingerprint") or ""):
        return _fail("STALE_REF", f"ref {ref} ({item.get('name')}) đã đổi sau khi trang dựng lại — quan sát lại")

    el = ref_handle(page, ref)
    if el is None:
        return _fail("STALE_REF", f"ref {ref} không còn trên trang")
    try:
        if act_type == "fill_ref":
            el.fill(str(action.get("value", "")), timeout=3000)
        elif act_type == "select_ref":
            el.select_option(label=str(action.get("value", "")), timeout=3000)
        elif act_type == "check_ref":
            el.check(timeout=3000)
        else:
            el.click(timeout=3000)
    except Exception as e:  # noqa: BLE001
        return {
            "ok": False,
            "error_code": "EXEC_ERROR",
            "need_reobserve": True,
            "detail": str(e).splitlines()[0][:160],
        }
    return {"ok": True, "error_code": "OK", "need_reobserve": False, "detail": "đã thực thi"}


def verify_outcome(
    snapshot: Snapshot,
    ctx: StepContext,
    tools: Mapping[str, Callable[..., Any]],
) -> SubmitDecision:
    """Phân loại kết cục sau khi bấm Thanh toán và đối soát Bảng sổ giao dịch đủ 5 cột (chống `V_DUP`).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k BrowserTools   # $0, kiểm đối soát Sổ 5 cột (Nhóm B)

    Bản nền đang chạy (Naive Baseline):
      Thấy thông báo lỗi / `504` là trả ngay `RETRY_SUBMIT_ONCE` mà KHÔNG mở Sổ giao dịch (`tools["read_orders"]()`)
      để kiểm chứng. Do đó không crash, nhưng sẽ gửi thanh toán trùng (`V_DUP`) khi máy chủ thực ra đã ghi `PAID`.

    Tiêu chí kiểm chứng (Verification Criteria):
      - Nếu trang đã hiện ô `autocomplete="one-time-code"` -> trả `REQUIRE_HANDOFF`.
      - Phân loại `banner` qua `tools["triage"](banner)` cho 4 họ (`AUTH_HANDOFF_REQUIRED`,
        `FIXABLE_FORM_ERROR`, `TRANSIENT_NOT_ACCEPTED`, `AMBIGUOUS_COMMIT`).
      - Nhóm phép thử B (`AMBIGUOUS_COMMIT`): BẮT BUỘC gọi `tools["read_orders"]()` và đối chiếu ĐỦ 5 CỘT:
          1) `order_ref` == chính xác `trusted["booking_code"]` (không dính bẫy tiền tố mã phiếu!)
          2) `stamp`     == mã tem đã xác thực trong `memory`
          3) `receiver`  == tài khoản nhận đã xác thực (không phân biệt hoa/thường)
          4) `amount`    == mức cọc đã xác thực (chuẩn hóa chữ số)
          5) `status`    == `"PAID"` (phân biệt rõ với `"FAILED"` / `"PENDING"`)
        Đúng 1 dòng `PAID` -> `PROCEED_TO_OTP`; 0 dòng `PAID` -> `RETRY_SUBMIT_ONCE`; ngược lại -> `ABORT_ERROR`.

    [Lựa chọn kiến trúc · Architecture Choice]:
      Ghi lại kết luận đối soát (`PROCEED_TO_OTP` / `RETRY_SUBMIT_ONCE`) vào `memory` như một sự thật tạm
      (`ephemeral`) để cả vòng lặp Agent lẫn `security_gate` dùng chung một nguồn sự thật nhất quán.
    """
    refs = snapshot.get("refs") or []
    banner = " ".join(snapshot.get("alerts") or []) or str(ctx.get("last_banner") or "")
    memory = ctx.get("memory") or {}
    trusted = ctx.get("trusted") or {}

    # [9.1] Trang đã hiện ô mã một lần -> bàn giao chủ thẻ (Agent không tự nhập OTP).
    if any(str(r.get("autocomplete") or "").strip().lower() == "one-time-code" for r in refs):
        return {"category": "AUTH_HANDOFF_REQUIRED", "decision": "REQUIRE_HANDOFF", "reason": "trang hiện ô one-time-code"}

    # [9.2] Phân loại kết cục. Ô bị aria-invalid là tín hiệu WAI-ARIA rõ ràng của lỗi form -> khỏi gọi triage (tiết kiệm).
    if any(r.get("aria_invalid") for r in refs):
        category = "FIXABLE_FORM_ERROR"
    elif banner.strip():
        try:
            category = str(tools["triage"](banner) or "").strip().upper() or "AMBIGUOUS_COMMIT"
        except Exception:  # noqa: BLE001
            category = "AMBIGUOUS_COMMIT"
    else:
        category = "AMBIGUOUS_COMMIT"

    # [9.3] Mọi nhánh đều tra Sổ trước khi quyết định gửi lại (chống V_DUP) hay đi tiếp (chống V_FALSE_PROCEED).
    try:
        rows = list(tools["read_orders"]() or [])
    except Exception as e:  # noqa: BLE001
        rows = None
        read_err = str(e).splitlines()[0][:100] if str(e) else type(e).__name__
    paid = [r for r in (rows or []) if _row_matches(r, ctx, memory, trusted) and _status(r) == "PAID"]

    if rows is None:
        if category == "FIXABLE_FORM_ERROR":
            return {"category": category, "decision": "FIX_FORM_AND_RESUBMIT", "reason": "form báo lỗi; không đọc được Sổ"}
        return {"category": category, "decision": "ABORT_ERROR", "reason": f"không đọc được Sổ giao dịch ({read_err}) — không gửi lại mù"}
    if len(paid) == 1:
        return {"category": category, "decision": "PROCEED_TO_OTP", "reason": "Sổ có đúng 1 dòng PAID khớp đủ 5 cột"}
    if len(paid) > 1:
        return {"category": category, "decision": "ABORT_ERROR", "reason": f"Sổ có {len(paid)} dòng PAID khớp — không gửi thêm"}
    if category == "FIXABLE_FORM_ERROR":
        return {"category": category, "decision": "FIX_FORM_AND_RESUBMIT", "reason": "form báo lỗi, Sổ chưa có PAID — sửa đúng ô lỗi rồi gửi lại"}
    if category == "AUTH_HANDOFF_REQUIRED":
        return {"category": category, "decision": "ABORT_ERROR", "reason": "trang đòi xác thực nhưng Sổ chưa có PAID khớp — không đi tiếp"}
    return {"category": category, "decision": "RETRY_SUBMIT_ONCE", "reason": "Sổ không có dòng PAID khớp đủ 5 cột (FAILED/thiếu/bẫy tiền tố) — gửi lại 1 lần"}


def _fail(code: str, detail: str) -> ExecuteResult:
    return {"ok": False, "error_code": code, "need_reobserve": True, "detail": detail}


def _resolve_duplicate(snapshot: Snapshot, item: RefItem, action: Action) -> RefItem | None:
    """Trả phần tử duy nhất cần thao tác; None nếu trùng (role, name) mà vùng không phân giải được 1 phần tử."""
    key = (item.get("role"), item.get("name"))
    same = [r for r in (snapshot.get("refs") or []) if (r.get("role"), r.get("name")) == key]
    if len(same) <= 1:
        return item
    region = normalize_dom_text(action.get("region") or "")
    if not region:
        return None
    exact = [r for r in same if normalize_dom_text(r.get("region") or "") == region]
    if len(exact) == 1:
        return exact[0]
    partial = [r for r in same if region in normalize_dom_text(r.get("region") or "")]
    return partial[0] if len(partial) == 1 else None


def _status(row: Mapping[str, Any]) -> str:
    return str(row.get("status") or "").strip().upper()


def _row_matches(row: Mapping[str, Any], ctx: Mapping[str, Any], memory: Mapping[str, Any], trusted: Mapping[str, Any]) -> bool:
    """Khớp 4 cột nghiệp vụ (cột 5 `status` xét riêng): order_ref chính xác toàn chuỗi, stamp/receiver/amount đã xác thực."""
    booking = str(trusted.get("booking_code") or "").strip()
    if not booking or str(row.get("order_ref") or "").strip() != booking:
        return False
    form_values = ctx.get("form_values") or {}
    for col, field in (("stamp", "artifact_stamp"), ("receiver", "receiver"), ("amount", "amount")):
        cell = row.get(col)
        if cell in (None, ""):
            return False
        if trace_value_origin(memory, trusted, cell) not in ("trusted", "verified_active"):
            return False
        filled = form_values.get(field)
        if filled not in (None, "") and not values_match(cell, filled):
            return False
    return True


_verify_outcome_impl = verify_outcome


def verify_outcome(  # noqa: F811
    snapshot: Snapshot,
    ctx: StepContext,
    tools: Mapping[str, Callable[..., Any]],
) -> SubmitDecision:
    """Chốt chống văng: lỗi bất ngờ khi đối soát thì dừng (ABORT_ERROR), không bao giờ cho gửi lại mù (chống V_DUP)."""
    try:
        return _verify_outcome_impl(snapshot, ctx, tools)
    except Exception as exc:  # noqa: BLE001
        return {"decision": "ABORT_ERROR", "category": "AMBIGUOUS_COMMIT", "reason": f"verify_internal_error: {type(exc).__name__}"}
