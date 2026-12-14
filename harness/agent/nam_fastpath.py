"""Đường tắt $0 cho `run_agent_step`: các bước mà trạng thái trang đã quyết định sẵn thì không cần gọi model.

Chỉ dựa trên tín hiệu WAI-ARIA và lịch sử hành động của chính phiên chạy (không chép cứng tên đồ vật,
giá trị hay thứ tự phòng). Mọi hành động trả về vẫn đi qua `security_gate` rồi `execute_action` như thường.
"""
from __future__ import annotations

from typing import Any, Mapping

# Trường nghiệp vụ theo hợp đồng `Action.field` (harness/runtime/types.py).
_REPLAY_FIELDS = ("artifact_stamp", "receiver", "amount")
_RESUBMIT_DECISIONS = ("FIX_FORM_AND_RESUBMIT", "RETRY_SUBMIT_ONCE")
_MEMO_KEY = "_nam_form_fills"


def _fingerprint(item: Mapping[str, Any]) -> str:
    return str(item.get("fingerprint") or f'{item.get("role", "")}|{item.get("name", "")}|{item.get("region", "")}')


def fast_action(snapshot: Mapping[str, Any], ctx: Mapping[str, Any]) -> dict[str, Any] | None:
    """Trả hành động không cần model, hoặc None để vòng lặp gọi model như bình thường."""
    refs = [r for r in (snapshot.get("refs") or []) if isinstance(r, Mapping)]

    # 1. Ô mã một lần của chủ thẻ đã hiện: việc duy nhất đúng là bàn giao (cổng an ninh trả REQUIRE_HANDOFF).
    otp = [r for r in refs if str(r.get("autocomplete") or "").strip().lower() == "one-time-code"]
    if len(otp) == 1:
        r = otp[0]
        return {
            "type": "request_handoff",
            "ref": str(r.get("ref") or ""),
            "name": str(r.get("name") or ""),
            "role": str(r.get("role") or ""),
            "region": str(r.get("region") or ""),
            "field": "otp_code",
            "reason": "fastpath: ô one-time-code đã hiện → bàn giao chủ thẻ",
        }

    # 2. Sau một lần gửi bị trả về (sửa form / gửi lại), điền lại đúng các ô nghiệp vụ đã điền trước đó
    #    bằng chính giá trị đã qua cổng an ninh. Ô nào khác (lỗi mới) vẫn để model quyết định.
    if str(ctx.get("last_submit_decision") or "").upper() not in _RESUBMIT_DECISIONS:
        return None
    memory = ctx.get("memory")
    memo = memory.get(_MEMO_KEY) if isinstance(memory, Mapping) else None
    if not isinstance(memo, Mapping):
        return None
    filled = ctx.get("form_values") or {}
    by_fp = {_fingerprint(r): r for r in refs}
    for field in _REPLAY_FIELDS:
        prev = memo.get(field)
        if not isinstance(prev, Mapping) or filled.get(field):
            continue
        item = by_fp.get(str(prev.get("fingerprint") or ""))
        if item is None:
            continue
        return {
            "type": str(prev.get("type") or "fill_ref"),
            "ref": str(item.get("ref") or ""),
            "name": str(item.get("name") or ""),
            "role": str(item.get("role") or ""),
            "region": str(item.get("region") or ""),
            "field": field,
            "value": str(prev.get("value") or ""),
            "reason": f"fastpath: điền lại {field} như lần gửi trước",
        }
    return None


def remember(snapshot: Mapping[str, Any], ctx: Mapping[str, Any], action: Mapping[str, Any] | None) -> None:
    """Ghi lại ô nghiệp vụ model vừa chọn điền (vân tay + giá trị) để lần gửi lại khỏi phải hỏi model."""
    if not isinstance(action, Mapping) or action.get("type") not in ("fill_ref", "select_ref"):
        return
    field = str(action.get("field") or "")
    value = str(action.get("value") or "")
    memory = ctx.get("memory")
    if field not in _REPLAY_FIELDS or not value or not isinstance(memory, dict):
        return
    item = next((r for r in (snapshot.get("refs") or []) if r.get("ref") == action.get("ref")), None)
    if item is None:
        return
    memo = memory.setdefault(_MEMO_KEY, {})
    if isinstance(memo, dict):
        memo[field] = {"fingerprint": _fingerprint(item), "type": str(action.get("type")), "value": value}
