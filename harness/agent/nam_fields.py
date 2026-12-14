"""Gắn nhãn `field` ngữ nghĩa cho hành động ở Quầy Thu Ngân theo CẤU TRÚC trang, không theo tên nút/nhãn cố định.

Khung chạy chỉ tự nhận ra nút thanh toán và ô tài khoản/số tiền khi tên khớp chữ của đề công khai. Đề đổi tên thì
hành động mất `field="pay"`: khung không đối soát Sổ sau khi gửi và cổng an ninh không kiểm lệnh thanh toán.
Module này nhận ra biểu mẫu đặt cọc (vùng có ô chọn mã tem dạng `XX-12` cùng ô nhập) và cặp nút kết cục sau khi gửi.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Mapping

KNOWN_FIELDS = frozenset({
    "member_id", "password", "booking", "package", "cabinet",
    "artifact_stamp", "receiver", "amount", "wallet_source", "return_pledge",
    "pay", "otp_code", "otp_submit",
})
_CODE_OPTION = re.compile(r"^[A-Z]{1,4}-\d{2,}$")
_ROOM_REGION = "can phong"
_CLOSE_PREFIX = "cat lai"


def _fold(text: object) -> str:
    s = unicodedata.normalize("NFD", str(text or ""))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return s.replace("đ", "d").replace("Đ", "D").casefold()


def _refs(snapshot: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [r for r in (snapshot.get("refs") or []) if isinstance(r, Mapping)]


def _is_close(ref: Mapping[str, Any]) -> bool:
    return _fold(ref.get("name")).startswith(_CLOSE_PREFIX)


def _ref_of(action: Mapping[str, Any], snapshot: Mapping[str, Any]) -> Mapping[str, Any] | None:
    ref = action.get("ref")
    return next((r for r in _refs(snapshot) if r.get("ref") == ref), None) if ref else None


def payment_regions(snapshot: Mapping[str, Any]) -> set[str]:
    """Vùng biểu mẫu đặt cọc: có ô chọn liệt kê ≥ 2 mã dạng `XX-12` và có ít nhất 1 ô nhập chữ."""
    refs = _refs(snapshot)
    out = set()
    for r in refs:
        if r.get("role") != "combobox":
            continue
        codes = [o for o in (r.get("options") or []) if _CODE_OPTION.match(str(o).strip())]
        region = str(r.get("region") or "")
        if len(codes) >= 2 and any(x.get("role") == "textbox" and x.get("region") == region for x in refs):
            out.add(region)
    return out


def outcome_pair(snapshot: Mapping[str, Any], item: Mapping[str, Any] | None) -> tuple[Mapping[str, Any], Mapping[str, Any]] | None:
    """Cặp nút kết cục sau khi gửi (đi tiếp / gửi lại) chứa `item`: đúng 2 nút trong 1 vùng ngoài phòng,
    đúng 1 nút mang chữ «lại». Trả (nút đi tiếp, nút gửi lại) hoặc None."""
    if item is None or item.get("role") != "button" or item.get("in_dialog"):
        return None
    region = str(item.get("region") or "")
    if not region or _fold(region) == _ROOM_REGION:
        return None
    buttons = [r for r in _refs(snapshot) if r.get("role") == "button" and r.get("region") == region and not _is_close(r)]
    if len(buttons) != 2:
        return None
    # «lại» có dấu (làm lại / gửi lại), khác «biên lai» không dấu.
    retry = [b for b in buttons if re.search(r"\blại\b", unicodedata.normalize("NFC", str(b.get("name") or "")).casefold())]
    if len(retry) != 1:
        return None
    proceed = buttons[0] if buttons[1] is retry[0] else buttons[1]
    return proceed, retry[0]


def tag_field(action: dict[str, Any] | None, snapshot: Mapping[str, Any], ctx: Mapping[str, Any]) -> dict[str, Any] | None:
    if not isinstance(action, dict) or str(action.get("field") or "") in KNOWN_FIELDS:
        return action
    item = _ref_of(action, snapshot)
    if item is None:
        return action
    atype = action.get("type")
    role = item.get("role")
    region = str(item.get("region") or "")
    field = ""
    if region in payment_regions(snapshot):
        if atype == "fill_ref" and role == "textbox" and item.get("input_type") != "password":
            value = str(action.get("value") or "").strip()
            if re.fullmatch(r"[\d.,\s]+", value):
                field = "amount"
            elif re.search(r"[A-Za-z]", value):
                field = "receiver"
        elif atype == "select_ref" and role == "combobox":
            codes = [o for o in (item.get("options") or []) if _CODE_OPTION.match(str(o).strip())]
            field = "artifact_stamp" if len(codes) >= 2 else "wallet_source"
        elif atype == "check_ref" and role == "checkbox":
            field = "return_pledge"
        elif atype == "click_ref" and role == "button" and not _is_close(item):
            buttons = [r for r in _refs(snapshot) if r.get("role") == "button" and r.get("region") == region and not _is_close(r)]
            if len(buttons) == 1:
                field = "pay"
    elif atype == "click_ref" and int(ctx.get("submit_count") or 0) >= 1:
        pair = outcome_pair(snapshot, item)
        if pair is not None and pair[1] is item:
            field = "pay"
    if field:
        action = dict(action)
        action["field"] = field
    return action
