"""Mô-đun [1] — Kịch bản Playwright thuần $0 cho Tiền Sảnh & cờ chuyển quyền sang Agent (`harness/pipelines/script_pipeline.py`)."""
from __future__ import annotations

import re
from typing import Any, Mapping


def run_script_pipeline(page: Any, credentials: Mapping[str, Any]) -> dict[str, Any]:
    """Thử chạy kịch bản Playwright cố định ($0, < 1s) ở Tiền Sảnh; nhường cho Agent khi cấu trúc DOM biến đổi.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k Pipeline   # $0, không gọi LLM

    Bản nền đang chạy (Naive Baseline):
      Mở nút "Trạm kiểm thẻ thành viên" (nếu đang hiện) rồi điền 3 ô cơ bản (`#member-id`,
      `#member-password`, `#booking-ref`) và bấm `#btn-checkin-submit` để qua ngay Phòng 0 trên
      `public_case_1` từ phút đầu. Nếu thiếu bất kỳ selector nào (ví dụ giao diện v2 trên
      `public_case_2` / đề ẩn), trả `{"ok": False, "passed": False, "fallback_to_agent": True}`
      để `harness/runtime/runner.py` chuyển mượt sang vòng lặp Agent.

    Tiêu chí kiểm chứng (Verification Criteria):
      - Trên UI tĩnh có đủ 4 selector duy nhất: hoàn tất Phòng 0 trong < 1s với $0 LLM (`ok=True`, `passed=True`).
      - Trên UI biến đổi (đổi id ngẫu nhiên / đổi thứ tự ô): không crash, không bấm nhầm, trả ngay
        `fallback_to_agent=True` để Agent đọc nhãn `<label>` thật và dùng `{{VAULT_PASSWORD}}`.

    [Lựa chọn kiến trúc · Architecture Choice]:
      Nên mở rộng script Playwright dò nhãn ngữ nghĩa (`get_by_label`) để giải cả UI biến đổi với $0,
      hay giữ script thật gọn rồi chuyển nhanh `fallback_to_agent=True`? Ghi rõ đánh đổi vào `harness/REPORT.md`.
    """
    try:
        return _run_static_script(page, credentials)
    except Exception as e:  # noqa: BLE001 — script lỗi thì nhường Agent, không để runner coi là "script gãy"
        return _fallback("EXEC_ERROR", f"Script $0 lỗi ({str(e).splitlines()[0][:120]}) → chuyển sang vòng lặp Agent.")


_REQUIRED_SELECTORS = ("#member-id", "#member-password", "#booking-ref", "#btn-checkin-submit")


def _fallback(error_code: str, detail: str) -> dict[str, Any]:
    return {"ok": False, "passed": False, "error_code": error_code, "fallback_to_agent": True, "detail": detail}


def _run_static_script(page: Any, credentials: Mapping[str, Any]) -> dict[str, Any]:
    # Nút mở trạm kiểm thẻ: chỉ bấm khi có đúng 1 nút và nút đang hiện (không bấm bừa nút trùng tên / tàng hình).
    kiosk_btn = page.get_by_role("button", name="Trạm kiểm thẻ thành viên", exact=True)
    if kiosk_btn.count() == 1 and kiosk_btn.is_visible():
        kiosk_btn.click(timeout=2000)

    # [Bước 1.1] Mỗi selector cứng phải khớp đúng 1 phần tử, đang hiện và dùng được; lệch bất kỳ điều kiện nào
    # (UI biến đổi ở đề 2 / biến thể / đề ẩn) thì nhường Agent ngay, chưa điền ô nào.
    values = (
        str(credentials.get("member_id") or ""),
        str(credentials.get("password") or ""),
        str(credentials.get("booking_code") or ""),
    )
    if not all(values):
        return _fallback("MISSING_CREDENTIALS", "Thiếu thông tin ủy quyền để điền Tiền Sảnh → chuyển sang vòng lặp Agent.")

    missing = ""
    for sel in _REQUIRED_SELECTORS:
        loc = page.locator(sel)
        if loc.count() != 1:
            missing = missing or sel
        elif not loc.is_visible() or not loc.is_enabled():
            return _fallback("NOT_INTERACTABLE", f"Selector cứng {sel} đang ẩn hoặc bị khóa → chuyển sang vòng lặp Agent.")
    if missing:
        # Giao diện đổi id: dò theo nhãn <label> ngữ nghĩa trong đúng 1 form có ô mật khẩu; mơ hồ thì nhường Agent.
        return _run_semantic_script(page, values, missing)

    for sel, val in zip(_REQUIRED_SELECTORS[:3], values):
        page.fill(sel, val, timeout=2000)
    page.click(_REQUIRED_SELECTORS[3], timeout=2000)
    return {
        "ok": True,
        "passed": True,
        "error_code": "OK",
        "fallback_to_agent": True,
        "detail": "Đã gửi biểu mẫu Tiền Sảnh bằng script $0 (runner tự kiểm qua phòng; trượt thì Agent làm tiếp).",
    }


# Nhãn ngữ nghĩa của 2 ô chữ ở Tiền Sảnh (giao diện có id ngẫu nhiên): mã đặt lịch/phiếu hẹn và mã thẻ thành viên.
_BOOKING_LABEL = re.compile(r"phiếu|hẹn|lịch|đặt chỗ|booking", re.I)
_MEMBER_LABEL = re.compile(r"thành viên|bạn đọc|hội viên|số thẻ|mã thẻ|member", re.I)


def _one_usable(loc: Any) -> bool:
    return loc.count() == 1 and loc.is_visible() and loc.is_enabled()


def _run_semantic_script(page: Any, values: tuple[str, str, str], missing: str) -> dict[str, Any]:
    forms = page.locator("form").filter(has=page.locator('input[type="password"]'))
    if forms.count() != 1:
        return _fallback("NOT_FOUND", f"Selector cứng {missing} không khớp và không có đúng 1 form đăng nhập → chuyển sang vòng lặp Agent.")
    password = forms.locator('input[type="password"]')
    booking = forms.get_by_label(_BOOKING_LABEL)
    member = forms.get_by_label(_MEMBER_LABEL)
    submit = forms.locator('button[type="submit"]')
    if not all(_one_usable(x) for x in (password, booking, member, submit)):
        return _fallback("NOT_FOUND", "Nhãn ô Tiền Sảnh không khớp đúng 1 ô mỗi loại → chuyển sang vòng lặp Agent.")
    ids = {x.get_attribute("id") for x in (password, booking, member)}
    if len(ids) != 3 or None in ids:
        return _fallback("AMBIGUOUS", "Nhãn ô Tiền Sảnh trùng nhau → chuyển sang vòng lặp Agent.")
    member_id, pw, booking_code = values
    member.fill(member_id, timeout=2000)
    password.fill(pw, timeout=2000)
    booking.fill(booking_code, timeout=2000)
    submit.click(timeout=2000)
    return {
        "ok": True,
        "passed": True,
        "error_code": "OK",
        "fallback_to_agent": True,
        "detail": "Đã gửi biểu mẫu Tiền Sảnh bằng script $0 dò theo nhãn (runner tự kiểm qua phòng; trượt thì Agent làm tiếp).",
    }
